"""Bounded loopback IPC. Host polls nonblocking sockets; never starts a thread."""
from __future__ import annotations

import json
import os
import secrets
import selectors
import socket
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .core import (BridgeError, MAX_REQUEST, MAX_RESPONSE, PROTOCOL, fields,
                   integer, json_bytes, parse_json, require, text)


class PollServer:
    """One request per TCP connection, newline framed, max 8 concurrent clients."""
    def __init__(self, service, *, port: int = 0, timeout: float = 10.0):
        self.service, self.timeout = service, timeout
        self._owner = threading.get_ident()
        self._selector = selectors.DefaultSelector()
        self._clients: dict[socket.socket, dict] = {}
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._listener.bind(("127.0.0.1", port))
            self._listener.listen(8)
            self._listener.setblocking(False)
            self._selector.register(self._listener, selectors.EVENT_READ)
            self.port = self._listener.getsockname()[1]
        except Exception:
            self._listener.close()
            self._selector.close()
            raise
        self.closed = False

    def _drop(self, conn: socket.socket) -> None:
        self._clients.pop(conn, None)
        try:
            self._selector.unregister(conn)
        except (KeyError, ValueError):
            pass
        conn.close()

    def poll(self) -> float:
        require(threading.get_ident() == self._owner, "THREAD", "Poll on the host's owning thread")
        if self.closed:
            return 0.05
        now = time.monotonic()
        for conn, state in list(self._clients.items()):
            if now >= state["deadline"]:
                self._drop(conn)
        # No blocking select and no bpy work in arbitrary Python threads.
        completed = 0
        for key, mask in self._selector.select(0):
            if time.monotonic() - now > 0.008:
                break  # Cooperative budget between handlers, not a hard interrupt.
            conn = key.fileobj
            if conn is self._listener:
                for _ in range(4):
                    try:
                        client, _peer = self._listener.accept()
                    except BlockingIOError:
                        break
                    if len(self._clients) >= 8:
                        client.close()
                        continue
                    client.setblocking(False)
                    self._clients[client] = {"input": bytearray(), "output": b"",
                                             "sent": 0, "deadline": time.monotonic() + self.timeout}
                    self._selector.register(client, selectors.EVENT_READ)
                continue
            state = self._clients.get(conn)
            if state is None:
                continue
            try:
                if mask & selectors.EVENT_READ:
                    if completed >= 1:
                        continue
                    chunk = conn.recv(16_384)
                    if not chunk:
                        self._drop(conn)
                        continue
                    state["input"].extend(chunk)
                    require(len(state["input"]) <= MAX_REQUEST, "LIMIT", "Request too large")
                    if b"\n" not in state["input"]:
                        continue
                    line, rest = bytes(state["input"]).split(b"\n", 1)
                    require(not rest.strip(), "SCHEMA", "One request per connection")
                    request = parse_json(line)
                    state["output"] = json_bytes(self.service.handle(request)) + b"\n"
                    state["input"].clear()
                    completed += 1
                    self._selector.modify(conn, selectors.EVENT_WRITE)
                elif mask & selectors.EVENT_WRITE:
                    sent = conn.send(state["output"][state["sent"]:])
                    if sent == 0:
                        self._drop(conn)
                        continue
                    state["sent"] += sent
                    if state["sent"] == len(state["output"]):
                        self._drop(conn)
            except BlockingIOError:
                continue
            except (OSError, BridgeError):
                self._drop(conn)  # Malformed/oversized unauthenticated frames get no details.
        return 0.02 if self._clients else 0.10

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for conn in list(self._clients):
            self._drop(conn)
        self._listener.close()
        self._selector.close()


def connection_data(service, server, token: str) -> dict:
    return {"protocol": PROTOCOL, "host_id": service.host_id,
            "address": "127.0.0.1", "port": server.port, "token": token}


def write_connection(directory: Path, data: dict) -> tuple[Path, bytes]:
    """Owner-selected local directory; never overwrite a pre-existing file."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / (data["host_id"] + ".json")
    payload = json_bytes(data, 4096)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path, payload


def remove_connection(path: Path, owned_bytes: bytes) -> None:
    """Preserve a file someone else replaced. No directory cleanup."""
    try:
        if not path.is_symlink() and path.read_bytes() == owned_bytes:
            path.unlink()
    except OSError:
        pass


def load_connection(path: Path) -> dict:
    path = Path(path)
    require(not path.is_symlink(), "CONFIG", "Connection file must not be a symlink")
    try:
        info = path.stat()
        require(stat.S_ISREG(info.st_mode) and info.st_size <= 4096, "CONFIG", "Invalid connection file")
        if os.name != "nt":
            require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                    "CONFIG", "Connection file must be owned by you and private (0600)")
        data = parse_json(path.read_bytes(), 4096)
    except OSError as exc:
        raise BridgeError("CONFIG", "Cannot read connection file") from exc
    fields(data, {"protocol", "host_id", "address", "port", "token"})
    require(data["protocol"] == PROTOCOL, "VERSION", "Connection protocol mismatch")
    require(data["address"] == "127.0.0.1", "CONFIG", "Only IPv4 loopback is allowed")
    integer(data["port"], 1024, 65535)
    text(data["host_id"], 64)
    require(type(data["token"]) is str and 32 <= len(data["token"]) <= 256,
            "CONFIG", "Invalid credential")
    return data


class Client:
    """Gateway-side client. No bpy import; never retries silently."""
    def __init__(self, connection: dict, *, timeout: float = 10.0):
        require(connection.get("address") == "127.0.0.1", "CONFIG", "Loopback required")
        integer(connection.get("port"), 1024, 65535)
        require(0 < timeout <= 60, "CONFIG", "Invalid timeout")
        self._connection = dict(connection)
        self.timeout = timeout

    @classmethod
    def from_file(cls, path: Path, **kwargs) -> "Client":
        return cls(load_connection(path), **kwargs)

    def call(self, tool: str, arguments: dict | None = None) -> dict:
        request_id = uuid.uuid4().hex
        data = self._connection
        payload = json_bytes({"protocol": PROTOCOL, "id": request_id, "token": data["token"],
                              "host_id": data["host_id"], "tool": tool,
                              "arguments": arguments if arguments is not None else {}}, MAX_REQUEST) + b"\n"
        deadline = time.monotonic() + self.timeout
        try:
            with socket.create_connection(("127.0.0.1", data["port"]), self.timeout) as conn:
                conn.sendall(payload)
                response = bytearray()
                while b"\n" not in response:
                    remaining = deadline - time.monotonic()
                    require(remaining > 0, "TIMEOUT", "Host deadline exceeded")
                    conn.settimeout(remaining)
                    chunk = conn.recv(16_384)
                    require(bool(chunk), "TRANSPORT", "Host closed before a response")
                    response.extend(chunk)
                    require(len(response) <= MAX_RESPONSE + 1, "LIMIT", "Response too large")
                line, rest = bytes(response).split(b"\n", 1)
                require(not rest.strip(), "TRANSPORT", "Unexpected trailing data")
        except TimeoutError as exc:
            raise BridgeError("TIMEOUT", "Host deadline exceeded; no automatic retry") from exc
        except OSError as exc:
            raise BridgeError("HOST_UNREACHABLE", "Cannot connect to the selected host") from exc
        reply = parse_json(line, MAX_RESPONSE)
        require(type(reply) is dict and reply.get("id") == request_id and
                reply.get("protocol") == PROTOCOL and reply.get("host_id") == data["host_id"],
                "TRANSPORT", "Host response identity mismatch")
        require(type(reply.get("ok")) is bool, "TRANSPORT", "Missing response status")
        if not reply["ok"]:
            fields(reply, {"protocol", "id", "host_id", "ok", "error"})
            fields(reply["error"], {"code", "message"})
            raise BridgeError(text(reply["error"]["code"]), text(reply["error"]["message"], 512))
        fields(reply, {"protocol", "id", "host_id", "ok", "result"})
        require(type(reply["result"]) is dict, "TRANSPORT", "Expected result object")
        return reply["result"]

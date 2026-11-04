# SPDX-License-Identifier: GPL-3.0-or-later
"""Family GPU authority. Control threads never access bpy."""
from contextlib import contextmanager
import hmac
import http.client
import http.server
import json
import secrets
import threading
import time
import uuid


MAX_CONTROL_BYTES = 4 * 1024 * 1024


class Refusal(ValueError):
    pass


class Authority:
    def __init__(self, callback):
        self.lock = threading.RLock()
        self.lease = None
        self.queue = []
        self.capabilities = {}
        self.callback = callback
        self.guard = None
        self.epoch = uuid.uuid4().hex
        authority = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                result = {}
                status = 200
                try:
                    if (
                        self.path != "/control"
                        or self.headers.get("Origin")
                        or self.headers.get("Host")
                        != f"127.0.0.1:{self.server.server_port}"
                    ):
                        raise Refusal("CONTROL_AUTH_FAILED")
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_CONTROL_BYTES:
                        raise Refusal("CONTROL_INVALID")
                    value = json.loads(self.rfile.read(length))
                    capability = self.headers.get("Authorization", "")
                    with authority.lock:
                        identity = next(
                            (
                                key
                                for key, secret in authority.capabilities.items()
                                if hmac.compare_digest(capability, "Bearer " + secret)
                            ),
                            None,
                        )
                        if identity is None or value.get("epoch") != authority.epoch:
                            raise Refusal("CONTROL_AUTH_FAILED")
                    action = value.get("action")
                    payload = value.get("payload", {})
                    if action == "acquire":
                        result = authority.acquire(identity, payload["nonce"])
                    elif action == "release":
                        result = authority.release(identity, payload["nonce"])
                    elif action == "enqueue":
                        result = authority.enqueue(
                            identity, payload["nonce"], payload.get("job_id", "")
                        )
                    elif action == "grant":
                        result = authority.grant(identity, payload["nonce"])
                    elif action == "withdraw":
                        result = authority.withdraw(identity, payload["nonce"])
                    else:
                        result = authority.callback(identity, action, payload)
                except Exception as exc:
                    status = 409
                    result = {"error": str(exc)}
                data = json.dumps(result, allow_nan=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (OSError, ConnectionError):
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever, name="bridge-slot-control", daemon=True
        )
        self.thread.start()

    def add(self, identity):
        with self.lock:
            secret = secrets.token_urlsafe(32)
            self.capabilities[identity] = secret
            return {
                "port": self.server.server_port,
                "secret": secret,
                "epoch": self.epoch,
            }

    def _assert_owner_locked(self, identity):
        if identity != "coordinator" and identity not in self.capabilities:
            raise Refusal("GPU_OWNER_NOT_ACTIVE: authenticated owner has exited")

    def enqueue(self, identity, nonce, job_id=""):
        if self.guard is not None:
            self.guard()
        if not isinstance(nonce, str) or len(nonce) != 32:
            raise Refusal("CONTROL_INVALID: nonce")
        ticket = {
            "epoch": self.epoch,
            "owner": identity,
            "job_id": job_id,
            "nonce": nonce,
        }
        with self.lock:
            self._assert_owner_locked(identity)
            existing = next(
                (
                    item
                    for item in self.queue
                    if item["owner"] == identity and item["nonce"] == nonce
                ),
                None,
            )
            if existing and existing != ticket:
                raise Refusal("OPERATION_CONFLICT: GPU ticket")
            if existing is None and self.lease != {"owner": identity, "nonce": nonce}:
                self.queue.append(ticket)
            return self.position(identity, nonce)

    def position(self, identity, nonce):
        with self.lock:
            if self.lease == {"owner": identity, "nonce": nonce}:
                return {"granted": True, "position": 0}
            for index, item in enumerate(self.queue):
                if item["owner"] == identity and item["nonce"] == nonce:
                    return {"granted": False, "position": index + 1}
            raise Refusal("GPU_TICKET_UNKNOWN")

    def grant(self, identity, nonce):
        if self.guard is not None:
            self.guard()
        with self.lock:
            self._assert_owner_locked(identity)
            state = self.position(identity, nonce)
            if state["granted"]:
                return state
            if (
                self.lease is None
                and self.queue
                and self.queue[0]["owner"] == identity
                and self.queue[0]["nonce"] == nonce
            ):
                self.queue.pop(0)
                self.lease = {"owner": identity, "nonce": nonce}
                return {"granted": True, "position": 0}
            return state

    def withdraw(self, identity, nonce):
        with self.lock:
            if self.lease == {"owner": identity, "nonce": nonce}:
                return {"cancelled": False, "running": True}
            self.queue[:] = [
                item
                for item in self.queue
                if not (item["owner"] == identity and item["nonce"] == nonce)
            ]
            return {"cancelled": True, "running": False}

    def acquire(self, identity, nonce):
        if self.guard is not None:
            self.guard()
        if not isinstance(nonce, str) or len(nonce) != 32:
            raise Refusal("CONTROL_INVALID: nonce")
        with self.lock:
            self._assert_owner_locked(identity)
            if self.lease and self.lease != {"owner": identity, "nonce": nonce}:
                raise Refusal("GPU_BUSY: " + self.lease["owner"])
            self.lease = {"owner": identity, "nonce": nonce}
            return {"acquired": True}

    def release(self, identity, nonce):
        with self.lock:
            if self.lease == {"owner": identity, "nonce": nonce}:
                self.lease = None
            elif self.lease:
                raise Refusal("GPU_OWNERSHIP_UNKNOWN")
            return {"released": True}

    def exited(self, identity):
        with self.lock:
            if self.lease and self.lease["owner"] == identity:
                self.lease = None
            self.queue[:] = [item for item in self.queue if item["owner"] != identity]
            self.capabilities.pop(identity, None)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def request(control, action, payload=None, timeout=3):
    connection = http.client.HTTPConnection(
        "127.0.0.1", control["port"], timeout=timeout
    )
    try:
        body = json.dumps(
            {"epoch": control["epoch"], "action": action, "payload": payload or {}},
            allow_nan=False,
        )
        if len(body.encode("utf-8")) > MAX_CONTROL_BYTES:
            raise Refusal(
                "CONTROL_PAYLOAD_TOO_LARGE: bounded control message limit exceeded"
            )
        connection.request(
            "POST",
            "/control",
            body=body,
            headers={
                "Authorization": "Bearer " + control["secret"],
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        raw = response.read(MAX_CONTROL_BYTES + 1)
        if len(raw) > MAX_CONTROL_BYTES:
            raise Refusal(
                "CONTROL_PAYLOAD_TOO_LARGE: bounded control response limit exceeded"
            )
        data = json.loads(raw)
        if response.status != 200:
            raise Refusal(data.get("error", "CONTROL_FAILED"))
        return data
    finally:
        connection.close()


@contextmanager
def claim(authority=None, control=None, identity="coordinator"):
    """FIFO direct synchronous admission. A lost outcome never steals a lease."""
    nonce = uuid.uuid4().hex
    if control:
        request(control, "enqueue", {"nonce": nonce})
        while not request(control, "grant", {"nonce": nonce})["granted"]:
            time.sleep(0.05)
    else:
        authority.enqueue(identity, nonce)
        while not authority.grant(identity, nonce)["granted"]:
            time.sleep(0.05)
    try:
        yield
    finally:
        if control:
            request(control, "release", {"nonce": nonce})
        else:
            authority.release(identity, nonce)

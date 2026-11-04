"""Strict observer protocol and immutable snapshot store. Standard library only."""
from __future__ import annotations

import copy
import hmac
import json
import math
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any

PROTOCOL = "baib.observer/1"
MAX_REQUEST = 65_536
MAX_RESPONSE = 1_048_576
MAX_SNAPSHOT = 2_097_152


class BridgeError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise BridgeError(code, message)


def json_bytes(value: Any, limit: int = MAX_RESPONSE) -> bytes:
    """Bound JSON by depth, nodes, string size and bytes before publication."""
    count = 0
    active: set[int] = set()

    def walk(item: Any, depth: int) -> None:
        nonlocal count
        count += 1
        require(count <= 100_000 and depth <= 24, "LIMIT", "JSON nesting/node budget exceeded")
        if isinstance(item, (dict, list)):
            require(id(item) not in active, "INVALID_JSON", "Cyclic JSON")
            active.add(id(item))
            if isinstance(item, dict):
                for key, child in item.items():
                    require(type(key) is str, "INVALID_JSON", "JSON keys must be strings")
                    walk(key, depth + 1)
                    walk(child, depth + 1)
            else:
                for child in item:
                    walk(child, depth + 1)
            active.remove(id(item))
        elif type(item) is str:
            require(len(item) <= limit, "LIMIT", "JSON string exceeds budget")
        elif type(item) in (int, float):
            require(not isinstance(item, int) or item.bit_length() <= 128,
                    "LIMIT", "Integer exceeds budget")
            require(math.isfinite(item), "INVALID_JSON", "Nonfinite JSON number")
        else:
            require(item is None or type(item) is bool, "INVALID_JSON", "Unsupported JSON type")

    walk(value, 0)
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    require(len(encoded) <= limit, "LIMIT", "JSON byte budget exceeded")
    return encoded


def parse_json(raw: bytes, limit: int = MAX_REQUEST) -> Any:
    require(len(raw) <= limit, "LIMIT", "Request exceeds byte budget")

    def pairs(items: list) -> dict:
        out = {}
        for key, value in items:
            require(key not in out, "INVALID_JSON", "Duplicate JSON key")
            out[key] = value
        return out

    try:
        value = json.loads(raw, object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(
                               BridgeError("INVALID_JSON", "Nonfinite JSON number")))
        json_bytes(value, limit)
        return value
    except BridgeError:
        raise
    except (ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise BridgeError("INVALID_JSON", "Malformed JSON") from exc


def fields(value: Any, required: set[str], optional: set[str] | None = None) -> None:
    require(type(value) is dict, "SCHEMA", "Expected an object")
    require(required <= value.keys() and not value.keys() - required - (optional or set()),
            "SCHEMA", "Missing or unknown fields")


def integer(value: Any, low: int, high: int) -> int:
    require(type(value) is int and low <= value <= high, "SCHEMA", "Integer out of range")
    return value


def text(value: Any, maximum: int = 128) -> str:
    require(type(value) is str and 0 < len(value) <= maximum, "SCHEMA", "Invalid string")
    return value


# This trusted table is the only operation registry in the observer slice.
TOOL_ARGS = {
    "bridge.health": (set(), set()),
    "tool.list": (set(), set()),
    "scene.snapshot": (set(), set()),
    "snapshot.page": ({"snapshot_id"}, {"offset", "limit"}),
    "snapshot.object": ({"snapshot_id", "object_ref"}, set()),
    "addons.list": (set(), set()),
}


# Fixed, additive observer operations; no arbitrary names or paths are dispatched.
TOOL_ARGS.update({
    "camera.capture": (set(), {"axis", "projection", "width", "height", "margin", "objects"}),
    "camera.image": ({"capture_id"}, set()),
    "camera.project": ({"capture_id", "world_xyz"}, set()),
    "camera.pick": ({"capture_id", "pixel_xy"}, set()),
    "camera.measure": ({"capture_id", "pixels"}, set()),
})


class ObserverService:
    """All calls execute on the creating thread. No remote code or writes.

    The single configured bearer credential grants local observer access only.
    Snapshots are historical, immutable and TTL-bound, NOT current write guards.
    """
    def __init__(self, backend: Any, token: str, *, clock=time.monotonic,
                 ttl: float = 120.0, max_snapshots: int = 4):
        require(type(token) is str and 32 <= len(token) <= 256, "CONFIG", "Token must be 32..256 characters")
        require(0 < ttl <= 600 and 1 <= max_snapshots <= 8, "CONFIG", "Invalid snapshot limits")
        self.backend, self._token, self.clock = backend, token, clock
        self.host_id, self.epoch = uuid.uuid4().hex, uuid.uuid4().hex
        self.ttl, self.max_snapshots = ttl, max_snapshots
        self._owner = threading.get_ident()
        self._snapshots: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        from .camera import CameraService
        self.camera = CameraService(backend, clock=clock, ttl=ttl)

    def _thread(self) -> None:
        require(threading.get_ident() == self._owner, "THREAD", "Host must run on its owning thread")

    def invalidate(self) -> None:
        self._thread()
        self.epoch = uuid.uuid4().hex
        self._snapshots.clear()
        self.camera.clear()

    def _get(self, key: str) -> dict:
        text(key)
        record = self._snapshots.get(key)
        require(record is not None, "SNAPSHOT_EXPIRED", "Snapshot unavailable; capture again")
        created, payload = record
        if self.clock() - created >= self.ttl:
            del self._snapshots[key]
            raise BridgeError("SNAPSHOT_EXPIRED", "Snapshot expired; capture again")
        return json.loads(payload)

    def _dispatch(self, tool: str, args: dict) -> dict:
        if tool.startswith("camera."):
            return self.camera.handle(tool, args, self.host_id, self.epoch)
        if tool == "bridge.health":
            return {"mode": "observer", "host_id": self.host_id, "document_epoch": self.epoch,
                    "backend": self.backend.kind, "write_supported": False,
                    "camera_mode": "geometry_solid_v1", "camera_capture_ready": getattr(self.backend, "camera_available", False)}
        if tool == "tool.list":
            return {"tools": [{"name": name, "effects": ["read"], "version": 1}
                              for name in TOOL_ARGS]}
        if tool == "addons.list":
            return self.backend.addons()
        if tool == "scene.snapshot":
            captured = self.backend.capture()
            fields(captured, {"scene", "objects"})
            require(type(captured["objects"]) is list and len(captured["objects"]) <= 1000,
                    "LIMIT", "At most 1000 objects per snapshot")
            key = uuid.uuid4().hex
            # Never modify the backend's returned object graph.
            captured = copy.deepcopy(captured)
            for index, obj in enumerate(captured["objects"]):
                obj["object_ref"] = f"{key}:{index}"
            captured.update(snapshot_id=key, host_id=self.host_id, document_epoch=self.epoch,
                            basis="authoring_metadata", historical=True,
                            captured_at_unix=time.time(), ttl_seconds=self.ttl)
            payload = json_bytes(captured, MAX_SNAPSHOT)
            # Commit to store only AFTER complete validation/encoding.
            self._snapshots[key] = self.clock(), payload
            while len(self._snapshots) > self.max_snapshots:
                self._snapshots.popitem(last=False)
            return {k: v for k, v in captured.items() if k != "objects"} | {
                "object_count": len(captured["objects"])}
        snapshot = self._get(args["snapshot_id"])
        objects = snapshot["objects"]
        if tool == "snapshot.object":
            ref = text(args["object_ref"])
            for obj in objects:
                if obj["object_ref"] == ref:
                    return {"snapshot_id": snapshot["snapshot_id"], "object": obj, "historical": True}
            raise BridgeError("OBJECT_NOT_FOUND", "Object reference is not in this snapshot")
        offset = integer(args.get("offset", 0), 0, 1000)
        limit = integer(args.get("limit", 25), 1, 100)
        # Summaries keep tool results small; details are explicitly requested.
        rows = [{k: obj[k] for k in ("object_ref", "name", "type")}
                for obj in objects[offset:offset + limit]]
        return {"snapshot_id": snapshot["snapshot_id"], "historical": True,
                "items": rows, "total": len(objects),
                "next_offset": offset + limit if offset + limit < len(objects) else None}

    def handle(self, request: Any) -> dict:
        self._thread()
        request_id = request.get("id") if type(request) is dict else None
        if type(request_id) is not str or len(request_id) > 128:
            request_id = None
        try:
            json_bytes(request, MAX_REQUEST)
            fields(request, {"protocol", "id", "token", "host_id", "tool", "arguments"})
            text(request["id"])
            credential = request["token"]
            require(type(credential) is str and len(credential) <= 256 and
                    hmac.compare_digest(credential.encode(), self._token.encode()),
                    "UNAUTHORIZED", "Observer credential rejected")
            require(request["protocol"] == PROTOCOL, "VERSION", "Unsupported Bridge protocol")
            require(request["host_id"] == self.host_id, "HOST_MISMATCH", "Connection targets another host")
            name = text(request["tool"])
            require(name in TOOL_ARGS, "UNKNOWN_TOOL", "Tool is not exposed by this host")
            fields(request["arguments"], *TOOL_ARGS[name])
            result = self._dispatch(name, request["arguments"])
            reply = {"protocol": PROTOCOL, "id": request_id, "host_id": self.host_id,
                     "ok": True, "result": result}
            json_bytes(reply)
            return reply
        except BridgeError as exc:
            code, message = exc.code, str(exc)
        except Exception:
            # No tracebacks, tokens, local paths or arbitrary exception repr on the wire.
            code, message = "HOST_ERROR", "Host operation failed; inspect local logs"
        return {"protocol": PROTOCOL, "id": request_id, "host_id": self.host_id,
                "ok": False, "error": {"code": code, "message": message}}

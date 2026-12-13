#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""MCP stdio proxy for Blender AI Bridge (standard library only).

The proxy speaks MCP JSON-RPC on stdin/stdout and forwards tool calls to the
addon's authenticated localhost HTTP server. It never imports bpy.
"""

from __future__ import annotations

import argparse
import hashlib
import uuid
import http.client
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

DISCOVERY_DIR = Path(os.environ.get("BLENDER_AI_BRIDGE_DISCOVERY_DIR") or (Path.home() / ".blender-ai-bridge"))
PINS_PATH = DISCOVERY_DIR / "pins.json"
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
DEFAULT_TIMEOUT = 610
PROTOCOL_VERSION = "2025-03-26"
MODERN_PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_VERSIONS = (PROTOCOL_VERSION, MODERN_PROTOCOL_VERSION)
SERVER_INFO = {"name": "blender-ai-bridge", "version": "0.4.105"}
TOOLS_TTL_MS = 60000
TASK_TTL_MS = 3600000
TASK_POLL_MS = 1000
HEALTH_CACHE_SECONDS = 0.1
# Short enough for quick recovery, long enough to cover a typical 1.6s tool gap.
HEALTH_FAILURE_CACHE_SECONDS = 3.0
HEALTH_CACHE_MAX = 128
_HEALTH_CACHE = {}
SELECTED_HEALTH_TIMEOUT = 2.0
AUTO_HEALTH_TIMEOUT = 0.35
TASK_TOOLS = {"submit_render_job": "render", "submit_export_job": "export", "bake_mesh_maps": "bake", "submit_propbr_job": "propbr", "submit_comfy_workflow": "comfy"}
PROXY_TOOLS = [
    {
        "name": "bridge_list_instances",
        "description": "List healthy local Blender bridge instances with pid, port, scene, blend file and version. No scene mutation.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "bridge_select_instance",
        "description": "Pin this MCP connection to one healthy Blender bridge instance. Subsequent bridge tools target it. No Blender scene mutation.",
        "inputSchema": {
            "type": "object",
            "properties": {"instance_id": {"type": "string", "minLength": 1}},
            "required": ["instance_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "bridge_release_instance",
        "description": "Clear the pinned Blender bridge instance and allow rediscovery (which requires exactly one running instance). No Blender scene mutation.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "bridge_pin_scene",
        "description": "Pin subsequent bridge calls on this MCP connection to a scene context by name. Tools see that scene through bpy.context.scene; the Blender window is not switched. No scene mutation.",
        "inputSchema": {
            "type": "object",
            "properties": {"scene_name": {"type": "string", "minLength": 1}},
            "required": ["scene_name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "bridge_release_scene",
        "description": "Clear the scene pin for this MCP connection. Subsequent bridge calls use normal Blender context. No scene mutation.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "bridge_call_status",
        "description": "Retrieve a timed-out bridge call by call_id. A running call may still mutate Blender; check its terminal result before considering another action.",
        "inputSchema": {
            "type": "object",
            "properties": {"call_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}},
            "required": ["call_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]
PROXY_TOOL_NAMES = {tool["name"] for tool in PROXY_TOOLS}


class RpcError(RuntimeError):
    pass


class UnsupportedVersion(RpcError):
    def __init__(self, requested):
        super().__init__(f"Unsupported MCP protocol version: {requested}")
        self.requested = requested


class CredentialRevoked(RpcError):
    pass


class LeaseRequired(RpcError):
    pass


class TransportResult(dict):
    """Private HTTP envelope data never enters JSON/MCP result dictionaries."""
    def __init__(self, public, private=None):
        super().__init__(public)
        self.private = private or {}


class StaleRecord(RuntimeError):
    pass


def local_request(record, method, path, body=None, headers=None, timeout=DEFAULT_TIMEOUT):
    connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=timeout)
    try:
        connection.request(
            method,
            path,
            body=body,
            headers={
                "Authorization": "Bearer " + record["token"],
                "Content-Type": "application/json",
                **record.get("_auth_headers", {}),
                **(headers or {}),
            },
        )
        response = connection.getresponse()
        data = response.read(MAX_MESSAGE_BYTES + 1)
        if len(data) > MAX_MESSAGE_BYTES:
            raise RuntimeError("Bridge response exceeded the transport limit")
        return response.status, data
    finally:
        connection.close()


def discover_all(headers=None, instance_id=None):
    selected_instance_id = instance_id
    candidates = []
    for path in sorted(DISCOVERY_DIR.glob("*.json")):
        if path.name == "pins.json":
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                continue
            instance_id = record.get("instance_id")
            token = record.get("token")
            port = record.get("port")
            session_id = record.get("session_id")
            pid = record.get("pid")
            if (
                not isinstance(instance_id, str) or not instance_id
                or not isinstance(token, str) or not token
                or type(port) is not int or not 1 <= port <= 65535
                or (session_id is not None and not isinstance(session_id, str))
                or (pid is not None and type(pid) is not int)
            ):
                continue
            probe_timeout = SELECTED_HEALTH_TIMEOUT if selected_instance_id else AUTO_HEALTH_TIMEOUT
            # Pinning is an identity filter, not a reason to health-check every
            # other (possibly stale) record first.
            if selected_instance_id and record.get("instance_id") != selected_instance_id:
                continue
            stat = path.stat()
            cache_key = (
                str(path.resolve()), stat.st_mtime_ns, stat.st_size,
                instance_id, session_id, pid, port, token,
                probe_timeout,
                json.dumps(headers or {}, sort_keys=True, separators=(",", ":")),
            )
            cached = _HEALTH_CACHE.get(cache_key)
            if cached and cached[0] > time.monotonic():
                if cached[1] is None:
                    continue
                health = cached[1]
                status = 200
            else:
                try:
                    status, data = local_request(record, "GET", "/health", headers=headers, timeout=probe_timeout)
                except (ConnectionError, TimeoutError, http.client.RemoteDisconnected):
                    # Briefly suppress repeated dead-end probes. This is keyed
                    # to the exact discovery record and expires quickly so a
                    # restarted bridge or reused port is rediscovered.
                    if len(_HEALTH_CACHE) >= HEALTH_CACHE_MAX:
                        _HEALTH_CACHE.clear()
                    _HEALTH_CACHE[cache_key] = (time.monotonic() + HEALTH_FAILURE_CACHE_SECONDS, None)
                    continue
                health = json.loads(data)
                if not isinstance(health, dict):
                    continue
                if status == 200 and health.get("instance_id") == record.get("instance_id"):
                    if len(_HEALTH_CACHE) >= HEALTH_CACHE_MAX:
                        _HEALTH_CACHE.clear()
                    _HEALTH_CACHE[cache_key] = (time.monotonic() + HEALTH_CACHE_SECONDS, health)
            if status == 200 and health.get("instance_id") == record.get("instance_id"):
                candidates.append(
                    {
                        **record,
                        "session_id": health.get("session_id"),
                        "scene_name": health.get("scene_name"),
                        "blend_file": health.get("blend_file"),
                        "blender_version": health.get("blender_version"),
                        "tools": health.get("tools"),
                    }
                )
        except (OSError, ValueError, http.client.HTTPException):
            continue
    return candidates


def discover(instance_id=None, headers=None):
    candidates = discover_all(headers=headers, instance_id=instance_id)
    if instance_id:
        candidates = [item for item in candidates if item.get("instance_id") == instance_id]
        if not candidates:
            raise RuntimeError(f"Blender bridge instance '{instance_id}' is not running")
    if not candidates:
        raise RuntimeError(
            "Blender AI Bridge is not running. Open Blender, enable the addon and press Start Bridge."
        )
    if len(candidates) != 1:
        ids = ", ".join(item["instance_id"] for item in candidates)
        raise RuntimeError(
            f"Several Blender instances are available; use bridge_select_instance with one of: {ids}"
        )
    return candidates[0]


def forward(record, request):
    status, data = local_request(
        record,
        "POST",
        "/rpc",
        body=json.dumps(request, separators=(",", ":")).encode("utf-8"),
        timeout=DEFAULT_TIMEOUT,
    )
    if status in {401, 403}:
        raise CredentialRevoked("CREDENTIAL_REVOKED: credential rejected; no admin fallback")
    try:
        response = json.loads(data)
    except ValueError as exc:
        raise RpcError(f"Bridge returned invalid JSON (HTTP {status})") from exc
    if status < 200 or status >= 300:
        raise RpcError(f"Bridge returned HTTP {status}: {str(response)[:300]}")
    if isinstance(response, dict) and "error" in response:
        error = response["error"]
        message = error.get("message") if isinstance(error, dict) else error
        if str(message).startswith(("CREDENTIAL_REVOKED","CREDENTIAL_EXPIRED","CREDENTIAL_PARENT_UNREACHABLE")):
            raise CredentialRevoked(str(message))
        if message == "LEASE_REQUIRED":
            raise LeaseRequired(message)
        raise RpcError(str(message))
    if not isinstance(response, dict) or "result" not in response:
        raise RpcError("Bridge response has no result")
    return TransportResult(response["result"], response.get("_bridge_private"))


def load_pins():
    try:
        data = json.loads(PINS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_pins(pins):
    try:
        DISCOVERY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = PINS_PATH.with_name(PINS_PATH.name + ".tmp")
        temp.write_text(json.dumps(pins, indent=2), encoding="utf-8")
        os.replace(temp, PINS_PATH)
    except OSError:
        pass


_UNSET_CREDENTIAL = object()


class Stdio:
    def __init__(self, instance_id=None, client_key=None, credential=_UNSET_CREDENTIAL):
        configured = client_key if client_key is not None else os.environ.get("BLENDER_AI_BRIDGE_CLIENT_KEY")
        if configured is not None and (not isinstance(configured, str) or not 1 <= len(configured) <= 128 or any(ord(c) < 32 or ord(c) == 127 for c in configured)):
            raise ValueError("client_key must be a nonempty string of at most 128 characters without controls")
        self.stable_client_key = configured is not None
        self.client_key = configured or uuid.uuid4().hex
        self.agent_name = ""
        self.agent_version = ""
        self.pinned_instance_id = instance_id
        self.selected_instance_id = None
        if credential is _UNSET_CREDENTIAL and "BLENDER_AI_BRIDGE_CREDENTIAL_FILE" in os.environ:
            try:
                credential_file = os.environ["BLENDER_AI_BRIDGE_CREDENTIAL_FILE"]
                if not credential_file: raise ValueError()
                credential = json.loads(Path(credential_file).read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                raise ValueError("CREDENTIAL_INVALID: explicit credential file") from None
        self.auth_mode = "explicit_credential" if credential is not _UNSET_CREDENTIAL else "admin_discovery"
        self.explicit_credential = None
        self.lease_context = {}
        self.child_credentials = {}
        self._acquire_nonces = {}
        self._pending_acquire = {}
        if credential is not _UNSET_CREDENTIAL:
            if (not isinstance(credential, dict) or not all(isinstance(credential.get(key),str) and 1<=len(credential[key])<=512 and not any(ord(c)<32 or ord(c)==127 for c in credential[key]) for key in ("instance_id", "host_epoch", "credential"))
                    or type(credential.get("port")) is not int or not 1<=credential["port"]<=65535
                    or (instance_id is not None and instance_id != credential["instance_id"])):
                raise ValueError("CREDENTIAL_INVALID: explicit credential file")
            self.explicit_credential = dict(credential)
            self.selected_instance_id = credential["instance_id"]
            self.record = self._credential_record(credential)
        else:
            self.record = None
        self.protocol_version = PROTOCOL_VERSION
        self.modern = False
        self.cancelled_tasks = set()
        self.pinned_scene = ""
        self.pin_loaded = False
        self._pin_instance_id = None
        if instance_id:
            self._load_pin_for(instance_id)
        self.known_tasks = {}
        self.subscriptions = {}
        self._write_lock = threading.Lock()
        self._forward_lock = threading.RLock()

    def respond(self, payload):
        # ASCII escapes keep non-ASCII names intact even when the client's
        # stdio encoding differs from UTF-8.
        line = json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def notify(self, method, params):
        self.respond({"jsonrpc": "2.0", "method": method, "params": params})

    def error(self, request_id, code, message, data=None):
        payload = {"code": code, "message": message}
        if data is not None:
            payload["data"] = data
        self.respond({"jsonrpc": "2.0", "id": request_id, "error": payload})

    @staticmethod
    def _credential_record(credential):
        return {"instance_id":credential["instance_id"], "host_epoch":credential["host_epoch"],
                "port":credential["port"], "token":credential["credential"],
                "_auth_headers":{"X-Blender-AI-Host-Epoch":credential["host_epoch"]}}

    def record_or_discover(self):
        if self.auth_mode == "explicit_credential" and self.record is None:
            raise CredentialRevoked("CREDENTIAL_REVOKED: explicit target cannot rediscover admin")
        if self.record is None:
            self.record = discover(self.selected_instance_id or self.pinned_instance_id, headers=self._identity_headers())
        if not self.pin_loaded or self._pin_instance_id != self.record.get("instance_id"):
            self._load_pin_for(self.record.get("instance_id"))
        return self.record

    def _load_pin_for(self, instance_id):
        self._pin_instance_id = instance_id
        self.pin_loaded = True
        self.pinned_scene = ""
        if not instance_id:
            return
        if not self.stable_client_key:
            return
        try:
            entry = json.loads(self._pin_path(instance_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(entry, dict) and isinstance(entry.get("scene"), str):
            self.pinned_scene = entry["scene"]

    def _pin_path(self, instance_id):
        namespace = json.dumps([str(instance_id), self.client_key], separators=(",", ":")).encode("utf-8")
        return DISCOVERY_DIR / "pins-v2" / (hashlib.sha256(namespace).hexdigest() + ".json")

    def _save_pin_for(self, instance_id, scene):
        if not self.stable_client_key or not instance_id:
            return False
        path = self._pin_path(instance_id)
        temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            if not scene:
                path.unlink(missing_ok=True)
                return True
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with temporary.open("x", encoding="utf-8") as handle:
                json.dump({"scene": scene}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            return True
        except OSError:
            return False
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _identity(self):
        return {"client_key": self.client_key, "name": self.agent_name, "version": self.agent_version}

    def _identity_headers(self):
        return {"X-Blender-AI-Client": json.dumps(self._identity(), ensure_ascii=True, separators=(",", ":"))}

    def _notify_pin(self):
        try:
            self.forward({"jsonrpc": "2.0", "id": "client-update", "method": "bridge/client_update", "params": {}})
            return True
        except CredentialRevoked:
            raise
        except Exception:
            return False

    def _public_instance(self, record):
        return {
            "instance_id": record.get("instance_id"),
            "pid": record.get("pid"),
            "port": record.get("port"),
            "session_id": record.get("session_id"),
            "scene_name": record.get("scene_name"),
            "blend_file": record.get("blend_file"),
            "blender_version": record.get("blender_version"),
            "tools": record.get("tools"),
            **{key: record.get(key) for key in ("slot_of", "slot_owner_client_key", "expires_at") if key in record},
            "selected": bool(self.record and self.record.get("instance_id") == record.get("instance_id")),
        }

    def _tool_result(self, payload, is_error=False):
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "structuredContent": payload,
            "isError": is_error,
        }

    def _proxy_tool(self, name, arguments):
        if name == "bridge_list_instances":
            if self.auth_mode == "explicit_credential":
                record = self.record_or_discover()
                status, data = local_request(record,"GET","/health",headers=self._identity_headers(),timeout=3)
                if status in {401,403}:
                    self.lease_context = {}; raise CredentialRevoked("CREDENTIAL_REVOKED")
                if status != 200: raise RpcError("CREDENTIAL_EXPIRED: explicit target unavailable")
                candidates = [self._public_instance({**record,**json.loads(data)})]
            else:
                candidates = [self._public_instance(record) for record in discover_all(headers=self._identity_headers())]
            selected = self.record.get("instance_id") if self.record else None
            return self._tool_result(
                {
                    "count": len(candidates),
                    "instances": candidates,
                    "selected_instance_id": selected,
                    "note": "Use bridge_select_instance to pin one; otherwise exactly one running instance is required.",
                }
            )
        if name == "bridge_select_instance":
            instance_id = str((arguments or {}).get("instance_id") or "").strip()
            if not instance_id:
                return self._tool_result({"error": "instance_id is required"}, is_error=True)
            try:
                if self.auth_mode == "explicit_credential":
                    credential = self.explicit_credential if instance_id == self.explicit_credential["instance_id"] else self.child_credentials.get(instance_id)
                    if credential is None: raise RpcError("CREDENTIAL_SCOPE_FORBIDDEN")
                    record = self._credential_record(credential)
                else:
                    record = discover(instance_id, headers=self._identity_headers())
                status, data = local_request(record,"GET","/health",headers=self._identity_headers(),timeout=3)
                if status in {401,403}:
                    self.lease_context = {}; raise CredentialRevoked("CREDENTIAL_REVOKED")
                if status != 200: raise RpcError("CREDENTIAL_EXPIRED: target unavailable")
                value=json.loads(data)
                if value.get("instance_id")!=instance_id: raise RpcError("CREDENTIAL_EXPIRED: target changed")
                forward(record,{"jsonrpc":"2.0","id":"select-update","method":"bridge/client_update",
                                "params":{"_meta":{"blender_ai_bridge/client":self._identity(),"blender_ai_bridge/pinned_scene":""}}})
            except CredentialRevoked:
                self.lease_context = {}; raise
            except Exception as exc:
                return self._tool_result({"error": str(exc), "instance_id": instance_id}, is_error=True)
            self.lease_context = {}
            self.selected_instance_id = instance_id
            self.record = record
            self._load_pin_for(instance_id)
            return self._tool_result(
                {
                    "selected": self._public_instance(record),
                    "pinned_scene": self.pinned_scene or None,
                    "note": "This MCP connection is now pinned to the selected Blender instance.",
                }
            )
        if name == "bridge_release_instance":
            previous = self.record.get("instance_id") if self.record else None
            if self.auth_mode == "explicit_credential":
                return self._tool_result({"error":"CREDENTIAL_SCOPE_FORBIDDEN: explicit target is fixed"},is_error=True)
            self.lease_context = {}
            self.selected_instance_id = None
            self.pinned_instance_id = None
            self.record = None
            self.pinned_scene = ""
            self.pin_loaded = False
            return self._tool_result({"released_instance_id": previous, "selected_instance_id": None})
        if name == "bridge_pin_scene":
            scene_name = str((arguments or {}).get("scene_name") or "").strip()
            if not scene_name:
                return self._tool_result({"error": "scene_name is required"}, is_error=True)
            if len(scene_name) > 255:
                return self._tool_result({"error": "scene_name must be at most 255 characters"}, is_error=True)
            try:
                record = self.record_or_discover()
            except Exception as exc:
                return self._tool_result({"error": str(exc)}, is_error=True)
            instance_id = str(record.get("instance_id") or "")
            previous = self.pinned_scene
            self.pinned_scene = scene_name
            try: backend_observed = self._notify_pin()
            except CredentialRevoked:
                self.pinned_scene = previous
                raise
            persisted = self._save_pin_for(instance_id, scene_name)
            return self._tool_result(
                {
                    "pinned_scene": scene_name,
                    "instance_id": instance_id or None,
                    "persisted": persisted,
                    "backend_observed": backend_observed,
                    "note": "Bridge calls on this connection now run with this scene in context; a configured stable client key restores only its own successfully saved pin. The Blender window is not switched.",
                }
            )
        if name == "bridge_release_scene":
            previous = self.pinned_scene
            try:
                record = self.record_or_discover()
                instance_id = str(record.get("instance_id") or "")
            except CredentialRevoked:
                raise
            except Exception:
                instance_id = ""
            self.pinned_scene = ""
            try: backend_observed = self._notify_pin()
            except CredentialRevoked:
                self.pinned_scene = previous
                raise
            persisted = self._save_pin_for(instance_id, "")
            self.pin_loaded = True
            return self._tool_result({"released_scene": previous, "pinned_scene": "", "instance_id": instance_id or None,
                                      "persisted": persisted, "backend_observed": backend_observed})
        if name == "bridge_call_status":
            call_id = (arguments or {}).get("call_id")
            if not isinstance(call_id, str) or len(call_id) != 32 or any(char not in "0123456789abcdef" for char in call_id):
                return self._tool_result({"error": "call_id must be 32 lowercase hexadecimal characters"}, is_error=True)
            try:
                status, data = local_request(self.record_or_discover(), "GET", "/calls/" + call_id, headers=self._identity_headers(), timeout=3)
                if status in {401,403}:
                    self.lease_context = {};raise CredentialRevoked("CREDENTIAL_REVOKED")
                payload = json.loads(data)
            except Exception as exc:
                return self._tool_result({"error": str(exc), "call_id": call_id}, is_error=True)
            return self._tool_result(payload, is_error=status != 200)
        return self._tool_result({"error": f"Unknown proxy tool: {name}"}, is_error=True)

    def forward(self, request):
        with self._forward_lock:
            for attempt in range(2):
                # Resolve both instance and stable pin before capturing metadata.
                record = self.record_or_discover()
                forwarded = dict(request)
                params = dict(request.get("params") or {})
                meta = dict(params.get("_meta") or {})
                if "blender_ai_bridge/write_context" in meta or "blender_ai_bridge/acquire_nonce" in meta:
                    raise RpcError("RESERVED_META: caller cannot provide authority secrets")
                if params.get("name") == "write_lease_acquire":
                    nonce_key = json.dumps([record.get("instance_id"),record.get("host_epoch"),params.get("arguments") or {}],sort_keys=True,separators=(",",":"))
                    if nonce_key not in self._pending_acquire:
                        if len(self._pending_acquire)>=128: raise RpcError("LEASE_RECEIPT_CAPACITY")
                        self._pending_acquire[nonce_key] = uuid.uuid4().hex
                    meta["blender_ai_bridge/acquire_nonce"] = self._pending_acquire[nonce_key]
                if self.lease_context:
                    meta["blender_ai_bridge/write_context"] = dict(self.lease_context)
                meta["blender_ai_bridge/client"] = self._identity()
                meta["blender_ai_bridge/pinned_scene"] = self.pinned_scene
                params["_meta"] = meta
                forwarded["params"] = params
                try:
                    result = forward(record, forwarded)
                    private = getattr(result, "private", {})
                    if private.get("write_context"):
                        self.lease_context = dict(private["write_context"])
                        if params.get("name") == "write_lease_acquire":self._pending_acquire.pop(nonce_key,None)
                    if private.get("child_credentials"):
                        self.child_credentials.update(private["child_credentials"])
                    if params.get("name") == "write_lease_release":
                        self.lease_context = {}
                    return dict(result)
                except CredentialRevoked:
                    self.lease_context = {}; self._pending_acquire.clear()
                    raise
                except (StaleRecord, ConnectionRefusedError):
                    if self.auth_mode == "explicit_credential":
                        self.lease_context = {}
                        raise CredentialRevoked("CREDENTIAL_EXPIRED: explicit target unavailable")
                    self.record = record
                    if attempt:
                        raise

    def _request_meta(self, params):
        meta = params.get("_meta") if isinstance(params, dict) else None
        if meta is None:
            return {}
        if not isinstance(meta, dict):
            raise RpcError("params._meta must be an object")
        if "blender_ai_bridge/write_context" in meta or "blender_ai_bridge/acquire_nonce" in meta:
            raise RpcError("RESERVED_META: caller cannot provide authority secrets")
        return meta

    def _observe_version(self, meta):
        version = meta.get("io.modelcontextprotocol/protocolVersion")
        if not version:
            return
        if version not in SUPPORTED_VERSIONS:
            raise UnsupportedVersion(version)
        self.protocol_version = version
        self.modern = version == MODERN_PROTOCOL_VERSION

    def _tasks_opted_in(self, params):
        if not self.modern:
            return False
        meta = self._request_meta(params)
        capabilities = meta.get("io.modelcontextprotocol/clientCapabilities") or {}
        extensions = capabilities.get("extensions") if isinstance(capabilities, dict) else None
        return isinstance(extensions, dict) and "io.modelcontextprotocol/tasks" in extensions

    def _task_payload(self, task_id, status, created_at, result=None, status_message=None, error=None, result_type="task"):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payload = {
            "resultType": result_type,
            "taskId": task_id,
            "status": status,
            "createdAt": created_at or now,
            "lastUpdatedAt": now,
            "pollIntervalMs": TASK_POLL_MS,
            "ttlMs": TASK_TTL_MS,
            "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
        }
        if result is not None:
            payload["result"] = result
        if status_message:
            payload["statusMessage"] = status_message
        if error is not None:
            payload["error"] = error
        return payload

    @staticmethod
    def _failed_task_result(message, data=None):
        result = {"content": [{"type": "text", "text": message}], "isError": True}
        if isinstance(data, dict):
            result["structuredContent"] = {"status": "error", "data": data}
        return result

    def _completed_with_error(self, task_id, created_at, message, data=None):
        return self._task_payload(
            task_id,
            "completed",
            created_at,
            result=self._failed_task_result(message, data),
            status_message=message,
            result_type="complete",
        )

    def _task_from_tool_result(self, name, result):
        kind = TASK_TOOLS.get(name)
        if not kind or not isinstance(result, dict) or result.get("isError"):
            return None
        envelope_data = result.get("structuredContent") or {}
        data = envelope_data.get("data") if isinstance(envelope_data, dict) else None
        data = data if isinstance(data, dict) else {}
        if kind == "comfy":
            identifier = data.get("prompt_id")
        else:
            identifier = (data.get("job") or {}).get("job_id")
        if not identifier:
            return None
        task_id = f"{kind}-{identifier}"
        created = data.get("created_at") or (data.get("job") or {}).get("created_at")
        return self._task_payload(task_id, "working", created)

    def _task_state(self, task_id):
        if task_id in self.cancelled_tasks:
            return self._task_payload(task_id, "cancelled", None, result_type="complete")
        if "-" not in task_id:
            return None
        kind, identifier = task_id.split("-", 1)
        if kind in {"render", "export", "bake", "propbr"}:
            result = self.forward(
                {"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {"name": "get_render_job", "arguments": {"job_id": identifier}}}
            )
            if result.get("isError"):
                return None
            envelope_data = result.get("structuredContent") or {}
            data = envelope_data.get("data") or {}
            job = data.get("job") or {}
            status = job.get("status")
            created = job.get("created_at")
            if status == "completed":
                return self._task_payload(task_id, "completed", created, result=result, result_type="complete")
            if status == "cancelled":
                return self._task_payload(task_id, "cancelled", created, result_type="complete")
            if status in {"failed", "timeout"}:
                message = job.get("error") or f"{kind} job ended with status '{status}'"
                return self._completed_with_error(task_id, created, message, data)
            return self._task_payload(task_id, "working", created, result_type="complete")
        if kind == "comfy":
            result = self.forward(
                {"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {"name": "get_comfy_job", "arguments": {"prompt_id": identifier}}}
            )
            if result.get("isError"):
                return None
            envelope_data = result.get("structuredContent") or {}
            data = envelope_data.get("data") or {}
            status = data.get("state")
            if status == "completed":
                return self._task_payload(task_id, "completed", None, result=result, result_type="complete")
            if status == "failed":
                message = "ComfyUI workflow failed; inspect the stored outputs and ComfyUI console for the node error."
                return self._completed_with_error(task_id, None, message, data)
            if status == "unknown":
                message = "ComfyUI no longer knows this prompt id (expired from history or removed from the queue)."
                return self._completed_with_error(task_id, None, message, data)
            return self._task_payload(task_id, "working", None, result_type="complete")
        return None

    def _task_cancel(self, task_id):
        if "-" not in task_id:
            return False
        kind, identifier = task_id.split("-", 1)
        if kind in {"render", "export", "bake", "propbr"}:
            result = self.forward(
                {"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {"name": "cancel_render_job", "arguments": {"job_id": identifier}}}
            )
        elif kind == "comfy":
            result = self.forward(
                {"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {"name": "cancel_comfy_job", "arguments": {"prompt_id": identifier}}}
            )
        else:
            return False
        envelope_data = result.get("structuredContent") or {}
        data = envelope_data.get("data") or {}
        if not result.get("isError") and data.get("cancelled"):
            self.cancelled_tasks.add(task_id)
        return True

    def _cancel_subscription(self, params):
        request_id = params.get("requestId", params.get("request_id"))
        if request_id is None:
            return
        subscription = self.subscriptions.pop(str(request_id), None)
        if subscription is not None:
            subscription["stop"].set()

    def _subscribe(self, request_id, params):
        notifications = params.get("notifications") if isinstance(params, dict) else None
        notifications = notifications if isinstance(notifications, dict) else {}
        requested = notifications.get("taskIds") or []
        if not isinstance(requested, list):
            raise RpcError("params.notifications.taskIds must be an array")
        requested = [str(item).strip() for item in requested if isinstance(item, str) and str(item).strip()]
        if requested and not self._tasks_opted_in(params):
            self.error(
                request_id,
                -32021,
                "Missing required client capability",
                {"requiredCapabilities": {"extensions": {"io.modelcontextprotocol/tasks": {}}}},
            )
            return
        known = [task_id for task_id in requested if task_id in self.known_tasks]
        subscription_id = str(request_id) if request_id is not None else ""
        previous = self.subscriptions.pop(subscription_id, None)
        if previous is not None:
            previous["stop"].set()
        ack = {"notifications": {"taskIds": known}, "_meta": {"io.modelcontextprotocol/subscriptionId": subscription_id}}
        if not known:
            self.notify("notifications/subscriptions/acknowledged", ack)
            return
        subscription = {"task_ids": known, "stop": threading.Event(), "last_status": {}}
        self.subscriptions[subscription_id] = subscription
        self.notify("notifications/subscriptions/acknowledged", ack)
        thread = threading.Thread(target=self._task_notifier, args=(subscription_id, subscription), daemon=True)
        thread.start()

    def _task_notifier(self, subscription_id, subscription):
        try:
            while not subscription["stop"].is_set():
                all_terminal = True
                for task_id in list(subscription["task_ids"]):
                    if subscription["stop"].is_set():
                        return
                    try:
                        task = self._task_state(task_id)
                    except Exception:
                        task = None
                    if task is None:
                        continue
                    status = task.get("status") or "working"
                    if subscription["last_status"].get(task_id) != status:
                        subscription["last_status"][task_id] = status
                        params = {key: value for key, value in task.items() if key != "resultType"}
                        meta = dict(params.get("_meta") or {})
                        meta["io.modelcontextprotocol/subscriptionId"] = subscription_id
                        params["_meta"] = meta
                        self.notify("notifications/tasks", params)
                    if status not in {"completed", "failed", "cancelled"}:
                        all_terminal = False
                if all_terminal:
                    return
                if subscription["stop"].wait(TASK_POLL_MS / 1000.0):
                    return
        finally:
            if self.subscriptions.get(subscription_id) is subscription:
                self.subscriptions.pop(subscription_id, None)

    def _modern_result(self, result, cacheable=False):
        if not self.modern:
            return result
        payload = dict(result)
        payload["resultType"] = "complete"
        meta = dict(payload.get("_meta") or {})
        meta["io.modelcontextprotocol/serverInfo"] = SERVER_INFO
        payload["_meta"] = meta
        if cacheable:
            payload["ttlMs"] = TOOLS_TTL_MS
            payload["cacheScope"] = "private"
        return payload

    def _discover_result(self):
        return {
            "resultType": "complete",
            "supportedVersions": list(SUPPORTED_VERSIONS),
            "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/tasks": {}}},
            "instructions": (
                "Local Blender bridge. Tools require Blender to be running with the add-on "
                "and the bridge started. Calls mutate the active .blend unless annotations say otherwise."
            ),
            "ttlMs": TOOLS_TTL_MS,
            "cacheScope": "private",
            "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
        }

    def handle(self, request):
        request_id = request.get("id") if isinstance(request, dict) else None
        try:
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise RpcError("Expected a JSON-RPC 2.0 object")
            method = request.get("method")
            params = request.get("params") or {}
            is_notification = "id" not in request

            if method == "initialize":
                info = params.get("clientInfo") or {}
                if not isinstance(info, dict):
                    raise RpcError("clientInfo must be an object")
                def label(value, maximum):
                    return " ".join(str(value or "").split())[:maximum]
                self.agent_name = label(info.get("name"), 120)
                self.agent_version = label(info.get("version"), 64)
                self.modern = False
                self.protocol_version = params.get("protocolVersion") or PROTOCOL_VERSION
                if not is_notification:
                    self.respond(
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "protocolVersion": self.protocol_version,
                                "capabilities": {
                                    "tools": {},
                                    "extensions": {"io.modelcontextprotocol/tasks": {}},
                                },
                                "serverInfo": SERVER_INFO,
                            },
                        }
                    )
                return
            if method == "notifications/cancelled":
                self._cancel_subscription(params)
                return
            if method == "notifications/initialized" or is_notification:
                return
            if method == "server/discover":
                meta = self._request_meta(params)
                self._observe_version(meta)
                self.modern = True
                self.protocol_version = MODERN_PROTOCOL_VERSION
                self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._discover_result()})
                return
            if method == "subscriptions/listen":
                if not self.modern:
                    raise RpcError("Subscriptions require MCP 2026-07-28")
                self._subscribe(request_id, params)
                return
            meta = self._request_meta(params)
            self._observe_version(meta)
            if method == "ping":
                self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result({})})
                return
            if method == "tools/list":
                try:
                    result = self.forward(
                        {"jsonrpc": "2.0", "id": request_id, "method": "tools/list", "params": {}},
                    )
                except Exception as exc:
                    result = {"tools": [], "selection_required": True, "note": str(exc)}
                tools = list(result.get("tools") or [])
                existing = {tool.get("name") for tool in tools}
                tools.extend(tool for tool in PROXY_TOOLS if tool["name"] not in existing)
                result["tools"] = tools
                self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result(result, cacheable=True)})
                return
            if method == "tools/call":
                name = params.get("name")
                arguments = params.get("arguments") or {}
                if name in PROXY_TOOL_NAMES:
                    result = self._proxy_tool(name, arguments)
                    self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result(result)})
                    return
                operation_key = meta.get("blender_ai_bridge/operation_key")
                forwarded_meta = {}
                if operation_key is not None:
                    forwarded_meta["blender_ai_bridge/operation_key"] = operation_key
                if self.pinned_scene:
                    forwarded_meta["blender_ai_bridge/pinned_scene"] = self.pinned_scene
                result = self.forward(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {
                            "name": name,
                            "arguments": arguments,
                            **({"_meta": forwarded_meta} if forwarded_meta else {}),
                        },
                    },
                )
                if self._tasks_opted_in(params):
                    task = self._task_from_tool_result(name, result)
                    if task is not None:
                        self.known_tasks[task["taskId"]] = True
                        self.respond({"jsonrpc": "2.0", "id": request_id, "result": task})
                        return
                self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result(result)})
                return
            if method in {"tasks/get", "tasks/cancel", "tasks/update"}:
                if not self.modern:
                    raise RpcError("Tasks extension requires MCP 2026-07-28")
                task_id = params.get("taskId") or params.get("task_id")
                if not isinstance(task_id, str) or not task_id.strip():
                    raise RpcError("params.taskId is required")
                task_id = task_id.strip()
                input_responses = params.get("inputResponses")
                if input_responses is not None and not isinstance(input_responses, dict):
                    raise RpcError("params.inputResponses must be an object")
                task = self._task_state(task_id)
                if task is None:
                    self.error(request_id, -32001, f"Task not found: {task_id}", {"taskId": task_id})
                    return
                if method == "tasks/get":
                    self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result(task)})
                    return
                if method == "tasks/cancel":
                    self._task_cancel(task_id)
                self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result({})})
                return
            if method == "resources/list":
                self.respond(
                    {"jsonrpc": "2.0", "id": request_id, "result": self._modern_result({"resources": []}, cacheable=True)}
                )
                return
            if method == "prompts/list":
                self.respond(
                    {"jsonrpc": "2.0", "id": request_id, "result": self._modern_result({"prompts": []}, cacheable=True)}
                )
                return
            if method == "logging/setLevel":
                self.respond({"jsonrpc": "2.0", "id": request_id, "result": self._modern_result({})})
                return
            self.error(request_id, -32601, f"Method not found: {method}")
        except UnsupportedVersion as exc:
            self.error(
                request_id,
                -32022,
                str(exc),
                {"requested": exc.requested, "supported": list(SUPPORTED_VERSIONS)},
            )
        except LeaseRequired as exc:
            # Clients that surface only error.message still need the next step here.
            self.error(request_id, -32000, str(exc) + ": call observe_write_context, then "
                       "write_lease_acquire(scene_id, expected_revision=revision); reads need "
                       "execute_bpy_script(read_only=true)", {
                "hint": (
                    "For an authorized action, call observe_write_context for the target scene, "
                    "then call write_lease_acquire with the returned scene_id and revision "
                    "(pass revision as expected_revision). After acquiring the lease, retry "
                    "the original call through the same proxy process. Reads need no lease: "
                    "inspection tools, viewport_state, ui_context and execute_bpy_script with "
                    "read_only=true. viewport_frame and ui_observe require a lease."
                ),
            })
        except Exception as exc:
            self.error(request_id, -32000, str(exc))


def loop(instance_id=None, client_key=None):
    bridge = Stdio(instance_id, client_key=client_key)
    while True:
        line = sys.stdin.buffer.readline(MAX_MESSAGE_BYTES + 1)
        if not line:
            break
        if len(line) > MAX_MESSAGE_BYTES:
            bridge.error(None, -32600, "MCP message too large")
            break
        try:
            request = json.loads(line)
        except ValueError:
            bridge.error(None, -32700, "Invalid JSON")
            continue
        bridge.handle(request)


def configuration(client):
    command = sys.executable
    script = str(Path(__file__).resolve())
    if client == "codex":
        return (
            "[mcp_servers.blender_bridge]\n"
            f"command = {json.dumps(command)}\n"
            f"args = [{json.dumps(script)}]\n"
            "tool_timeout_sec = 610\n"
        )
    return json.dumps(
        {"mcpServers": {"blender_bridge": {"command": command, "args": [script]}}},
        indent=2,
    )


def list_instances():
    rows = []
    for path in sorted(DISCOVERY_DIR.glob("*.json")):
        if path.name == "pins.json":
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            rows.append(
                {
                    "instance_id": record.get("instance_id"),
                    "pid": record.get("pid"),
                    "port": record.get("port"),
                    "scene_name": record.get("scene_name"),
                    "blender_version": record.get("blender_version"),
                }
            )
        except (OSError, ValueError):
            continue
    print(json.dumps(rows, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", choices=("claude", "qoder", "codex"))
    parser.add_argument("--client-key", help="Stable descriptive client namespace (or BLENDER_AI_BRIDGE_CLIENT_KEY)")
    parser.add_argument("--instance", help="Pin one running Blender instance")
    parser.add_argument("--list", action="store_true", help="List discovered Blender instances")
    options = parser.parse_args()
    if options.config:
        print(configuration(options.config))
        return
    if options.list:
        list_instances()
        return
    loop(options.instance, options.client_key)


if __name__ == "__main__":
    main()

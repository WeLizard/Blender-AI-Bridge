# SPDX-License-Identifier: GPL-3.0-or-later
"""Client core shared by the MCP stdio proxy and the `bab` CLI (standard library only).

Discovery of running bridges, the authenticated loopback HTTP transport, and one
client session: instance selection, the per-client scene pin, the private write
lease context and the proxy-side bridge_* tools. Never imports bpy.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import time
import uuid
from pathlib import Path

DISCOVERY_DIR = Path(os.environ.get("BLENDER_AI_BRIDGE_DISCOVERY_DIR") or (Path.home() / ".blender-ai-bridge"))
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
DEFAULT_TIMEOUT = 610
HEALTH_CACHE_SECONDS = 0.1
# Short enough for quick recovery, long enough to cover a typical 1.6s tool gap.
HEALTH_FAILURE_CACHE_SECONDS = 3.0
HEALTH_CACHE_MAX = 128
_HEALTH_CACHE = {}
SELECTED_HEALTH_TIMEOUT = 2.0
AUTO_HEALTH_TIMEOUT = 0.35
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
RESERVED_META = ("blender_ai_bridge/write_context", "blender_ai_bridge/acquire_nonce")


class RpcError(RuntimeError):
    pass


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


def validate_client_key(value):
    if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 128 or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("client_key must be a nonempty string of at most 128 characters without controls")
    return value


_UNSET_CREDENTIAL = object()


class BridgeSession:
    """One logical client of the bridge: identity, target instance, scene pin and lease.

    The MCP proxy keeps one session per stdio connection. The CLI keeps one per
    process and persists the lease context between processes (see bab_cli.py).
    """

    def __init__(self, instance_id=None, client_key=None, credential=_UNSET_CREDENTIAL):
        configured = client_key if client_key is not None else os.environ.get("BLENDER_AI_BRIDGE_CLIENT_KEY")
        validate_client_key(configured)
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
        self._lease_context = {}
        self.child_credentials = {}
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
        self.pinned_scene = ""
        self.pin_loaded = False
        self._pin_instance_id = None
        if instance_id:
            self._load_pin_for(instance_id)

    # The private lease context changes only through this property so that a
    # persistent client (the CLI) can mirror every change to its state file.
    @property
    def lease_context(self):
        return self._lease_context

    @lease_context.setter
    def lease_context(self, value):
        self._lease_context = dict(value or {})
        self._lease_changed()

    def _lease_changed(self):
        """Hook for persistent clients; the MCP proxy keeps the lease in memory only."""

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

    def proxy_call(self, name, arguments):
        """Run one bridge_* proxy tool. Returns (payload, is_error); credential loss raises."""
        arguments = arguments or {}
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
            return {
                "count": len(candidates),
                "instances": candidates,
                "selected_instance_id": selected,
                "note": "Use bridge_select_instance to pin one; otherwise exactly one running instance is required.",
            }, False
        if name == "bridge_select_instance":
            instance_id = str(arguments.get("instance_id") or "").strip()
            if not instance_id:
                return {"error": "instance_id is required"}, True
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
                return {"error": str(exc), "instance_id": instance_id}, True
            self.lease_context = {}
            self.selected_instance_id = instance_id
            self.record = record
            self._load_pin_for(instance_id)
            return {
                "selected": self._public_instance(record),
                "pinned_scene": self.pinned_scene or None,
                "note": "This MCP connection is now pinned to the selected Blender instance.",
            }, False
        if name == "bridge_release_instance":
            previous = self.record.get("instance_id") if self.record else None
            if self.auth_mode == "explicit_credential":
                return {"error":"CREDENTIAL_SCOPE_FORBIDDEN: explicit target is fixed"}, True
            self.lease_context = {}
            self.selected_instance_id = None
            self.pinned_instance_id = None
            self.record = None
            self.pinned_scene = ""
            self.pin_loaded = False
            return {"released_instance_id": previous, "selected_instance_id": None}, False
        if name == "bridge_pin_scene":
            scene_name = str(arguments.get("scene_name") or "").strip()
            if not scene_name:
                return {"error": "scene_name is required"}, True
            if len(scene_name) > 255:
                return {"error": "scene_name must be at most 255 characters"}, True
            try:
                record = self.record_or_discover()
            except Exception as exc:
                return {"error": str(exc)}, True
            instance_id = str(record.get("instance_id") or "")
            previous = self.pinned_scene
            self.pinned_scene = scene_name
            try: backend_observed = self._notify_pin()
            except CredentialRevoked:
                self.pinned_scene = previous
                raise
            persisted = self._save_pin_for(instance_id, scene_name)
            return {
                "pinned_scene": scene_name,
                "instance_id": instance_id or None,
                "persisted": persisted,
                "backend_observed": backend_observed,
                "note": "Bridge calls on this connection now run with this scene in context; a configured stable client key restores only its own successfully saved pin. The Blender window is not switched.",
            }, False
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
            return {"released_scene": previous, "pinned_scene": "", "instance_id": instance_id or None,
                    "persisted": persisted, "backend_observed": backend_observed}, False
        if name == "bridge_call_status":
            call_id = arguments.get("call_id")
            if not isinstance(call_id, str) or len(call_id) != 32 or any(char not in "0123456789abcdef" for char in call_id):
                return {"error": "call_id must be 32 lowercase hexadecimal characters"}, True
            try:
                status, data = local_request(self.record_or_discover(), "GET", "/calls/" + call_id, headers=self._identity_headers(), timeout=3)
                if status in {401,403}:
                    self.lease_context = {};raise CredentialRevoked("CREDENTIAL_REVOKED")
                payload = json.loads(data)
            except Exception as exc:
                return {"error": str(exc), "call_id": call_id}, True
            return payload, status != 200
        return {"error": f"Unknown proxy tool: {name}"}, True

    def forward(self, request):
        for attempt in range(2):
            # Resolve both instance and stable pin before capturing metadata.
            record = self.record_or_discover()
            forwarded = dict(request)
            params = dict(request.get("params") or {})
            meta = dict(params.get("_meta") or {})
            if any(key in meta for key in RESERVED_META):
                raise RpcError("RESERVED_META: caller cannot provide authority secrets")
            if params.get("name") == "write_lease_acquire":
                nonce_key = json.dumps([record.get("instance_id"),record.get("host_epoch"),params.get("arguments") or {}],sort_keys=True,separators=(",",":"))
                if nonce_key not in self._pending_acquire:
                    if len(self._pending_acquire)>=128: raise RpcError("LEASE_RECEIPT_CAPACITY")
                    self._pending_acquire[nonce_key] = uuid.uuid4().hex
                    self._lease_changed()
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
                    if params.get("name") == "write_lease_acquire":self._pending_acquire.pop(nonce_key,None)
                    self.lease_context = dict(private["write_context"])
                if private.get("child_credentials"):
                    self.child_credentials.update(private["child_credentials"])
                if params.get("name") == "write_lease_release":
                    self.lease_context = {}
                return dict(result)
            except CredentialRevoked:
                self._pending_acquire.clear(); self.lease_context = {}
                raise
            except (StaleRecord, ConnectionRefusedError):
                if self.auth_mode == "explicit_credential":
                    self.lease_context = {}
                    raise CredentialRevoked("CREDENTIAL_EXPIRED: explicit target unavailable")
                self.record = record
                if attempt:
                    raise

# SPDX-License-Identifier: GPL-3.0-or-later
"""Localhost HTTP bridge, discovery record and request routing."""

from __future__ import annotations

import hmac
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import time
import uuid
from pathlib import Path

import bpy

from . import client_context, execution, prefs, principal_auth, write_leases, revision_context, authority_guard
from .private_http import PrivateDelivery
from . import tools as registry
from .tools.contract import _error as contract_error


class PinnedSceneMissing(LookupError):
    pass

DISCOVERY_DIR = Path(os.environ.get("BLENDER_AI_BRIDGE_DISCOVERY_DIR") or (Path.home() / ".blender-ai-bridge"))
MAX_BODY_BYTES = 8 * 1024 * 1024
STATE = {
    "server": None,
    "thread": None,
    "token": None,
    "instance_id": None,
    "session_id": None,
    "port": None,
    "started_at": None,
    "scene_name": None,
    "blend_file": None,
    "blender_version": None,
    "online_access": None,
    "last_error": None,
    "calls": [],
    "request_timeout": 600,
}
_LOCK = threading.Lock()
_TIMER = None
_TICKS = 0
_ENABLED = False


def _python_executable():
    prefix = Path(sys.exec_prefix)
    candidates = [
        prefix / "bin" / "python.exe",
        prefix / "python.exe",
        prefix / "bin" / "python3.13",
        prefix / "bin" / "python3",
        prefix / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    if sys.executable and Path(sys.executable).name.lower().startswith("python"):
        return sys.executable
    return sys.executable


def _record_path():
    return DISCOVERY_DIR / f"{os.getpid()}.json"


def _atomic_write(path, data):
    DISCOVERY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, path)


def _update_meta():
    try:
        STATE["scene_name"] = bpy.context.scene.name if bpy.context.scene else None
        STATE["blend_file"] = bpy.path.basename(bpy.data.filepath) if bpy.data.filepath else None
        STATE["blender_version"] = bpy.app.version_string
        STATE["online_access"] = bool(getattr(bpy.app, "online_access", True))
        STATE["ui_control"] = not bool(getattr(bpy.app, "background", False))
    except Exception as exc:
        STATE["last_error"] = f"meta: {exc}"


def _slot_metadata():
    from .tools import slots
    if not slots.CHILD:
        return {}
    return {key: slots.CHILD.get(key) for key in ("slot_of", "slot_owner_client_key", "slot_owner_principal_id", "expires_at")}


def _record():
    return {
        **_slot_metadata(),
        "version": 1,
        "api": "blender-ai-bridge/0.1",
        "instance_id": STATE["instance_id"],
        "session_id": STATE["session_id"],
        "pid": os.getpid(),
        "port": STATE["port"],
        "token": STATE["token"],
        "host_epoch": principal_auth.AUTHORITY.host_epoch if principal_auth.AUTHORITY else None,
        "started_at": STATE["started_at"],
        "blender_version": STATE["blender_version"],
        "scene_name": STATE["scene_name"],
        "blend_file": STATE["blend_file"],
    }


def _write_record():
    if STATE["instance_id"] and STATE["port"]:
        _atomic_write(_record_path(), _record())


def health():
    from .tools import slots, gpu_config
    return {
        **_slot_metadata(),
        **slots.capabilities(),
        "shared_gpu": gpu_config.status(),
        "ok": True,
        "host_epoch": principal_auth.AUTHORITY.host_epoch if principal_auth.AUTHORITY else None,
        "instance_id": STATE["instance_id"],
        "session_id": STATE["session_id"],
        "pid": os.getpid(),
        "port": STATE["port"],
        "blender_version": STATE["blender_version"],
        "scene_name": STATE["scene_name"],
        "blend_file": STATE["blend_file"],
        "started_at": STATE["started_at"],
        "online_access": STATE["online_access"],
        "tools": len(registry.TOOLS),
        "ui_control": bool(STATE.get("ui_control")),
        "ui_viewport": bool(STATE.get("ui_control")),
    }


def _dispatch(request):
    principal_auth.require()
    params = request.get("params") or {}
    meta = params.get("_meta") or {}
    if not isinstance(meta, dict):
        raise ValueError("params._meta must be an object")
    declared = meta.get("blender_ai_bridge/client")
    if declared is not None and not isinstance(declared, dict):
        raise ValueError("client identity must be an object")
    declared = declared or {}
    actor = client_context.validate(declared.get("client_key", ""), declared.get("name", ""), declared.get("version", ""))
    client_context.observe(actor, meta.get("blender_ai_bridge/pinned_scene"))
    with client_context.scope(actor), write_leases.scope(meta.get(write_leases.META_KEY),meta.get("blender_ai_bridge/acquire_nonce")):
        return _dispatch_scoped(request)


def _dispatch_scoped(request):
    request_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}
    if method == "bridge/client_update":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"observed": True}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": params.get("protocolVersion") or "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "blender-ai-bridge", "version": "0.4.101"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": registry.list_tools()}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        authority_guard.fast_check(name,arguments)
        if name in {"write_lease_renew","write_lease_release","write_lease_status"}:
            from .tools import lease_tools, schema
            errors=schema.validate(arguments,lease_tools.TOOLS[name]["inputSchema"])
            if errors:raise ValueError("INVALID_INPUT")
            result=registry._text(lease_tools.TOOLS[name]["fn"](**arguments))
            return {"jsonrpc":"2.0","id":request_id,"result":result}
        if name in {"slot_job_status", "slot_job_cancel", "slot_job_cleanup"}:
            from .tools import slot_jobs
            result = slot_jobs.fast_call(name, arguments)
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        started = time.perf_counter()
        meta = params.get("_meta")
        pinned_scene = meta.get("blender_ai_bridge/pinned_scene") if isinstance(meta, dict) else None
        operation_key = meta.get("blender_ai_bridge/operation_key") if isinstance(meta, dict) else None
        if operation_key is not None and (not isinstance(operation_key, str) or not 1 <= len(operation_key) <= 128):
            raise ValueError("blender_ai_bridge/operation_key must be a nonempty string of at most 128 characters")
        payload_hash = hashlib.sha256(json.dumps(
            {"tool": name, "arguments": arguments, "pinned_scene": pinned_scene},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")).hexdigest()

        def invoke():
            # Lease is frozen at tool start, not while waiting in the queue.
            with client_context.scope(client_context.identity(), freeze=True):
                return invoke_scoped()

        def invoke_scoped():
            if not pinned_scene:
                return registry.call_tool(name, arguments)
            scene = bpy.data.scenes.get(str(pinned_scene))
            if scene is None:
                raise PinnedSceneMissing(f"Pinned scene '{pinned_scene}' not found")
            with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0]):
                return registry.call_tool(name, arguments)

        try:
            result = execution.submit(
                invoke,
                timeout=STATE.get("request_timeout") or 600,
                operation_key=json.dumps([STATE["session_id"], principal_auth.require()["principal_id"], operation_key], separators=(",", ":")) if operation_key is not None else None,
                actor={**client_context.identity(), "principal_id":principal_auth.require()["principal_id"]},
                payload_hash=payload_hash,
            )
        except execution.CallTimeout as exc:
            status = execution.status(exc.call_id) or {
                "call_id": exc.call_id,
                "status": exc.state,
                "effects": "unknown" if exc.state == "running" else "none",
            }
            if status["status"] == "succeeded":
                result = status["result"]
            else:
                status["message"] = (
                    "The call is still running. Retrieve its outcome with bridge_call_status; do not retry the mutation."
                    if status["status"] == "running"
                    else "The call was cancelled before execution; no effects occurred."
                    if status["status"] == "cancelled"
                    else "Retrieve the call outcome with bridge_call_status."
                )
                result = registry._text(status, is_error=True)
        except execution.CallCancelled as exc:
            result = registry._text(execution.status(exc.call_id) or {
                "call_id": exc.call_id, "status": "cancelled", "effects": "none",
            }, is_error=True)
        except execution.CallConflict as exc:
            result = registry._text({"error": "operation_key_conflict", "message": str(exc)}, is_error=True)
        except PinnedSceneMissing as exc:
            result = contract_error("SCENE_NOT_FOUND", str(exc), {"scene": str(pinned_scene)}, str(request_id) if request_id is not None else None)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        with _LOCK:
            STATE["calls"].append(
                {
                    "time": time.time(),
                    "tool": name,
                    "client_key": client_context.identity()["client_key"],
                    "principal_id": principal_auth.require()["principal_id"],
                    "agent_label": client_context.identity()["agent_label"],
                    "is_error": bool(result.get("isError")) if isinstance(result, dict) else False,
                    "elapsed_ms": elapsed,
                }
            )
            STATE["calls"] = STATE["calls"][-50:]
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    raise ValueError(f"Unknown method '{method}'")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BlenderAIBridge/0.1"

    def log_message(self, fmt, *args):
        return

    def _allowed(self):
        if self.headers.get("Origin"):
            return False
        host = self.headers.get("Host")
        port = STATE.get("port")
        if host and port and host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            return False
        header = self.headers.get("Authorization", "")
        if principal_auth.AUTHORITY is None or not header.startswith("Bearer "):
            return False
        try:
            self.principal = principal_auth.AUTHORITY.authenticate(header[7:], self.headers.get("X-Blender-AI-Host-Epoch"))
            return True
        except ValueError:
            return False

    def _send(self, status, payload=None, text=None):
        if text is not None:
            body = text.encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _unauthorized(self):
        self._send(403, payload={"error":"CREDENTIAL_REVOKED"})

    def do_OPTIONS(self):
        self._unauthorized()

    def do_GET(self):
        if not self._allowed():
            self._unauthorized()
            return
        declared = self.headers.get("X-Blender-AI-Client")
        if declared:
            try:
                declared = json.loads(declared)
                actor = client_context.validate(declared.get("client_key", ""), declared.get("name", ""), declared.get("version", ""))
                client_context.observe(actor)
            except (ValueError, AttributeError):
                self._send(400, text="Invalid client identity")
                return
        if self.path == "/health":
            self._send(200, health())
        elif self.path == "/tools":
            self._send(200, {"tools": registry.list_tools()})
        elif self.path.startswith("/calls/"):
            call_id = self.path[len("/calls/"):]
            if len(call_id) != 32 or any(char not in "0123456789abcdef" for char in call_id):
                self._send(400, text="Invalid call id")
                return
            state = execution.status(call_id)
            if state is not None and state.get("creator",{}).get("principal_id") != self.principal["principal_id"]:
                state = None
            self._send(200 if state is not None else 404, state or {"error": "Call not found or expired"})
        else:
            self._send(404, text="Not found")

    def do_POST(self):
        if not self._allowed():
            self._unauthorized()
            return
        if self.path != "/rpc":
            self._send(404, text="Not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send(400, text="Invalid Content-Length")
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send(413, text="Request body missing or too large")
            return
        raw = self.rfile.read(length)
        request = None
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("Expected one JSON object")
            with principal_auth.scope(self.principal):
                response = _dispatch(request)
                params=request.get("params") or {};meta=params.get("_meta") or {}
                result=response.get("result") or {}
                successful=not result.get("isError")
                declaration=authority_guard.effect_manifest.declaration_for(params.get("name"),params.get("arguments"))
                nonce=meta.get("blender_ai_bridge/acquire_nonce") if params.get("name")=="write_lease_acquire" and successful else None
                if write_leases.MANAGER is not None:
                    # Refresh the holder's context after every leased call, failed ones included:
                    # the lease stays open and rebased, so the proxy must not keep a stale revision.
                    response=PrivateDelivery(write_leases.MANAGER).attach(response,self.principal,acquire_nonce=nonce,
                        write_context=meta.get(write_leases.META_KEY),lease_call=declaration is not None
                        and authority_guard.effect_manifest.requires_lease(declaration))
                if successful and params.get('name') in {'slot_open','slot_list'}:
                    from .tools import slots
                    if slots.MANAGER is not None:
                        credentials={}
                        with slots.MANAGER.lock:identifiers=tuple(slots.MANAGER.active)
                        for identifier in identifiers:
                            try:child=slots.MANAGER.private_child_credential(self.principal,identifier)
                            except ValueError:continue
                            if child:credentials[child['instance_id']]=child
                        if credentials:
                            private=dict(response.get('_bridge_private') or {})
                            private['child_credentials']=credentials
                            response={**response,'_bridge_private':private}
        except Exception as exc:
            request_id = request.get("id") if isinstance(request, dict) else None
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32000, "message": str(exc)},
            }
            STATE["last_error"] = f"{type(exc).__name__}: {exc}"
        self._send(200, response)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def _install_revision_handlers():
    from bpy.app.handlers import persistent
    for name, callback in (("load_pre",revision_context.invalidate),("undo_post",revision_context.undo_changed),
                           ("redo_post",revision_context.undo_changed),("depsgraph_update_post",revision_context.notify)):
        handlers=getattr(bpy.app.handlers,name)
        if callback not in handlers:handlers.append(persistent(callback))


def grant_credential(path,role):
    """Owner local UI only. Exclusive private file creation; no secret in public records."""
    if threading.current_thread() is not threading.main_thread() or principal_auth._CURRENT.get() is not None:
        raise ValueError("CREDENTIAL_LOCAL_UI_ONLY")
    if principal_auth.AUTHORITY is None:raise ValueError("BRIDGE_NOT_RUNNING")
    issued=principal_auth.AUTHORITY.grant(role)
    payload={**issued,"instance_id":STATE["instance_id"],"port":STATE["port"]}
    try:
        descriptor=os.open(os.fspath(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(descriptor,"w",encoding="utf-8") as handle:
            json.dump(payload,handle);handle.flush();os.fsync(handle.fileno())
    except BaseException:
        principal_auth.AUTHORITY.revoke(issued["principal_id"])
        raise
    return {"principal_id":issued["principal_id"],"role":role}


def revoke_credential(principal_id):
    if threading.current_thread() is not threading.main_thread() or principal_auth._CURRENT.get() is not None:
        raise ValueError("CREDENTIAL_LOCAL_UI_ONLY")
    principal_auth.AUTHORITY.revoke(principal_id)
    if write_leases.MANAGER is not None:write_leases.MANAGER.status()
    return {"revoked":True,"principal_id":principal_id}


def start():
    if STATE["server"] is not None:
        return dict(STATE)
    from .tools import gpu_config
    gpu_config.initialize()
    _update_meta()
    preferred = int(prefs.get("preferred_port", 0))
    attempts = [preferred, 0] if preferred else [0]
    last_error = None
    for port in attempts:
        try:
            server = _Server(("127.0.0.1", port), Handler)
            break
        except OSError as exc:
            last_error = exc
            server = None
    if server is None:
        STATE["last_error"] = f"Could not bind: {last_error}"
        raise RuntimeError(STATE["last_error"])

    STATE.update(
        {
            "server": server,
            "token": secrets.token_urlsafe(32),
            "instance_id": str(uuid.uuid4()),
            "session_id": str(uuid.uuid4()),
            "port": server.server_address[1],
            "started_at": time.time(),
            "last_error": None,
            "calls": [],
            "request_timeout": prefs.request_timeout(),
        }
    )
    from .tools import slots, heavy_admission
    principal_auth.AUTHORITY = principal_auth.Authority(STATE["token"],child_scope=slots.CHILD["slot_id"] if slots.CHILD else "")
    if slots.CHILD and slots.CHILD.get('delegated_auth'):
        issued=slots.CHILD['delegated_auth']
        def validate_parent():
            return heavy_admission.request(slots.CHILD['control'],'auth_validate',
                {'principal_id':issued['principal_id'],'credential_epoch':issued['credential_epoch']},timeout=.5).get('valid') is True
        principal_auth.AUTHORITY.import_delegation(issued,validate_parent)
    write_leases.MANAGER = write_leases.LeaseManager(principal_auth.AUTHORITY.validate)
    revision_context.initialize(principal_auth.AUTHORITY.host_epoch)
    _install_revision_handlers()
    from .tools import viewport
    viewport.install_focus_tracking()
    prefs.sync_runtime()
    thread = threading.Thread(target=server.serve_forever, name="blender-ai-bridge", daemon=True)
    thread.start()
    STATE["thread"] = thread
    _write_record()
    return {key: value for key, value in STATE.items() if key not in {"server", "thread", "token", "calls"}}


def stop():
    server = STATE.get("server")
    if server is None:
        return False
    from .tools import render_jobs
    try:
        render_jobs.stop_owned_propbr()
    finally:
        _stop_http(server)
    return True


def _stop_http(server):
    try:
        server.shutdown()
        server.server_close()
    finally:
        thread = STATE.get("thread")
        if thread:
            thread.join(timeout=2)
        try:
            _record_path().unlink(missing_ok=True)
        except OSError:
            pass
        STATE.update(
            {
                "server": None,
                "thread": None,
                "token": None,
                "instance_id": None,
                "session_id": None,
                "port": None,
                "started_at": None,
            }
        )


def _timer():
    global _TICKS
    execution.pump_once()
    _TICKS += 1
    if _TICKS % 20 == 0:
        _update_meta()
    return 0.05


def _start_once():
    if not _ENABLED:
        return None
    try:
        start()
    except Exception as exc:
        STATE["last_error"] = f"start: {exc}"
    return None


def start_async():
    bpy.app.timers.register(_start_once, first_interval=0.5)


def register():
    global _TIMER, _ENABLED
    _ENABLED = True
    if _TIMER is None:
        _TIMER = _timer
        bpy.app.timers.register(_timer, persistent=True, first_interval=0.05)


def unregister():
    global _TIMER, _ENABLED
    _ENABLED = False
    stop()
    execution.clear()
    client_context.clear()
    for name, callback in (("load_pre",revision_context.invalidate),("undo_post",revision_context.undo_changed),
                           ("redo_post",revision_context.undo_changed),("depsgraph_update_post",revision_context.notify)):
        handlers=getattr(bpy.app.handlers,name)
        if callback in handlers:handlers.remove(callback)
    from .tools import viewport
    viewport.remove_focus_tracking()
    if _TIMER is not None:
        try:
            bpy.app.timers.unregister(_timer)
        except ValueError:
            pass
        _TIMER = None


def on_load_post(*_args):
    revision_context.invalidate()
    _update_meta()
    if STATE["server"] is not None:
        _write_record()


def mcp_config():
    shim = Path(__file__).resolve().parent / "mcp_server.py"
    command = _python_executable()
    return {
        "mcpServers": {
            "blender_bridge": {
                "command": command,
                "args": [str(shim)],
            }
        }
    }

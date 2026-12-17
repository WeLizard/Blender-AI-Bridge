#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""MCP stdio proxy for Blender AI Bridge (standard library only).

The proxy speaks MCP JSON-RPC on stdin/stdout and forwards tool calls to the
addon's authenticated localhost HTTP server. It never imports bpy.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path


def _load_core():
    """bridge_client.py sits next to this file; it runs as a script, not a package."""
    if __package__:
        from . import bridge_client
        return bridge_client
    spec = importlib.util.spec_from_file_location(
        "blender_ai_bridge_client", Path(__file__).resolve().with_name("bridge_client.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = _load_core()
MAX_MESSAGE_BYTES = core.MAX_MESSAGE_BYTES
PROTOCOL_VERSION = "2025-03-26"
MODERN_PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_VERSIONS = (PROTOCOL_VERSION, MODERN_PROTOCOL_VERSION)
SERVER_INFO = {"name": "blender-ai-bridge", "version": "0.4.107"}
TOOLS_TTL_MS = 60000
TASK_TTL_MS = 3600000
TASK_POLL_MS = 1000
TASK_TOOLS = {"submit_render_job": "render", "submit_export_job": "export", "bake_mesh_maps": "bake", "submit_propbr_job": "propbr", "submit_comfy_workflow": "comfy"}
PROXY_TOOLS = core.PROXY_TOOLS
PROXY_TOOL_NAMES = core.PROXY_TOOL_NAMES
RpcError = core.RpcError
CredentialRevoked = core.CredentialRevoked
LeaseRequired = core.LeaseRequired
TransportResult = core.TransportResult
StaleRecord = core.StaleRecord
local_request = core.local_request
discover_all = core.discover_all
discover = core.discover
forward = core.forward


class UnsupportedVersion(RpcError):
    def __init__(self, requested):
        super().__init__(f"Unsupported MCP protocol version: {requested}")
        self.requested = requested


class Stdio(core.BridgeSession):
    """MCP framing over one BridgeSession; the session logic lives in bridge_client.py."""

    def __init__(self, instance_id=None, client_key=None, credential=core._UNSET_CREDENTIAL):
        super().__init__(instance_id, client_key=client_key, credential=credential)
        self.protocol_version = PROTOCOL_VERSION
        self.modern = False
        self.cancelled_tasks = set()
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

    def _tool_result(self, payload, is_error=False):
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "structuredContent": payload,
            "isError": is_error,
        }

    def _proxy_tool(self, name, arguments):
        payload, is_error = self.proxy_call(name, arguments)
        return self._tool_result(payload, is_error=is_error)

    def forward(self, request):
        # Task notifier threads share this session with the stdio loop.
        with self._forward_lock:
            return super().forward(request)

    def _request_meta(self, params):
        meta = params.get("_meta") if isinstance(params, dict) else None
        if meta is None:
            return {}
        if not isinstance(meta, dict):
            raise RpcError("params._meta must be an object")
        if any(key in meta for key in core.RESERVED_META):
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
    for path in sorted(core.DISCOVERY_DIR.glob("*.json")):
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

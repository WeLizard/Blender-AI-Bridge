# SPDX-License-Identifier: GPL-3.0-or-later
"""Proxy-level multi-instance selection test with fake healthy bridges."""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SHIM = PROJECT / "addon" / "blender_ai_bridge" / "mcp_server.py"


def load_proxy():
    spec = importlib.util.spec_from_file_location("bridge_proxy_instances", SHIM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def start_fake(instance_id, scene_name):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def _json(self, payload, status=200):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                self._json({"ok": True, "instance_id": instance_id, "session_id": "session-" + instance_id, "pid": 1, "scene_name": scene_name, "blend_file": scene_name + ".blend", "blender_version": "5.2.2", "tools": 54})
            elif self.path.startswith("/calls/"):
                self._json({"call_id": self.path[7:], "status": "succeeded", "result": {"ok": True}})
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            request = json.loads(self.rfile.read(length) or b"{}")
            method = request.get("method")
            if method == "bridge/client_update":
                result = {"observed": True}
            elif method == "tools/list":
                result = {"tools": [{"name": "fake_tool", "description": "fake", "inputSchema": {"type": "object"}}]}
            elif method == "tools/call":
                result = {"content": [{"type": "text", "text": instance_id}], "structuredContent": {"instance_id": instance_id, "tool": request.get("params", {}).get("name"), "meta": request.get("params", {}).get("_meta")}, "isError": False}
            else:
                self._json({"jsonrpc": "2.0", "id": request.get("id"), "error": {"code": -32601, "message": "unknown"}})
                return
            self._json({"jsonrpc": "2.0", "id": request.get("id"), "result": result})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class Capture:
    def __init__(self):
        self.buffer = io.StringIO()

    def __enter__(self):
        self.previous = sys.stdout
        sys.stdout = self.buffer
        return self

    def __exit__(self, *args):
        sys.stdout = self.previous

    def payload(self):
        lines = [line for line in self.buffer.getvalue().splitlines() if line.strip()]
        if not lines:
            return None
        return json.loads(lines[-1])


def main():
    tmp = Path(tempfile.mkdtemp(prefix="bridge-proxy-instances-"))
    servers = []
    proxy = load_proxy()
    previous_dir = proxy.core.DISCOVERY_DIR
    checks = {}
    try:
        proxy.core.DISCOVERY_DIR = tmp
        for instance_id, scene in (("inst-one", "SceneOne"), ("inst-two", "SceneTwo")):
            server = start_fake(instance_id, scene)
            servers.append(server)
            record = {
                "version": 1,
                "api": "blender-ai-bridge/0.1",
                "instance_id": instance_id,
                "session_id": "session-" + instance_id,
                "pid": 1000 + len(servers),
                "port": server.server_address[1],
                "token": "token-" + instance_id,
                "scene_name": scene,
                "blend_file": scene + ".blend",
                "blender_version": "5.2.2",
            }
            (tmp / f"{instance_id}.json").write_text(json.dumps(record), encoding="utf-8")

        stdio = proxy.Stdio()
        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            listed = capture.payload()["result"]
        names = {tool["name"] for tool in listed.get("tools", [])}
        checks["list_with_two_instances"] = names.issuperset({"bridge_list_instances", "bridge_select_instance", "bridge_release_instance", "bridge_call_status"})

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "bridge_list_instances", "arguments": {}}})
            listed_instances = capture.payload()["result"]
        instances = (listed_instances.get("structuredContent") or {}).get("instances", [])
        checks["list_instances"] = len(instances) == 2 and {item.get("instance_id") for item in instances} == {"inst-one", "inst-two"}

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bridge_select_instance", "arguments": {"instance_id": "inst-two"}}})
            selected = capture.payload()["result"]
        selected_payload = selected.get("structuredContent") or {}
        checks["select_instance"] = (
            selected_payload.get("selected", {}).get("instance_id") == "inst-two"
            and stdio.record is not None
            and stdio.record.get("instance_id") == "inst-two"
        )

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})
            listed_after = capture.payload()["result"]
        checks["bridge_tools_after_select"] = any(tool["name"] == "fake_tool" for tool in listed_after.get("tools", []))

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "fake_tool", "arguments": {}}})
            forwarded = capture.payload()["result"]
        checks["forward_selected"] = (forwarded.get("structuredContent") or {}).get("instance_id") == "inst-two"

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 51, "method": "tools/call", "params": {"name": "fake_tool", "arguments": {}, "_meta": {"blender_ai_bridge/operation_key": "once"}}})
            keyed = capture.payload()["result"]
        checks["operation_key_forwarded"] = (keyed.get("structuredContent") or {}).get("meta", {}).get("blender_ai_bridge/operation_key") == "once"

        call_id = "a" * 32
        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 52, "method": "tools/call", "params": {"name": "bridge_call_status", "arguments": {"call_id": call_id}}})
            status = capture.payload()["result"]
        checks["call_status"] = (status.get("structuredContent") or {}).get("call_id") == call_id

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "bridge_release_instance", "arguments": {}}})
            released = capture.payload()["result"]
        checks["release_instance"] = (released.get("structuredContent") or {}).get("released_instance_id") == "inst-two" and stdio.record is None

        with Capture() as capture:
            stdio.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "bridge_select_instance", "arguments": {"instance_id": "missing"}}})
            missing = capture.payload()["result"]
        checks["select_missing"] = missing.get("isError") is True
    finally:
        proxy.core.DISCOVERY_DIR = previous_dir
        for server in servers:
            server.shutdown()
            server.server_close()
        shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("PROXY_INSTANCES_OK" if all(checks.values()) else "PROXY_INSTANCES_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

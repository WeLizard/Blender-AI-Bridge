# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local ComfyUI queue status using a fake server."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402
from blender_ai_bridge.tools import comfy_bridge  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/queue":
            payload = {
                "queue_running": [[0, "run-1", {}, {}, []]],
                "queue_pending": [[1, "pend-1", {}, {}, []], [2, "pend-2", {}, {}, []]],
            }
        elif parsed.path == "/history":
            payload = {
                "hist-1": {"status": {"completed": True, "status_str": "success", "messages": []}},
                "hist-2": {"status": {"completed": False, "status_str": "error", "messages": [["error", {}]]}},
            }
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    initial_objects = len(bpy.context.scene.objects)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    previous = comfy_bridge.BASE_URL
    comfy_bridge.BASE_URL = f"http://127.0.0.1:{server.server_port}"
    checks = {}
    try:
        result, envelope = call("comfy_queue", {"limit": 20})
        data = envelope.get("data") or {}
        checks["queue"] = (
            not result.get("isError")
            and envelope.get("status") == "complete"
            and data.get("running") == ["run-1"]
            and data.get("pending") == ["pend-1", "pend-2"]
            and data.get("running_count") == 1
            and data.get("pending_count") == 2
            and data.get("history_count") == 2
            and data.get("history", [{}])[0].get("completed") is True
            and data.get("history", [{}, {}])[1].get("completed") is False
            and data.get("read_only") is True
        )
        limited_result, limited = call("comfy_queue", {"limit": 1})
        checks["limit"] = (
            not limited_result.get("isError")
            and (limited.get("data") or {}).get("history_count") == 1
            and (limited.get("data") or {}).get("limit") == 1
        )
        invalid_result, invalid = call("comfy_queue", {"limit": 0})
        checks["invalid_limit"] = invalid_result.get("isError") is True and code(invalid) == "INVALID_INPUT"
    finally:
        server.shutdown()
        server.server_close()
        comfy_bridge.BASE_URL = "http://127.0.0.1:1"
    down_result, down = call("comfy_queue", {})
    checks["unavailable"] = down_result.get("isError") is True and code(down) == "CAPABILITY_UNAVAILABLE"
    comfy_bridge.BASE_URL = previous
    checks["no_mutation"] = len(bpy.context.scene.objects) == initial_objects

    print(json.dumps({"checks": checks}, indent=2))
    print("COMFY_QUEUE_OK" if all(checks.values()) else "COMFY_QUEUE_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

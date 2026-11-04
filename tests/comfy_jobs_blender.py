# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for generic ComfyUI workflow jobs using a fake server."""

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

REQUESTS = []


class Handler(BaseHTTPRequestHandler):
    def _send(self, payload, status=200):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/queue":
            self._send(
                {
                    "queue_running": [[0, "p-run", {}, {}, []]],
                    "queue_pending": [[1, "p-pend", {}, {}, []]],
                }
            )
        elif parsed.path == "/history/p-done":
            self._send(
                {
                    "p-done": {
                        "status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}},
                    }
                }
            )
        elif parsed.path == "/history/p-fail":
            self._send({"p-fail": {"status": {"completed": False, "status_str": "error", "messages": [["error", {}]]}, "outputs": {}}})
        else:
            self._send({})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        REQUESTS.append({"path": self.path, "body": body})
        if self.path == "/prompt":
            workflow = body.get("prompt") or {}
            if workflow.get("__fail__"):
                self._send({"prompt_id": None, "node_errors": {"1": "bad node"}})
            else:
                self._send({"prompt_id": "p-new", "number": 1, "node_errors": {}})
        elif self.path == "/queue":
            self._send({"deleted": body.get("delete") or []})
        else:
            self._send({}, 404)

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
        workflow = {"1": {"class_type": "KSampler", "inputs": {}}}
        submit_result, submitted = call("submit_comfy_workflow", {"workflow": workflow, "client_id": "test-client"})
        submit_data = submitted.get("data") or {}
        posted = next((item["body"] for item in REQUESTS if item["path"] == "/prompt"), {})
        checks["submit"] = (
            not submit_result.get("isError")
            and submit_data.get("prompt_id") == "p-new"
            and submit_data.get("client_id") == "test-client"
            and posted.get("prompt") == workflow
        )
        bad_result, bad = call("submit_comfy_workflow", {"workflow": {}})
        checks["bad_workflow"] = bad_result.get("isError") is True and code(bad) == "INVALID_INPUT"
        reject_result, rejected = call("submit_comfy_workflow", {"workflow": {"__fail__": True}})
        checks["node_errors"] = reject_result.get("isError") is True and code(rejected) == "COMFY_WORKFLOW_INVALID"

        done_result, done = call("get_comfy_job", {"prompt_id": "p-done"})
        done_data = done.get("data") or {}
        checks["completed"] = (
            not done_result.get("isError")
            and done_data.get("state") == "completed"
            and done_data.get("completed") is True
            and done_data.get("outputs", [{}])[0].get("filename") == "out.png"
        )
        failed_result, failed = call("get_comfy_job", {"prompt_id": "p-fail"})
        checks["failed"] = not failed_result.get("isError") and (failed.get("data") or {}).get("state") == "failed"
        running_result, running = call("get_comfy_job", {"prompt_id": "p-run"})
        checks["running"] = not running_result.get("isError") and (running.get("data") or {}).get("state") == "running"
        pending_result, pending = call("get_comfy_job", {"prompt_id": "p-pend"})
        checks["queued"] = not pending_result.get("isError") and (pending.get("data") or {}).get("state") == "queued"
        unknown_result, unknown = call("get_comfy_job", {"prompt_id": "p-missing"})
        checks["unknown"] = not unknown_result.get("isError") and (unknown.get("data") or {}).get("state") == "unknown"

        cancel_result, cancelled = call("cancel_comfy_job", {"prompt_id": "p-pend"})
        delete_request = next((item["body"] for item in REQUESTS if item["path"] == "/queue"), {})
        checks["cancel_queued"] = (
            not cancel_result.get("isError")
            and (cancelled.get("data") or {}).get("cancelled") is True
            and delete_request.get("delete") == ["p-pend"]
        )
        running_cancel_result, running_cancel = call("cancel_comfy_job", {"prompt_id": "p-run"})
        checks["cancel_running_refused"] = running_cancel_result.get("isError") is True and code(running_cancel) == "CAPABILITY_UNAVAILABLE"
        finished_cancel_result, finished_cancel = call("cancel_comfy_job", {"prompt_id": "p-done"})
        checks["cancel_finished"] = not finished_cancel_result.get("isError") and (finished_cancel.get("data") or {}).get("cancelled") is False
        missing_cancel_result, missing_cancel = call("cancel_comfy_job", {"prompt_id": "p-missing"})
        checks["cancel_missing"] = missing_cancel_result.get("isError") is True and code(missing_cancel) == "COMFY_JOB_NOT_FOUND"
    finally:
        server.shutdown()
        server.server_close()
        comfy_bridge.BASE_URL = "http://127.0.0.1:1"
    down_result, down = call("get_comfy_job", {"prompt_id": "p-done"})
    checks["unavailable"] = down_result.get("isError") is True and code(down) == "CAPABILITY_UNAVAILABLE"
    comfy_bridge.BASE_URL = previous
    checks["no_mutation"] = len(bpy.context.scene.objects) == initial_objects

    print(json.dumps({"checks": checks}, indent=2))
    print("COMFY_JOBS_OK" if all(checks.values()) else "COMFY_JOBS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

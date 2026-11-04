# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end MCP tasks extension against a headless Blender render job."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
BLENDER = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe")
HOLD = PROJECT / "tests" / "hold_blender.py"
SHIM = PROJECT / "addon" / "blender_ai_bridge" / "mcp_server.py"
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {"extensions": {"io.modelcontextprotocol/tasks": {}}},
}


def send(process, payload):
    process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
    process.stdin.flush()


def receive(process, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = process.stdout.readline()
        if line:
            return json.loads(line)
        time.sleep(0.01)
    raise TimeoutError("No MCP response")


def main():
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--python", str(HOLD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    instance = None
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            line = blender.stdout.readline()
            if not line:
                continue
            if "BRIDGE_READY" in line:
                instance = line.strip().split()[1]
                break
        if not instance:
            raise RuntimeError("Blender bridge did not start")
        time.sleep(0.3)

        proxy = subprocess.Popen(
            [sys.executable, str(SHIM), "--instance", instance],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        checks = {}
        try:
            send(proxy, {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": META}})
            discovered = receive(proxy)
            extensions = (discovered.get("result", {}).get("capabilities", {}).get("extensions") or {})
            checks["discover"] = "io.modelcontextprotocol/tasks" in extensions

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "submit_render_job",
                        "arguments": {"frame": 1, "width": 32, "height": 32, "samples": 1, "timeout_seconds": 120},
                        "_meta": META,
                    },
                },
            )
            created = receive(proxy)
            task = created.get("result") or {}
            task_id = task.get("taskId")
            checks["created"] = (
                task.get("resultType") == "task"
                and isinstance(task_id, str)
                and task_id.startswith("render-")
                and task.get("status") == "working"
                and task.get("pollIntervalMs") == 1000
            )

            final = None
            deadline = time.time() + 120
            while time.time() < deadline and task_id:
                send(proxy, {"jsonrpc": "2.0", "id": 3, "method": "tasks/get", "params": {"taskId": task_id, "_meta": META}})
                response = receive(proxy)
                final = response.get("result") or {}
                if final.get("status") in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.5)
            checks["completed"] = (
                final is not None
                and final.get("resultType") == "complete"
                and final.get("status") == "completed"
                and final.get("taskId") == task_id
                and isinstance(final.get("lastUpdatedAt"), str)
                and final.get("ttlMs") == 3600000
                and isinstance(final.get("result"), dict)
                and final.get("result", {}).get("structuredContent", {}).get("data", {}).get("job", {}).get("status") == "completed"
            )
            completed_output = (
                final.get("result", {}).get("structuredContent", {}).get("data", {}).get("job", {}).get("result", {}).get("output_path")
                if final else None
            )
            checks["output"] = bool(completed_output) and Path(completed_output).is_file()

            send(proxy, {"jsonrpc": "2.0", "id": 4, "method": "tasks/get", "params": {"taskId": "render-missing", "_meta": META}})
            missing = receive(proxy)
            checks["missing"] = missing.get("error", {}).get("code") == -32001

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tasks/update",
                    "params": {"taskId": task_id, "inputResponses": {"unused": {}}, "_meta": META},
                },
            )
            updated = receive(proxy)
            updated_result = updated.get("result") or {}
            checks["update_ack"] = updated_result.get("resultType") == "complete" and "status" not in updated_result

            send(proxy, {"jsonrpc": "2.0", "id": 6, "method": "tasks/cancel", "params": {"taskId": task_id, "_meta": META}})
            cancelled = receive(proxy)
            cancelled_result = cancelled.get("result") or {}
            checks["cancel_finished"] = cancelled_result.get("resultType") == "complete" and "status" not in cancelled_result

            send(proxy, {"jsonrpc": "2.0", "id": 7, "method": "tasks/get", "params": {"taskId": task_id, "_meta": META}})
            after_cancel = receive(proxy)
            checks["still_completed"] = (after_cancel.get("result") or {}).get("status") == "completed"
        finally:
            proxy.terminate()
            try:
                proxy.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proxy.kill()
        print(json.dumps({"checks": checks}, indent=2))
        print("MCP_TASKS_OK" if all(checks.values()) else "MCP_TASKS_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        blender.terminate()
        try:
            blender.wait(timeout=10)
        except subprocess.TimeoutExpired:
            blender.kill()
            blender.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())

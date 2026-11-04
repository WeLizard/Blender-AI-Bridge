# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end task status notifications on the MCP stdio proxy."""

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
META_NO_TASKS = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}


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
            discover = receive(proxy)
            checks["discover"] = "io.modelcontextprotocol/tasks" in (discover.get("result", {}).get("capabilities", {}).get("extensions") or {})

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "submit_render_job",
                        "arguments": {"frame": 1, "width": 64, "height": 64, "samples": 4, "timeout_seconds": 120},
                        "_meta": META,
                    },
                },
            )
            created = receive(proxy)
            task = created.get("result") or {}
            task_id = task.get("taskId")
            checks["created"] = task.get("resultType") == "task" and task.get("status") == "working" and bool(task_id)

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "subscriptions/listen",
                    "params": {"notifications": {"taskIds": [task_id]}, "_meta": META},
                },
            )
            ack = receive(proxy)
            ack_params = ack.get("params") or {}
            checks["ack"] = (
                ack.get("method") == "notifications/subscriptions/acknowledged"
                and task_id in ((ack_params.get("notifications") or {}).get("taskIds") or [])
                and (ack_params.get("_meta") or {}).get("io.modelcontextprotocol/subscriptionId") == "3"
            )

            statuses = []
            completed = None
            deadline = time.time() + 120
            while time.time() < deadline:
                message = receive(proxy, timeout=30)
                if message.get("method") != "notifications/tasks":
                    continue
                params = message.get("params") or {}
                if params.get("taskId") != task_id:
                    continue
                checks["subscription_meta"] = (params.get("_meta") or {}).get("io.modelcontextprotocol/subscriptionId") == "3"
                checks["no_result_type"] = "resultType" not in params
                statuses.append(params.get("status"))
                if params.get("status") in {"completed", "failed", "cancelled"}:
                    completed = params
                    break
            output = ((completed or {}).get("result") or {}).get("structuredContent", {}).get("data", {}).get("job", {}).get("result", {}).get("output_path")
            checks["completed"] = (
                completed is not None
                and completed.get("status") == "completed"
                and isinstance(completed.get("result"), dict)
                and bool(output)
                and Path(output).is_file()
            )
            checks["statuses"] = bool(statuses) and statuses[-1] == "completed" and all(status in {"working", "completed"} for status in statuses)

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "subscriptions/listen",
                    "params": {"notifications": {"taskIds": [task_id]}, "_meta": META_NO_TASKS},
                },
            )
            missing_capability = receive(proxy)
            checks["missing_capability"] = missing_capability.get("error", {}).get("code") == -32021

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "subscriptions/listen",
                    "params": {"notifications": {"taskIds": ["render-missing"]}, "_meta": META},
                },
            )
            unknown_ack = receive(proxy)
            checks["unknown_task_ack"] = (
                unknown_ack.get("method") == "notifications/subscriptions/acknowledged"
                and (unknown_ack.get("params") or {}).get("notifications", {}).get("taskIds") == []
            )
        finally:
            proxy.terminate()
            try:
                proxy.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proxy.kill()
        print(json.dumps({"checks": checks}, indent=2))
        print("MCP_TASK_NOTIFICATIONS_OK" if all(checks.values()) else "MCP_TASK_NOTIFICATIONS_FAIL: assertions")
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

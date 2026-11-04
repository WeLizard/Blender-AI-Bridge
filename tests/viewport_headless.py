# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless contract for GUI-only viewport tools."""

import json
import sys
import threading
import time
import traceback
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402

sys.path.insert(0, str(PROJECT / "tests"))
from smoke_blender import rpc  # noqa: E402

VIEWPORT_TOOLS = {"viewport_state", "viewport_frame", "viewport_navigate"}
UI_TOOLS = {"ui_context", "ui_observe", "ui_act", "ui_call_status"}


def error_code(result):
    env = result.get("structuredContent") or {}
    errors = env.get("errors") or []
    return errors[0].get("code") if errors else env.get("code")


def main():
    results = {}
    failure = {}

    def client():
        try:
            for _ in range(100):
                if server.STATE["port"]:
                    break
                time.sleep(0.05)
            port = server.STATE["port"]
            token = server.STATE["token"]
            tools = rpc("tools/list", port=port, token=token)["tools"]
            results["names"] = [tool["name"] for tool in tools]
            results["state"] = rpc(
                "tools/call", {"name": "viewport_state", "arguments": {}}, 1, port, token
            )
            results["frame"] = rpc(
                "tools/call",
                {"name": "viewport_frame", "arguments": {"max_width": 128}},
                2,
                port,
                token,
            )
            results["navigate"] = rpc(
                "tools/call",
                {"name": "viewport_navigate", "arguments": {"action": "orbit_left", "amount": 0.1}},
                3,
                port,
                token,
            )
            results["ui_context"] = rpc(
                "tools/call", {"name": "ui_context", "arguments": {}}, 4, port, token
            )
            results["ui_observe"] = rpc(
                "tools/call", {"name": "ui_observe", "arguments": {}}, 5, port, token
            )
            results["ui_act"] = rpc(
                "tools/call",
                {"name": "ui_act", "arguments": {"action": "shading.set", "name": "SOLID"}},
                6,
                port,
                token,
            )
            results["ui_call_status"] = rpc(
                "tools/call",
                {"name": "ui_call_status", "arguments": {"receipt_id": "missing-receipt"}},
                7,
                port,
                token,
            )
            results["done"] = True
        except Exception as exc:
            failure["error"] = f"{type(exc).__name__}: {exc}"
            failure["traceback"] = traceback.format_exc()

    blender_ai_bridge.register()
    try:
        server.start()
        thread = threading.Thread(target=client, daemon=True)
        thread.start()
        deadline = time.time() + 60
        while not results.get("done") and not failure and time.time() < deadline:
            execution.pump_once()
            time.sleep(0.01)
        thread.join(timeout=2)
        if failure:
            print(failure["error"])
            print(failure["traceback"])
            print("VIEWPORT_HEADLESS_FAIL: exception")
            return 1
        names = set(results.get("names") or [])
        checks = {
            "viewport_tools_registered": VIEWPORT_TOOLS.issubset(names),
            "ui_tools_registered": UI_TOOLS.issubset(names),
            "state_headless": error_code(results["state"]) == "HEADLESS_VIEWPORT_UNAVAILABLE",
            "frame_headless": error_code(results["frame"]) == "HEADLESS_VIEWPORT_UNAVAILABLE",
            "navigate_headless": error_code(results["navigate"]) == "HEADLESS_VIEWPORT_UNAVAILABLE",
            "ui_context_headless": error_code(results["ui_context"]) == "HEADLESS_UI_UNAVAILABLE",
            "ui_observe_headless": error_code(results["ui_observe"]) == "HEADLESS_UI_UNAVAILABLE",
            "ui_act_headless": error_code(results["ui_act"]) == "HEADLESS_UI_UNAVAILABLE",
            "ui_call_status_missing": error_code(results["ui_call_status"]) == "RECEIPT_NOT_FOUND",
        }
        print(json.dumps({"tools": sorted(VIEWPORT_TOOLS | UI_TOOLS), "checks": checks}, indent=2))
        print("VIEWPORT_HEADLESS_OK" if all(checks.values()) else "VIEWPORT_HEADLESS_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

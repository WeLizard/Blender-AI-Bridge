# SPDX-License-Identifier: GPL-3.0-or-later
"""Live GUI test for ui_context/ui_observe/ui_act through the bridge RPC.

Every UI setting touched by the test is restored before the process exits.
Run with Blender open, the bridge started and one instance discoverable.
"""

from __future__ import annotations

import http.client
import json
import sys
from pathlib import Path

DISCOVERY_DIR = Path.home() / ".blender-ai-bridge"
UI_TOOLS = {"ui_context", "ui_observe", "ui_act"}


def discover():
    candidates = []
    for path in sorted(DISCOVERY_DIR.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=3)
            connection.request("GET", "/health", headers={"Authorization": "Bearer " + record["token"]})
            response = connection.getresponse()
            health = json.loads(response.read())
            connection.close()
            if response.status == 200 and health.get("instance_id") == record.get("instance_id"):
                candidates.append(record)
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            continue
    if len(candidates) != 1:
        raise RuntimeError(f"Expected one live bridge instance, found {len(candidates)}")
    return candidates[0]


def rpc(record, method, params, request_id=1, timeout=180):
    payload = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=timeout)
    connection.request(
        "POST",
        "/rpc",
        body=payload.encode("utf-8"),
        headers={"Authorization": "Bearer " + record["token"], "Content-Type": "application/json"},
    )
    response = connection.getresponse()
    body = json.loads(response.read())
    connection.close()
    if response.status != 200 or "error" in body:
        raise RuntimeError(f"RPC {method} failed: {response.status} {str(body)[:500]}")
    return body["result"]


def call(record, name, arguments=None):
    return rpc(record, "tools/call", {"name": name, "arguments": arguments or {}})


def envelope(result):
    return result.get("structuredContent") or {}


def code(result):
    errors = envelope(result).get("errors") or []
    return errors[0].get("code") if errors else None


def target(context):
    candidates = []
    for window in context["windows"]:
        for area in window["areas"]:
            if area["type"] == "VIEW_3D":
                candidates.append((bool(area["selected"]), area["width"] * area["height"], window["window_index"], area["area_index"]))
    if not candidates:
        raise RuntimeError("No VIEW_3D area in ui_context")
    return max(candidates)[2:]


def main():
    checks = {}
    record = discover()
    tools = rpc(record, "tools/list", {})["tools"]
    names = {tool["name"] for tool in tools}
    checks["tools_registered"] = UI_TOOLS.issubset(names)
    checks["tool_count"] = len(tools)
    if not checks["tools_registered"]:
        print(json.dumps(checks, indent=2))
        return 1

    context = envelope(call(record, "ui_context"))
    checks["context_complete"] = context.get("status") == "complete"
    window_index, area_index = target(context["data"])
    viewport = context["data"]["windows"][window_index]["areas"][area_index]["active_space"]
    saved = {
        "shading": viewport["shading"],
        "overlays": viewport["overlays"],
        "gizmos": viewport["gizmos"],
        "sidebar": viewport["sidebar"],
    }
    saved_workspace = context["data"]["windows"][window_index]["workspace"]
    saved_mode = context["data"]["target"]["mode"]
    active_object = context["data"]["target"]["active_object"]
    initial_token = context["data"]["ui_token"]
    checks["ui_token"] = bool(initial_token)

    def act(**arguments):
        arguments.setdefault("window_index", window_index)
        arguments.setdefault("area_index", area_index)
        return envelope(call(record, "ui_act", arguments))

    try:
        other_shading = "WIREFRAME" if saved["shading"] != "WIREFRAME" else "SOLID"
        changed = act(action="shading.set", name=other_shading)
        checks["shading_set"] = (
            changed.get("status") == "complete"
            and changed["data"]["after"]["viewport"]["shading"] == other_shading
        )
        restored = act(action="shading.set", name=saved["shading"])
        checks["shading_restore"] = (
            restored.get("status") == "complete"
            and restored["data"]["after"]["viewport"]["shading"] == saved["shading"]
        )

        toggled_overlay = act(action="overlay.set", value=not saved["overlays"])
        checks["overlay_set"] = (
            toggled_overlay.get("status") == "complete"
            and toggled_overlay["data"]["after"]["viewport"]["overlays"] == (not saved["overlays"])
        )
        stale = act(
            action="shading.set",
            name=other_shading,
            expected_ui_token=initial_token,
        )
        checks["stale_refused"] = code({"structuredContent": stale}) == "STALE_OBSERVATION"
        checks["stale_did_not_apply"] = (
            envelope(call(record, "ui_context", {"window_index": window_index, "area_index": area_index}))["data"]["target"]["viewport"]["shading"]
            == saved["shading"]
        )
        act(action="overlay.set", value=saved["overlays"])

        toggled_gizmo = act(action="gizmo.set", value=not saved["gizmos"])
        checks["gizmo_set"] = (
            toggled_gizmo.get("status") == "complete"
            and toggled_gizmo["data"]["after"]["viewport"]["gizmos"] == (not saved["gizmos"])
        )
        act(action="gizmo.set", value=saved["gizmos"])

        sidebar = act(action="region.set", name="sidebar", value=not saved["sidebar"])
        checks["sidebar_toggle"] = (
            sidebar.get("status") == "complete"
            and sidebar["data"]["after"]["viewport"]["sidebar"] == (not saved["sidebar"])
        )
        act(action="region.set", name="sidebar", value=saved["sidebar"])

        if active_object and saved_mode != "OBJECT":
            mode_change = act(action="mode.set", mode="OBJECT", area_index=-1)
            checks["mode_set"] = (
                mode_change.get("status") == "complete"
                and mode_change["data"]["after"]["mode"] == "OBJECT"
            )
            mode_restore = act(action="mode.set", mode=saved_mode, area_index=-1)
            checks["mode_restore"] = (
                mode_restore.get("status") == "complete"
                and envelope(call(record, "ui_context", {"window_index": window_index, "area_index": area_index}))["data"]["target"]["mode"]
                == saved_mode
            )
        else:
            checks["mode_set"] = "skipped:no_active_edit_mode"

        workspaces = context["data"]["workspaces"]
        if len(workspaces) > 1:
            other_workspace = next(item for item in workspaces if item != saved_workspace)
            switched = act(action="workspace.set", name=other_workspace, area_index=-1)
            switched_context = envelope(call(record, "ui_context"))["data"]
            checks["workspace_set"] = (
                switched.get("status") == "partial"
                and switched["data"].get("deferred") is True
                and switched_context["windows"][window_index]["workspace"] == other_workspace
            )
            act(action="workspace.set", name=saved_workspace, area_index=-1)
            checks["workspace_restore"] = (
                envelope(call(record, "ui_context"))["data"]["windows"][window_index]["workspace"]
                == saved_workspace
            )
        else:
            checks["workspace_set"] = "skipped:single_workspace"

        observed = call(record, "ui_observe", {"capture": True, "max_width": 320})
        observed_data = envelope(observed)
        content = observed.get("content") or []
        checks["ui_observe_image"] = (
            observed_data.get("kind") == "ui_observe"
            and any(item.get("type") == "image" for item in content)
            and bool(observed_data.get("context", {}).get("ui_token"))
        )
        checks["ui_observe_size"] = observed_data.get("width", 0) <= 320
    finally:
        act(action="shading.set", name=saved["shading"])
        act(action="overlay.set", value=saved["overlays"])
        act(action="gizmo.set", value=saved["gizmos"])
        act(action="region.set", name="sidebar", value=saved["sidebar"])
        if active_object and saved_mode != "OBJECT":
            act(action="mode.set", mode=saved_mode, area_index=-1)
        final_context = envelope(call(record, "ui_context", {"window_index": window_index, "area_index": area_index}))
        final_viewport = final_context["data"]["target"].get("viewport", {})
        checks["final_restore"] = (
            all(final_viewport.get(key) == value for key, value in saved.items())
            and final_context["data"]["windows"][window_index]["workspace"] == saved_workspace
            and final_context["data"]["target"]["mode"] == saved_mode
        )

    passed = all(value for value in checks.values() if isinstance(value, bool))
    print(json.dumps({"instance": record.get("instance_id"), "checks": checks}, indent=2))
    print("UI_LIVE_OK" if passed else "UI_LIVE_FAIL: assertions")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

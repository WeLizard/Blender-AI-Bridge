# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for recent-project listing."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402
from blender_ai_bridge.tools import checkpoints, projects  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="bridge-projects-"))
    current = tmp / "CurrentProject.blend"
    other = tmp / "OtherProject.blend"
    recent = tmp / "recent-files.txt"
    previous = projects._recent_path
    checks = {}
    try:
        bpy.ops.wm.save_as_mainfile(filepath=str(current))
        other.write_bytes(b"placeholder")
        recent.write_text(f"{current}\r\n{other}\r\n{tmp / 'Missing.blend'}\r\n{current}\r\n", encoding="utf-8")
        projects._recent_path = lambda: recent

        result, listed = call("list_recent_projects", {"limit": 20})
        data = listed.get("data") or {}
        entries = data.get("projects", [])
        by_name = {item.get("name"): item for item in entries}
        checks["success"] = not result.get("isError") and listed.get("status") == "complete"
        checks["dedupe"] = data.get("total") == 3 and len(entries) == 3
        checks["current"] = (
            by_name.get("CurrentProject.blend", {}).get("is_current") is True
            and by_name.get("CurrentProject.blend", {}).get("exists") is True
            and by_name.get("CurrentProject.blend", {}).get("current_dirty") is not None
        )
        checks["other"] = by_name.get("OtherProject.blend", {}).get("exists") is True and by_name.get("OtherProject.blend", {}).get("size_bytes") == 11
        checks["missing"] = by_name.get("Missing.blend", {}).get("exists") is False and by_name.get("Missing.blend", {}).get("size_bytes") is None
        checks["files"] = data.get("recent_file") == str(recent) and data.get("current_file") == str(current)
        checks["unsaved_rule"] = bool(data.get("unsaved_state_rule"))

        limited_result, limited = call("list_recent_projects", {"limit": 1})
        limited_data = limited.get("data") or {}
        checks["limit"] = (
            not limited_result.get("isError")
            and limited_data.get("count") == 1
            and limited_data.get("truncated") is True
        )

        refused_result, refused = call("open_recent_project", {"project": other.name})
        checks["open_confirmation"] = refused_result.get("isError") is True and code(refused) == "INVALID_INPUT"
        open_result, opened = call("open_recent_project", {"project": other.name, "confirm": True})
        open_data = opened.get("data") or {}
        callback = checkpoints.PENDING.get("callback")
        checks["open_scheduled"] = (
            not open_result.get("isError")
            and opened.get("status") == "partial"
            and open_data.get("open_scheduled") is True
            and open_data.get("bridge_restart_expected") is False
            and open_data.get("scene_state_changed") is True
            and open_data.get("target") == str(other)
            and callback is not None
        )
        if callback is not None:
            try:
                bpy.app.timers.unregister(callback)
            except Exception:
                pass
        checkpoints.PENDING.clear()

        original_dirty = projects._dirty
        projects._dirty = lambda: True
        dirty_result, dirty = call("open_recent_project", {"project": other.name, "confirm": True})
        checks["open_dirty_refused"] = (
            dirty_result.get("isError") is True
            and code(dirty) == "UNSAVED_CHANGES"
            and checkpoints.PENDING == {}
        )
        projects._dirty = original_dirty

        projects._recent_path = lambda: tmp / "does-not-exist.txt"
        empty_result, empty = call("list_recent_projects", {})
        checks["no_recent_file"] = (
            not empty_result.get("isError")
            and (empty.get("data") or {}).get("count") == 0
            and (empty.get("data") or {}).get("projects") == []
        )
    finally:
        projects._recent_path = previous
        shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("PROJECTS_OK" if all(checks.values()) else "PROJECTS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

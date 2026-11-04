# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for recovery checkpoint creation and listing."""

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
from blender_ai_bridge.tools import checkpoints  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="bridge-checkpoints-"))
    previous_dir = checkpoints.CHECKPOINT_DIR
    checks = {}
    try:
        checkpoints.CHECKPOINT_DIR = tmp
        bpy.ops.mesh.primitive_cube_add(size=1.0)
        cube = bpy.context.active_object
        cube.name = "CheckpointCube"
        original_filepath = bpy.data.filepath

        first_result, first = call("create_checkpoint", {"name": "Unit Test", "note": "before risky edit"})
        first_data = first.get("data") or {}
        checkpoint = first_data.get("checkpoint") or {}
        path = Path(checkpoint.get("path", ""))
        checks["create_success"] = (
            not first_result.get("isError")
            and first.get("status") == "complete"
            and path.is_file()
            and checkpoint.get("sha256")
            and len(checkpoint.get("sha256", "")) == 64
            and checkpoint.get("object_count") == len(bpy.context.scene.objects)
            and checkpoint.get("scene") == bpy.context.scene.name
        )
        checks["open_file_unchanged"] = (
            first_data.get("current_filepath_unchanged") is True
            and bpy.data.filepath == original_filepath
        )
        checks["metadata_sidecar"] = path.with_suffix(".json").is_file()
        checks["restore_supported"] = (
            first_data.get("restore_supported") is True
            and checkpoint.get("restore_supported") is True
        )

        with bpy.data.libraries.load(str(path), link=False, relative=False) as (from_data, _to_data):
            object_names = list(from_data.objects)
        checks["checkpoint_readable"] = "CheckpointCube" in object_names

        second_result, second = call("create_checkpoint", {"name": "Unit Test"})
        second_path = Path(((second.get("data") or {}).get("checkpoint") or {}).get("path", ""))
        checks["unique_paths"] = second_path.is_file() and second_path != path

        listed_result, listed = call("list_checkpoints", {"limit": 50})
        listed_data = listed.get("data") or {}
        listed_paths = {item.get("path") for item in listed_data.get("checkpoints", [])}
        checks["list_success"] = (
            not listed_result.get("isError")
            and listed.get("status") == "complete"
            and listed_data.get("count") == 2
            and {str(path), str(second_path)}.issubset(listed_paths)
        )
        first_entry = next((item for item in listed_data.get("checkpoints", []) if item.get("path") == str(path)), {})
        checks["list_metadata"] = (
            first_entry.get("name") == "Unit Test"
            and first_entry.get("note") == "before risky edit"
            and first_entry.get("sha256") == checkpoint.get("sha256")
            and first_entry.get("restore_supported") is True
        )

        limited_result, limited = call("list_checkpoints", {"limit": 1})
        checks["list_limit"] = (
            (limited.get("data") or {}).get("count") == 1
            and (limited.get("data") or {}).get("truncated") is True
        )

        refused_result, refused = call("restore_checkpoint", {"checkpoint": path.name})
        checks["restore_confirmation"] = refused_result.get("isError") is True and refused.get("errors", [{}])[0].get("code") == "INVALID_INPUT"
        restore_result, restore = call(
            "restore_checkpoint",
            {"checkpoint": path.name, "confirm": True, "expected_sha256": checkpoint.get("sha256")},
        )
        restore_data = restore.get("data") or {}
        safety = restore_data.get("safety_checkpoint") or {}
        checks["restore_scheduled"] = (
            not restore_result.get("isError")
            and restore.get("status") == "partial"
            and restore_data.get("restore_scheduled") is True
            and restore_data.get("bridge_restart_expected") is False
            and restore_data.get("scene_state_changed") is True
            and restore_data.get("target") == str(path)
            and bool(safety.get("path"))
            and Path(safety.get("path", "")).is_file()
            and bool(checkpoints.PENDING.get("callback"))
        )
        callback = checkpoints.PENDING.get("callback")
        if callback is not None:
            try:
                bpy.app.timers.unregister(callback)
            except Exception:
                pass
        checkpoints.PENDING.clear()
        checks["restore_request_record"] = any(tmp.glob("restore-*.json"))
    finally:
        checkpoints.CHECKPOINT_DIR = previous_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("CHECKPOINTS_OK" if all(checks.values()) else "CHECKPOINTS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local scene tabs."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def error_code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    checks = {}
    original = bpy.context.scene
    original_objects = len(original.objects)

    result, listed = call("list_scenes", {})
    checks["list_success"] = not result.get("isError") and listed.get("status") == "complete"
    checks["list_has_original"] = any(item.get("name") == original.name for item in listed.get("data", {}).get("scenes", []))
    checks["list_unsaved_rule"] = bool(listed.get("data", {}).get("unsaved_state_rule"))

    created_result, created = call("create_scene", {"name": "ParityScene"})
    data = created.get("data") or {}
    created_scene = bpy.data.scenes.get("ParityScene")
    checks["create_success"] = (
        not created_result.get("isError")
        and created.get("status") == "complete"
        and data.get("created") is True
        and data.get("initialized") is True
        and data.get("scene", {}).get("name") == "ParityScene"
        and data.get("scene", {}).get("object_count") == 2
        and created_scene is not None
        and created_scene.camera is not None
        and any(obj.type == "LIGHT" for obj in created_scene.objects)
        and created_scene.render.resolution_x == bpy.context.scene.render.resolution_x
        and created_scene.unit_settings.scale_length == bpy.context.scene.unit_settings.scale_length
    )
    empty_result, empty = call("create_scene", {"name": "ParitySceneEmpty", "initialize": False})
    empty_scene = bpy.data.scenes.get("ParitySceneEmpty")
    checks["create_empty_option"] = (
        not empty_result.get("isError")
        and empty_scene is not None
        and len(empty_scene.objects) == 0
    )

    duplicate_result, duplicate = call("create_scene", {"name": "ParityScene"})
    duplicate_name = (duplicate.get("data") or {}).get("scene", {}).get("name")
    checks["duplicate_suffix"] = (
        not duplicate_result.get("isError")
        and duplicate_name == "ParityScene.001"
        and bpy.data.scenes.get(duplicate_name) is not None
    )

    listed_result, listed_again = call("list_scenes", {})
    names = {item.get("name") for item in (listed_again.get("data") or {}).get("scenes", [])}
    checks["list_created"] = names.issuperset({"ParityScene", "ParityScene.001"})

    switch_result, switched = call("switch_scene", {"name": "ParityScene"})
    checks["headless_switch_refused"] = (
        switch_result.get("isError") is True
        and error_code(switched) == "HEADLESS_SCENE_UNAVAILABLE"
        and bpy.context.scene == original
    )

    missing_result, missing = call("switch_scene", {"name": "NoSuchScene"})
    checks["unknown_scene_refused"] = (
        missing_result.get("isError") is True
        and error_code(missing) == "INVALID_INPUT"
        and bpy.context.scene == original
    )

    create_switch_result, create_switch = call("create_scene", {"name": "ParitySceneSwitch", "switch": True})
    create_switch_data = create_switch.get("data") or {}
    checks["headless_create_switch_partial"] = (
        not create_switch_result.get("isError")
        and create_switch.get("status") == "partial"
        and create_switch_data.get("switched") is False
        and bool(create_switch_data.get("warning"))
        and bpy.data.scenes.get("ParitySceneSwitch") is not None
        and bpy.context.scene == original
    )

    checks["original_untouched"] = (
        bpy.context.scene == original
        and len(original.objects) == original_objects
        and original.name in {item.name for item in bpy.data.scenes}
    )

    for name in ("ParityScene", "ParityScene.001", "ParitySceneSwitch", "ParitySceneEmpty"):
        scene = bpy.data.scenes.get(name)
        if scene is not None and scene != bpy.context.scene:
            bpy.data.scenes.remove(scene)
    checks["cleanup"] = all(
        bpy.data.scenes.get(name) is None
        for name in ("ParityScene", "ParityScene.001", "ParitySceneSwitch", "ParitySceneEmpty")
    )

    print(json.dumps({"checks": checks, "scenes": [scene.name for scene in bpy.data.scenes]}, indent=2))
    print("SCENES_OK" if all(checks.values()) else "SCENES_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

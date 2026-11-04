# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for typed animation inspection."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add()
    cube = bpy.context.object
    cube.name = "AnimCube"
    cube.location = (0, 0, 0)
    cube.keyframe_insert("location", frame=1)
    cube.location = (2, 0, 0)
    cube.keyframe_insert("location", frame=20)
    cube.rotation_euler = (0, 0, 0)
    cube.keyframe_insert("rotation_euler", frame=1)
    cube.rotation_euler = (0, 0, 1)
    cube.keyframe_insert("rotation_euler", frame=20)
    driver = cube.driver_add("scale", 0).driver
    driver.expression = "frame / 10"
    cube.shape_key_add(name="Basis")
    smile = cube.shape_key_add(name="Smile")
    for index in range(51):
        cube.shape_key_add(name=f"ARKit_{index:02d}")
    smile.value = 0.0
    smile.keyframe_insert("value", frame=1)
    smile.value = 1.0
    smile.keyframe_insert("value", frame=10)
    action = cube.animation_data.action
    nla_created = True
    try:
        track = cube.animation_data.nla_tracks.new()
        track.name = "AnimTrack"
        track.strips.new("AnimStrip", 1, action)
    except Exception:
        nla_created = False

    bpy.ops.object.armature_add()
    armature = bpy.context.object
    armature.name = "AnimRig"
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="POSE")
    bone = armature.pose.bones["Bone"]
    bone.rotation_mode = "XYZ"
    bone.rotation_euler[2] = 0.5
    bone.keyframe_insert("rotation_euler", frame=1)
    bone.rotation_euler[2] = 0.0
    bone.keyframe_insert("rotation_euler", frame=10)
    bpy.ops.object.mode_set(mode="OBJECT")

    checks = {}
    result, envelope = call("inspect_animation", {"object_id": "AnimCube", "include_fcurves": True})
    data = envelope.get("data") or {}
    actions = {entry.get("name"): entry for entry in data.get("actions") or []}
    active_name = (cube.animation_data.action.name if cube.animation_data and cube.animation_data.action else None)
    active = actions.get(active_name) or {}
    fcurves = active.get("fcurves") or []
    location_curve = next((item for item in fcurves if item.get("data_path") == "location" and item.get("array_index") == 0), {})
    checks["active"] = (
        not result.get("isError")
        and data.get("object") == "AnimCube"
        and data.get("active_action") == active_name
        and active_name is not None
    )
    checks["action_graph"] = (
        active.get("fcurve_count") == 7
        and active.get("keyframe_count") == 14
        and "location" in (active.get("data_paths") or [])
        and "rotation_euler" in (active.get("data_paths") or [])
        and 'key_blocks["Smile"].value' in (active.get("data_paths") or [])
        and active.get("frame_range") == [1.0, 20.0]
        and len(active.get("slots") or []) >= 1
        and location_curve.get("keyframe_count") == 2
        and location_curve.get("frames") == [1.0, 20.0]
        and "BEZIER" in (location_curve.get("interpolation") or [])
    )
    checks["drivers"] = (
        len(data.get("drivers") or []) == 1
        and (data.get("drivers") or [{}])[0].get("data_path") == "scale"
        and (data.get("drivers") or [{}])[0].get("expression") == "frame / 10"
        and (data.get("drivers") or [{}])[0].get("is_valid") is True
    )
    shape_keys = data.get("shape_keys") or {}
    checks["shape_keys"] = (
        shape_keys.get("has_shape_keys") is True
        and shape_keys.get("key_count") == 53
        and shape_keys.get("animated") is True
        and shape_keys.get("action") is not None
        and "Smile" in (shape_keys.get("keys") or [])
        and len(shape_keys.get("keys") or []) == 53
        and "ARKit_50" in (shape_keys.get("keys") or [])
        and shape_keys.get("truncated_keys") is False
    )
    for index in range(205):
        cube.shape_key_add(name=f"Extra_{index:03d}")
    limited_result, limited = call("inspect_animation", {"object_id": "AnimCube"})
    limited_shape_keys = (limited.get("data") or {}).get("shape_keys") or {}
    checks["shape_key_limit"] = (
        not limited_result.get("isError")
        and limited_shape_keys.get("key_count") == 258
        and len(limited_shape_keys.get("keys") or []) == 256
        and limited_shape_keys.get("truncated_keys") is True
    )
    checks["nla"] = (
        nla_created
        and len(data.get("nla_tracks") or []) == 1
        and (data.get("nla_tracks") or [{}])[0].get("name") == "AnimTrack"
        and ((data.get("nla_tracks") or [{}])[0].get("strips") or [{}])[0].get("action") == active_name
    )
    checks["frame"] = (
        data.get("frame_current") == bpy.context.scene.frame_current
        and data.get("scene_frame_range") == [bpy.context.scene.frame_start, bpy.context.scene.frame_end]
        and data.get("fps") == bpy.context.scene.render.fps
    )

    filtered_result, filtered = call("inspect_animation", {"object_id": "AnimCube", "action_name": shape_keys.get("action") or ""})
    checks["filter"] = (
        not filtered_result.get("isError")
        and [(entry.get("name")) for entry in (filtered.get("data") or {}).get("actions") or []] == [shape_keys.get("action")]
    )
    missing_action_result, missing_action = call("inspect_animation", {"object_id": "AnimCube", "action_name": "NoSuchAction"})
    checks["missing_action"] = missing_action_result.get("isError") is True and code(missing_action) == "ACTION_NOT_FOUND"
    missing_object_result, missing_object = call("inspect_animation", {"object_id": "NoSuchObject"})
    checks["missing_object"] = missing_object_result.get("isError") is True and code(missing_object) == "OBJECT_NOT_FOUND"
    bad_limit_result, bad_limit = call("inspect_animation", {"object_id": "AnimCube", "max_fcurves": 0})
    checks["bad_limit"] = bad_limit_result.get("isError") is True and code(bad_limit) == "INVALID_INPUT"

    rig_result, rig_envelope = call("inspect_animation", {"object_id": "AnimRig"})
    rig_data = rig_envelope.get("data") or {}
    rig_paths = [path for entry in rig_data.get("actions") or [] for path in entry.get("data_paths") or []]
    checks["armature"] = (
        not rig_result.get("isError")
        and any(path.startswith("pose.bones[") for path in rig_paths)
    )

    print(json.dumps({"checks": checks}, indent=2))
    print("ANIMATION_OK" if all(checks.values()) else "ANIMATION_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

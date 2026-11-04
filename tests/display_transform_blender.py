# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for resized/padded/rotated delivered observations."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from mathutils import Vector  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402
from blender_ai_bridge.tools import vision  # noqa: E402
from blender_ai_bridge.tools.contract import IMAGE_DELIVERY  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0, 0, 0))
    cube = bpy.context.active_object
    cube.name = "DisplayCube"
    bpy.ops.object.camera_add(location=(4.0, -4.0, 2.5))
    camera = bpy.context.active_object
    camera.name = "DisplayCam"
    direction = Vector((0, 0, 0)) - camera.location
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = camera
    bpy.ops.object.light_add(type="SUN", location=(2, -2, 4))
    light = bpy.context.active_object
    light.name = "DisplayLight"

    checks = {}
    caps_result, caps = call("get_capabilities", {"session_id": "displaytest"})
    checks["session"] = not caps_result.get("isError")
    observe_result, observed = call(
        "observe_scene",
        {
            "session_id": "displaytest",
            "view": {"kind": "scene_camera", "camera_id": "DisplayCam", "resolution": {"width": 256, "height": 192}},
            "channels": ["rgb"],
            "consistency": "live_revision_guarded",
            "allow_partial": True,
            "delivery": IMAGE_DELIVERY,
        },
    )
    observed_data = observed.get("data") or {}
    observation_id = observed_data.get("observation_id")
    checks["observe"] = not observe_result.get("isError") and bool(observation_id)
    coords = world_to_camera_view(bpy.context.scene, camera, Vector((0.0, 0.0, 0.0)))
    source_x = int(coords.x * 256)
    source_y = int((1.0 - coords.y) * 192)
    source_result, source = call(
        "pick_surface",
        {
            "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
            "image_artifact_id": f"artifact-{observation_id}-source",
            "pixel": {"x": source_x, "y": source_y, "coordinate_space": "source_pixels"},
            "layer_policy": "first_visible",
            "include_uv_overlap_impact": False,
        },
    )
    source_hit = (source or {}).get("data", {}).get("hit") or {}
    checks["source_pick"] = not source_result.get("isError") and source_hit.get("object") == "DisplayCube"

    transform_result, transformed = call(
        "transform_observation",
        {
            "observation_id": observation_id,
            "width": 128,
            "padding": 8,
            "rotation": 90,
            "interpolation": "nearest",
        },
    )
    transform_data = transformed.get("data") or {}
    transformed_id = transform_data.get("observation_id")
    matrix = transform_data.get("source_to_delivered") or []
    checks["transform"] = (
        not transform_result.get("isError")
        and bool(transformed_id)
        and transform_data.get("width") == 112
        and transform_data.get("height") == 144
        and transform_data.get("rotation") == 90
        and transform_data.get("padding") == 8
        and transform_data.get("source_size") == {"width": 256, "height": 192}
    )
    record = vision._load(transformed_id) if transformed_id else {}
    checks["image_written"] = Path(record.get("image_path", "")).is_file()
    if matrix:
        display_x = matrix[0][0] * source_x + matrix[0][1] * source_y + matrix[0][2]
        display_y = matrix[1][0] * source_x + matrix[1][1] * source_y + matrix[1][2]
    else:
        display_x = display_y = -1
    display_result, display = call(
        "pick_surface",
        {
            "observation": {"observation_id": transformed_id, "access_mode": "live_if_unchanged"},
            "image_artifact_id": f"artifact-{transformed_id}-delivered",
            "pixel": {"x": display_x, "y": display_y, "coordinate_space": "display_pixels"},
            "pixel_transform_id": f"transform-{transformed_id}",
            "layer_policy": "first_visible",
            "include_uv_overlap_impact": False,
        },
    )
    display_data = display.get("data") or {}
    display_hit = display_data.get("hit") or {}
    checks["display_pick"] = (
        not display_result.get("isError")
        and display_hit.get("object") == "DisplayCube"
        and abs(display_data.get("source_pixel", [999, 999])[0] - source_x) < 1e-4
        and abs(display_data.get("source_pixel", [999, 999])[1] - source_y) < 1e-4
    )
    wrong_result, wrong = call(
        "pick_surface",
        {
            "observation": {"observation_id": transformed_id, "access_mode": "live_if_unchanged"},
            "image_artifact_id": f"artifact-{transformed_id}-delivered",
            "pixel": {"x": display_x, "y": display_y, "coordinate_space": "display_pixels"},
            "pixel_transform_id": "transform-wrong",
            "layer_policy": "first_visible",
            "include_uv_overlap_impact": False,
        },
    )
    checks["wrong_transform"] = wrong_result.get("isError") is True and code(wrong) == "INVALID_INPUT"
    bad_rotation_result, bad_rotation = call(
        "transform_observation", {"observation_id": observation_id, "rotation": 45}
    )
    checks["bad_rotation"] = bad_rotation_result.get("isError") is True and code(bad_rotation) == "INVALID_INPUT"

    print(json.dumps({"checks": checks, "source_pixel": [source_x, source_y], "display_pixel": [display_x, display_y], "transform": transform_data}, indent=2))
    print("DISPLAY_TRANSFORM_OK" if all(checks.values()) else "DISPLAY_TRANSFORM_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

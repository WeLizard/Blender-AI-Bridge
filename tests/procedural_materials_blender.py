# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local procedural material presets."""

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
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
    cube = bpy.context.active_object
    cube.name = "ProceduralCube"
    bpy.ops.object.select_all(action="DESELECT")
    cube.select_set(True)
    bpy.context.view_layer.objects.active = cube
    original_filepath = bpy.data.filepath
    checks = {}
    expected_texture = {
        "noise": "TEX_NOISE",
        "wood": "TEX_WAVE",
        "marble": "TEX_WAVE",
        "checker": "TEX_CHECKER",
        "gradient": "TEX_GRADIENT",
        "brick": "TEX_BRICK",
    }
    for slot_index, preset in enumerate(expected_texture):
        result, envelope = call(
            "create_procedural_material",
            {
                "preset": preset,
                "object_id": "ProceduralCube",
                "material_name": f"Proc_{preset}",
                "color_a": [0.2, 0.1, 0.05, 1.0],
                "color_b": [0.8, 0.7, 0.5, 1.0],
                "scale": 6.0,
                "detail": 3.0,
                "roughness": 0.42,
                "metallic": 0.15,
            },
        )
        data = envelope.get("data") or {}
        material = bpy.data.materials.get(data.get("material") or "")
        nodes = list(material.node_tree.nodes) if material else []
        principled = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
        checks[f"{preset}_success"] = (
            not result.get("isError")
            and envelope.get("status") == "complete"
            and data.get("preset") == preset
            and data.get("object") == "ProceduralCube"
            and data.get("slot_index") == slot_index
            and data.get("base_color_linked") is True
            and data.get("ai_generated") is False
            and any(node.type == expected_texture[preset] for node in nodes)
            and any(node.type == "VALTORGB" for node in nodes) is (preset not in {"checker", "brick"})
            and principled is not None
            and abs(principled.inputs["Roughness"].default_value - 0.42) < 1e-6
            and abs(principled.inputs["Metallic"].default_value - 0.15) < 1e-6
            and cube.material_slots[slot_index].material is material
        )

    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5, location=(2, 0, 0))
    second = bpy.context.active_object
    second.name = "ProceduralSphere"
    checks["material_only"] = False
    result, envelope = call(
        "create_procedural_material",
        {"preset": "gradient", "material_name": "Proc_Unassigned", "color_a": [0, 0, 0, 1], "color_b": [1, 1, 1, 1]},
    )
    data = envelope.get("data") or {}
    checks["material_only"] = (
        not result.get("isError")
        and data.get("object") is None
        and data.get("slot_index") is None
        and bpy.data.materials.get("Proc_Unassigned") is not None
    )

    append_result, append = call(
        "create_procedural_material",
        {"preset": "noise", "object_id": "ProceduralSphere", "material_name": "Proc_Sphere"},
    )
    checks["sphere_append"] = (
        not append_result.get("isError")
        and (append.get("data") or {}).get("slot_index") == 0
        and len(second.material_slots) == 1
    )
    result, envelope = call(
        "create_procedural_material",
        {"preset": "checker", "object_id": "ProceduralSphere", "material_name": "Proc_Replace", "replace_slot": 0},
    )
    checks["replace_slot"] = (
        not result.get("isError")
        and (envelope.get("data") or {}).get("slot_index") == 0
        and second.material_slots[0].material.name == "Proc_Replace"
    )

    missing_result, missing = call(
        "create_procedural_material", {"preset": "noise", "object_id": "NoSuchObject"}
    )
    checks["missing_object"] = missing_result.get("isError") is True and code(missing) == "OBJECT_NOT_FOUND"

    bad_preset_result, bad_preset = call("create_procedural_material", {"preset": "plasma"})
    checks["bad_preset"] = bad_preset_result.get("isError") is True and code(bad_preset) == "INVALID_INPUT"

    bad_slot_result, bad_slot = call(
        "create_procedural_material",
        {"preset": "noise", "object_id": "ProceduralSphere", "replace_slot": 99},
    )
    checks["bad_slot"] = bad_slot_result.get("isError") is True and code(bad_slot) == "INVALID_INPUT"

    checks["scene_unchanged"] = (
        len(bpy.context.scene.objects) == 2
        and bpy.data.filepath == original_filepath
        and cube.name in bpy.data.objects
        and second.name in bpy.data.objects
    )

    print(json.dumps({"checks": checks}, indent=2))
    print("PROCEDURAL_MATERIALS_OK" if all(checks.values()) else "PROCEDURAL_MATERIALS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

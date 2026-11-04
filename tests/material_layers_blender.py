# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local node-layer materials."""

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


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def principled(material):
    return next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    obj = bpy.context.active_object
    obj.name = "LayerCube"

    checks = {}
    result, created = call(
        "create_layered_material",
        {
            "object_id": "LayerCube",
            "material_name": "LayerMat",
            "base_color": [0.2, 0.3, 0.4, 1.0],
            "layers": [
                {"name": "Dirt", "color": [0.1, 0.05, 0.01, 1.0], "factor": 0.6, "blend_type": "MULTIPLY"},
                {"name": "Tint", "color": [1.0, 0.0, 0.0, 1.0], "factor": 0.25, "enabled": False},
            ],
        },
    )
    data = created.get("data") or {}
    material = bpy.data.materials.get("LayerMat")
    check_principled = principled(material) if material else None
    base_linked = check_principled is not None and check_principled.inputs["Base Color"].is_linked
    layer_nodes = [
        node for node in material.node_tree.nodes
        if node.get("bridge_layer_name") == "Tint" and node.get("bridge_layer_role") == "mix"
    ] if material else []
    checks["create_success"] = (
        not result.get("isError")
        and created.get("status") == "complete"
        and material is not None
        and data.get("layer_count") == 2
        and data.get("implementation") == "blender_node_layers"
        and material in [slot.material for slot in obj.material_slots]
        and base_linked
    )
    checks["disabled_layer"] = bool(layer_nodes) and layer_nodes[0].mute is True

    set_result, set_data = call(
        "set_paint_layer",
        {
            "material_id": "LayerMat",
            "layer_name": "Tint",
            "color": [0.0, 1.0, 0.0, 1.0],
            "factor": 0.5,
            "enabled": True,
            "blend_type": "SCREEN",
        },
    )
    set_entry = set_data.get("data") or {}
    checks["set_success"] = (
        not set_result.get("isError")
        and set_entry.get("after", {}).get("factor") == 0.5
        and set_entry.get("after", {}).get("enabled") is True
        and set_entry.get("after", {}).get("blend_type") == "SCREEN"
        and set_entry.get("after", {}).get("color", [None])[1] == 1.0
    )

    remove_result, removed = call("remove_paint_layer", {"material_id": "LayerMat", "layer_name": "Dirt"})
    removed_data = removed.get("data") or {}
    check_principled = principled(material)
    checks["remove_success"] = (
        not remove_result.get("isError")
        and removed_data.get("remaining_layers") == ["Tint"]
        and check_principled.inputs["Base Color"].is_linked
        and not any(node.get("bridge_layer_name") == "Dirt" for node in material.node_tree.nodes)
    )

    missing_layer_result, missing_layer = call(
        "set_paint_layer", {"material_id": "LayerMat", "layer_name": "Missing", "factor": 0.5}
    )
    checks["missing_layer"] = missing_layer_result.get("isError") is True and code(missing_layer) == "LAYER_NOT_FOUND"
    missing_material_result, missing_material = call(
        "remove_paint_layer", {"material_id": "NoMaterial", "layer_name": "Tint"}
    )
    checks["missing_material"] = missing_material_result.get("isError") is True and code(missing_material) == "MATERIAL_NOT_FOUND"

    checks["no_save"] = created.get("data", {}).get("saved") is False and set_entry.get("saved") is False
    checks["no_mutation_objects"] = len(bpy.context.scene.objects) == 1 and obj.name in bpy.context.scene.objects

    print(json.dumps({"checks": checks, "layers": removed_data.get("remaining_layers"), "data": {k: data.get(k) for k in ("material", "slot_index", "layer_count", "implementation")}}, indent=2))
    print("MATERIAL_LAYERS_OK" if all(checks.values()) else "MATERIAL_LAYERS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

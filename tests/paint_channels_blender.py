# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for arbitrary float Principled channels in node layers."""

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
    cube.name = "ChannelCube"
    object_count = len(bpy.context.scene.objects)
    checks = {}

    result, envelope = call(
        "create_layered_material",
        {
            "object_id": "ChannelCube",
            "material_name": "ChannelMaterial",
            "layers": [
                {
                    "name": "Coat",
                    "color": [0.2, 0.4, 0.8, 1],
                    "factor": 0.6,
                    "channels": {
                        "coat_weight": 0.3,
                        "sheen_weight": 0.4,
                        "transmission_weight": 0.2,
                        "ior": 1.7,
                        "emission_strength": 1.5,
                        "Coat Roughness": 0.6,
                        "emission_color": [1.0, 0.2, 0.1, 1.0],
                        "coat_tint": [0.1, 0.2, 0.3],
                        "subsurface_radius": [0.1, 0.2, 0.3],
                        "tangent": [0.5, 0.0, 0.0],
                    },
                },
                {
                    "name": "Sheen",
                    "color": [0.8, 0.4, 0.2, 1],
                    "factor": 0.4,
                    "channels": {"coat_weight": 0.5},
                },
            ],
        },
    )
    data = envelope.get("data") or {}
    material = bpy.data.materials.get("ChannelMaterial")
    nodes = list(material.node_tree.nodes) if material else []
    principled = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    layers = {entry.get("name"): entry for entry in data.get("layers") or []}
    coat_channels = layers.get("Coat", {}).get("channels") or {}
    base_channels = data.get("base_channels") or {}
    checks["create"] = (
        not result.get("isError")
        and material is not None
        and principled is not None
        and base_channels.get("coat_weight") == 0.0
        and base_channels.get("sheen_weight") == 0.0
        and base_channels.get("transmission_weight") == 0.0
        and base_channels.get("ior") == 1.5
        and base_channels.get("emission_strength") == 0.0
        and isinstance(base_channels.get("emission_color"), list)
        and len(base_channels.get("emission_color") or []) == 4
        and isinstance(base_channels.get("coat_tint"), list)
        and isinstance(base_channels.get("subsurface_radius"), list)
        and len(base_channels.get("subsurface_radius") or []) == 3
        and isinstance(base_channels.get("tangent"), list)
        and len(base_channels.get("tangent") or []) == 3
    )
    checks["values"] = (
        coat_channels.get("coat_weight", {}).get("value") == 0.3
        and coat_channels.get("coat_weight", {}).get("socket") == "Coat Weight"
        and coat_channels.get("sheen_weight", {}).get("value") == 0.4
        and coat_channels.get("transmission_weight", {}).get("value") == 0.2
        and coat_channels.get("ior", {}).get("value") == 1.7
        and coat_channels.get("emission_strength", {}).get("value") == 1.5
        and coat_channels.get("coat_roughness", {}).get("value") == 0.6
        and coat_channels.get("coat_roughness", {}).get("socket") == "Coat Roughness"
        and coat_channels.get("emission_color", {}).get("value") == [1.0, 0.2, 0.1, 1.0]
        and coat_channels.get("emission_color", {}).get("kind") == "color"
        and coat_channels.get("coat_tint", {}).get("value") == [0.1, 0.2, 0.3, 1.0]
        and coat_channels.get("subsurface_radius", {}).get("value") == [0.1, 0.2, 0.3]
        and coat_channels.get("subsurface_radius", {}).get("kind") == "vector"
        and coat_channels.get("tangent", {}).get("value") == [0.5, 0.0, 0.0]
    )
    checks["links"] = (
        principled is not None
        and principled.inputs["Coat Weight"].is_linked
        and principled.inputs["Sheen Weight"].is_linked
        and principled.inputs["Transmission Weight"].is_linked
        and principled.inputs["IOR"].is_linked
        and principled.inputs["Emission Strength"].is_linked
        and principled.inputs["Coat Roughness"].is_linked
        and principled.inputs["Emission Color"].is_linked
        and principled.inputs["Coat Tint"].is_linked
        and principled.inputs["Subsurface Radius"].is_linked
        and principled.inputs["Tangent"].is_linked
        and sum(1 for node in nodes if node.get("bridge_layer_role") == "channel") == 11
    )

    set_result, set_envelope = call(
        "set_paint_layer",
        {
            "material_id": "ChannelMaterial",
            "layer_name": "Coat",
            "channels": {"coat_weight": 0.9, "ior": 5.0, "Coat Roughness": 0.1, "emission_color": [0.1, 0.2, 0.3, 0.5], "subsurface_radius": [0.2, 0.3, 0.4]},
        },
    )
    after = (set_envelope.get("data") or {}).get("after") or {}
    checks["set"] = (
        not set_result.get("isError")
        and (after.get("channels") or {}).get("coat_weight") == 0.9
        and (after.get("channels") or {}).get("ior") == 3.0
        and (after.get("channels") or {}).get("coat_roughness") == 0.1
        and (after.get("channels") or {}).get("emission_color") == [0.1, 0.2, 0.3, 0.5]
        and (after.get("channels") or {}).get("subsurface_radius") == [0.2, 0.3, 0.4]
    )

    bad_color_result, bad_color = call(
        "set_paint_layer",
        {"material_id": "ChannelMaterial", "layer_name": "Coat", "channels": {"emission_color": [1.0, 2.0]}},
    )
    checks["bad_color"] = bad_color_result.get("isError") is True and code(bad_color) == "INVALID_INPUT"
    bad_vector_result, bad_vector = call(
        "set_paint_layer",
        {"material_id": "ChannelMaterial", "layer_name": "Coat", "channels": {"subsurface_radius": [1.0, 2.0]}},
    )
    checks["bad_vector"] = bad_vector_result.get("isError") is True and code(bad_vector) == "INVALID_INPUT"

    unknown_result, unknown = call(
        "create_layered_material",
        {"object_id": "ChannelCube", "layers": [{"name": "Bad", "channels": {"Base Color": 0.5}}]},
    )
    checks["color_rejected"] = (
        unknown_result.get("isError") is True
        and code(unknown) == "INVALID_INPUT"
        and "Base Color" in (unknown.get("errors") or [{}])[0].get("reason", "")
    )
    vector_result, vector = call(
        "create_layered_material",
        {"object_id": "ChannelCube", "layers": [{"name": "Bad", "channels": {"Normal": [0.0, 0.0, 1.0]}}]},
    )
    checks["vector_rejected"] = vector_result.get("isError") is True and code(vector) == "INVALID_INPUT"
    missing_result, missing = call(
        "set_paint_layer",
        {"material_id": "ChannelMaterial", "layer_name": "Sheen", "channels": {"metallic": 0.5}},
    )
    checks["missing_override"] = missing_result.get("isError") is True and code(missing) == "INVALID_INPUT"

    base_result, base_envelope = call(
        "create_layered_material",
        {
            "object_id": "ChannelCube",
            "material_name": "BaseChannelMaterial",
            "base_channels": {"ior": 1.9, "coat_tint": [0.2, 0.3, 0.4], "subsurface_radius": [0.01, 0.02, 0.03]},
        },
    )
    base_data = base_envelope.get("data") or {}
    checks["base_channels"] = (
        not base_result.get("isError")
        and (base_data.get("base_channels") or {}).get("ior") == 1.9
        and (base_data.get("base_channels") or {}).get("coat_tint") == [0.2, 0.3, 0.4, 1.0]
        and (base_data.get("base_channels") or {}).get("subsurface_radius") == [0.01, 0.02, 0.03]
    )
    bad_base_result, bad_base = call(
        "create_layered_material",
        {"object_id": "ChannelCube", "base_channels": {"Normal": [0.0, 0.0, 1.0]}},
    )
    checks["bad_base_channel"] = bad_base_result.get("isError") is True and code(bad_base) == "INVALID_INPUT"

    remove_result, remove_envelope = call(
        "remove_paint_layer", {"material_id": "ChannelMaterial", "layer_name": "Coat"}
    )
    remaining = list(material.node_tree.nodes) if material else []
    remaining_principled = next((node for node in remaining if node.type == "BSDF_PRINCIPLED"), None)
    remaining_coat = [
        node for node in remaining if node.get("bridge_layer_role") == "channel" and node.get("bridge_channel") == "coat_weight"
    ]
    checks["remove_reconnects"] = (
        not remove_result.get("isError")
        and (remove_envelope.get("data") or {}).get("remaining_layers") == ["Sheen"]
        and remaining_principled is not None
        and remaining_principled.inputs["Coat Weight"].is_linked
        and not remaining_principled.inputs["Emission Color"].is_linked
        and not remaining_principled.inputs["Coat Tint"].is_linked
        and not remaining_principled.inputs["Subsurface Radius"].is_linked
        and not remaining_principled.inputs["Tangent"].is_linked
        and len(remaining_coat) == 1
        and float(remaining_coat[0].inputs["B"].default_value) == 0.5
    )
    checks["scene_unchanged"] = len(bpy.context.scene.objects) == object_count

    print(json.dumps({"checks": checks}, indent=2))
    print("PAINT_CHANNELS_OK" if all(checks.values()) else "PAINT_CHANNELS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

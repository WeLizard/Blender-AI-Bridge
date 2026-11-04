# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for material graph and paint channel inspection."""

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


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    obj = bpy.context.active_object
    obj.name = "MaterialCube"
    if not obj.data.uv_layers:
        obj.data.uv_layers.new(name="UVMap")

    material = bpy.data.materials.new("ParityPaint")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    principled = nodes.get("Principled BSDF")
    texture_a = nodes.new("ShaderNodeTexImage")
    texture_a.name = "PaintLayerA"
    texture_a.image = bpy.data.images.new("PaintImageA", width=4, height=4)
    texture_b = nodes.new("ShaderNodeTexImage")
    texture_b.name = "PaintLayerB"
    texture_b.image = bpy.data.images.new("PaintImageB", width=4, height=4)
    uv_node = nodes.new("ShaderNodeUVMap")
    uv_node.name = "PaintUV"
    uv_node.uv_map = "UVMap"
    for texture in (texture_a, texture_b):
        links.new(uv_node.outputs["UV"], texture.inputs["Vector"])
    try:
        mix = nodes.new("ShaderNodeMixRGB")
        mix.name = "PaintMix"
        mix.blend_type = "MIX"
        mix.inputs[0].default_value = 0.35
        color_a, color_b, color_out = mix.inputs[1], mix.inputs[2], mix.outputs[0]
    except RuntimeError:
        mix = nodes.new("ShaderNodeMix")
        mix.name = "PaintMix"
        mix.data_type = "RGBA"
        mix.blend_type = "MIX"
        factor = next(socket for socket in mix.inputs if socket.name == "Factor")
        factor.default_value = 0.35
        color_a = next(socket for socket in mix.inputs if socket.name == "A")
        color_b = next(socket for socket in mix.inputs if socket.name == "B")
        color_out = next(socket for socket in mix.outputs if socket.name == "Result")
    links.new(texture_a.outputs["Color"], color_a)
    links.new(texture_b.outputs["Color"], color_b)
    links.new(color_out, principled.inputs["Base Color"])
    obj.data.materials.append(material)
    color_attribute = None
    try:
        color_attribute = obj.data.color_attributes.new(name="PaintMask", type="BYTE_COLOR", domain="CORNER")
    except Exception:
        pass

    checks = {}
    material_result, material_data = call("inspect_material", {"material_id": "ParityPaint"})
    entry = (material_data.get("data") or {}).get("materials", [{}])[0]
    checks["material_success"] = not material_result.get("isError") and material_data.get("status") == "complete"
    checks["material_nodes"] = (
        entry.get("node_count") == len(nodes)
        and entry.get("link_count") == 6
        and entry.get("principled") == principled.name
    )
    checks["material_textures"] = {item.get("node") for item in entry.get("textures", [])} == {"PaintLayerA", "PaintLayerB"}
    checks["material_images"] = {item.get("name") for item in entry.get("images", [])} == {"PaintImageA", "PaintImageB"}
    base = next((socket for socket in entry.get("inputs", []) if socket.get("name") == "Base Color"), {})
    checks["material_links"] = base.get("linked") is True and base.get("from", {}).get("node") == "PaintMix"

    object_result, object_data = call("inspect_material", {"object_id": "MaterialCube"})
    checks["object_material"] = (
        not object_result.get("isError")
        and (object_data.get("data") or {}).get("count") == 1
        and (object_data.get("data") or {}).get("materials", [{}])[0].get("name") == "ParityPaint"
    )

    channels_result, channels = call("inspect_paint_channels", {"object_id": "MaterialCube"})
    channel_data = channels.get("data") or {}
    channel_material = (channel_data.get("materials") or [{}])[0]
    checks["channels_success"] = not channels_result.get("isError") and channels.get("status") == "complete"
    checks["channels_textures"] = (
        channel_data.get("texture_count") == 2
        and {item.get("node") for item in channel_material.get("textures", [])} == {"PaintLayerA", "PaintLayerB"}
    )
    checks["channels_base"] = all("Base Color" in item.get("feeds", []) for item in channel_material.get("textures", []))
    checks["color_attributes"] = any(item.get("name") == "PaintMask" for item in channel_data.get("color_attributes", []))

    stack_result, stack = call("inspect_paint_layer_stack", {"object_id": "MaterialCube"})
    stack_data = stack.get("data") or {}
    checks["stack_success"] = not stack_result.get("isError") and stack.get("status") == "complete"
    checks["stack_layers"] = (
        stack_data.get("count") == 2
        and stack_data.get("exact") is False
        and stack_data.get("method") == "node_graph_heuristic"
        and all(layer.get("blend_type") == "MIX" for layer in stack_data.get("layers", []))
        and all(layer.get("uv_map") == "UVMap" for layer in stack_data.get("layers", []))
    )
    factor = (stack_data.get("layers") or [{}])[0].get("factor") or {}
    checks["stack_factor"] = abs(float(factor.get("default", 0.0)) - 0.35) < 1e-6

    missing_result, missing = call("inspect_material", {"material_id": "NoSuchMaterial"})
    checks["missing_material"] = missing_result.get("isError") is True and code(missing) == "MATERIAL_NOT_FOUND"
    missing_obj_result, missing_obj = call("inspect_paint_channels", {"object_id": "NoSuchObject"})
    checks["missing_object"] = missing_obj_result.get("isError") is True and code(missing_obj) == "OBJECT_NOT_FOUND"

    checks["no_mutation"] = (
        len(nodes) == 6
        and len(links) == 6
        and obj.data.materials.get("ParityPaint") is material
        and (color_attribute is None or obj.data.color_attributes.get("PaintMask") is not None)
    )

    print(json.dumps({"checks": checks, "material": entry, "channels": channel_data, "stack": stack_data}, indent=2))
    print("MATERIALS_OK" if all(checks.values()) else "MATERIALS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

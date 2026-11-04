# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local paint-layer masks."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402
from blender_ai_bridge.tools import vision  # noqa: E402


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
    cube.name = "MaskCube"
    checks = {}

    result, envelope = call(
        "create_layered_material",
        {
            "object_id": "MaskCube",
            "material_name": "MaskedMaterial",
            "roughness": 0.55,
            "metallic": 0.05,
            "layers": [
                {"name": "NoiseMask", "color": [0.2, 0.4, 0.8, 1], "factor": 0.6, "mask": {"type": "noise", "scale": 8, "contrast": 0.8}, "channels": {"roughness": 0.2, "metallic": 0.8, "emission_strength": 0.3, "alpha": 0.9}, "normal": {"strength": 0.3, "distance": 0.1}},
                {"name": "CheckerMask", "color": [0.8, 0.2, 0.1, 1], "factor": 0.4, "mask": {"type": "checker", "scale": 12, "contrast": 0.5}, "channels": {"roughness": 0.9}, "normal": {"strength": 0.8, "distance": 0.2}},
                {"name": "Plain", "color": [0.1, 0.1, 0.1, 1], "factor": 0.5},
            ],
        },
    )
    data = envelope.get("data") or {}
    material = bpy.data.materials.get("MaskedMaterial")
    nodes = list(material.node_tree.nodes) if material else []
    layers = {entry.get("name"): entry for entry in data.get("layers") or []}
    noise_mask = layers.get("NoiseMask", {}).get("mask") or {}
    checker_mask = layers.get("CheckerMask", {}).get("mask") or {}
    noise_factor = next((node for node in nodes if node.name == noise_mask.get("factor_node")), None)
    checker_factor = next((node for node in nodes if node.name == checker_mask.get("factor_node")), None)
    principled = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    base_channels = data.get("base_channels") or {}
    checks["channels"] = (
        base_channels.get("roughness") == 0.55
        and base_channels.get("metallic") == 0.05
        and base_channels.get("emission_strength") == 0.0
        and base_channels.get("alpha") == 1.0
        and (layers.get("NoiseMask", {}).get("channels") or {}).get("roughness", {}).get("value") == 0.2
        and (layers.get("NoiseMask", {}).get("channels") or {}).get("metallic", {}).get("value") == 0.8
        and (layers.get("NoiseMask", {}).get("channels") or {}).get("emission_strength", {}).get("value") == 0.3
        and (layers.get("NoiseMask", {}).get("channels") or {}).get("alpha", {}).get("value") == 0.9
        and (layers.get("CheckerMask", {}).get("channels") or {}).get("roughness", {}).get("value") == 0.9
        and principled is not None
        and principled.inputs["Roughness"].is_linked
        and principled.inputs["Metallic"].is_linked
        and principled.inputs["Emission Strength"].is_linked
        and principled.inputs["Alpha"].is_linked
        and sum(1 for node in nodes if node.get("bridge_layer_role") == "channel") == 5
        and sum(1 for node in nodes if node.get("bridge_layer_role") == "normal") == 2
        and (layers.get("NoiseMask", {}).get("normal") or {}).get("strength") == 0.3
        and (layers.get("CheckerMask", {}).get("normal") or {}).get("strength") == 0.8
        and principled.inputs["Normal"].is_linked
    )
    checks["create"] = (
        not result.get("isError")
        and envelope.get("status") == "complete"
        and data.get("layer_count") == 3
        and noise_mask.get("type") == "noise"
        and checker_mask.get("type") == "checker"
        and layers.get("Plain", {}).get("mask") is None
        and any(node.type == "TEX_NOISE" for node in nodes)
        and any(node.type == "TEX_CHECKER" for node in nodes)
        and noise_factor is not None
        and checker_factor is not None
        and noise_factor.type == "MATH"
        and abs(noise_factor.inputs[1].default_value - 0.6) < 1e-6
        and abs(checker_factor.inputs[1].default_value - 0.4) < 1e-6
    )
    noise_mix = next((node for node in nodes if node.name == layers.get("NoiseMask", {}).get("mix_node")), None)
    checks["factor_links"] = (
        noise_mix is not None
        and noise_mix.inputs[0].is_linked
        and noise_mix.inputs[0].links[0].from_node == noise_factor
        and noise_factor.inputs[0].is_linked
    )

    set_result, set_envelope = call(
        "set_paint_layer", {"material_id": "MaskedMaterial", "layer_name": "NoiseMask", "factor": 0.25, "roughness": 0.1, "emission_strength": 0.4, "normal_strength": 0.5}
    )
    set_data = set_envelope.get("data") or {}
    noise_factor = next((node for node in nodes if node.name == noise_mask.get("factor_node")), None)
    noise_channel = next(
        (
            node
            for node in nodes
            if node.get("bridge_layer_name") == "NoiseMask" and node.get("bridge_channel") == "roughness"
        ),
        None,
    )
    checks["set_factor"] = (
        not set_result.get("isError")
        and (set_data.get("before") or {}).get("masked") is True
        and abs(noise_factor.inputs[1].default_value - 0.25) < 1e-6
        and (set_data.get("after") or {}).get("factor") == 0.25
        and (set_data.get("after") or {}).get("channels", {}).get("roughness") == 0.1
        and (set_data.get("after") or {}).get("channels", {}).get("emission_strength") == 0.4
        and noise_channel is not None
        and abs(noise_channel.inputs["B"].default_value - 0.1) < 1e-6
        and principled.inputs["Emission Strength"].is_linked
        and principled.inputs["Alpha"].is_linked
        and (set_data.get("after") or {}).get("normal", {}).get("strength") == 0.5
        and principled.inputs["Normal"].is_linked
    )

    remove_result, remove = call(
        "remove_paint_layer", {"material_id": "MaskedMaterial", "layer_name": "CheckerMask"}
    )
    remaining_nodes = [node.name for node in material.node_tree.nodes]
    checks["remove_mask"] = (
        not remove_result.get("isError")
        and (remove.get("data") or {}).get("layer_count") == 2
        and checker_mask.get("factor_node") not in remaining_nodes
        and checker_mask.get("texture_node") not in remaining_nodes
        and not any(
            node.get("bridge_layer_name") == "CheckerMask" and node.get("bridge_layer_role") == "channel"
            for node in material.node_tree.nodes
        )
        and not any(
            node.get("bridge_layer_name") == "CheckerMask" and node.get("bridge_layer_role") == "normal"
            for node in material.node_tree.nodes
        )
        and any(node.type == "TEX_NOISE" for node in material.node_tree.nodes)
        and principled.inputs["Roughness"].is_linked
        and principled.inputs["Metallic"].is_linked
        and principled.inputs["Normal"].is_linked
    )

    bad_result, bad = call(
        "create_layered_material",
        {
            "object_id": "MaskCube",
            "material_name": "ShouldNotExist",
            "layers": [{"name": "Bad", "mask": {"type": "plasma"}}],
        },
    )
    checks["bad_mask_type"] = (
        bad_result.get("isError") is True
        and code(bad) == "INVALID_INPUT"
        and bpy.data.materials.get("ShouldNotExist") is None
    )
    image_result, image = call(
        "create_layered_material",
        {
            "object_id": "MaskCube",
            "material_name": "ImageMaskMissing",
            "layers": [{"name": "Image", "mask": {"type": "image", "image_path": "Z:/missing-mask.png"}}],
        },
    )
    checks["missing_mask_image"] = (
        image_result.get("isError") is True
        and code(image) == "INVALID_INPUT"
        and bpy.data.materials.get("ImageMaskMissing") is None
    )
    mask_dir = Path(tempfile.mkdtemp(prefix="bridge-mask-image-"))
    try:
        mask_path = mask_dir / "mask.png"
        vision._save_array_png(np.ones((8, 8, 4), dtype=np.float32), mask_path)
        image_ok_result, image_ok = call(
            "create_layered_material",
            {
                "object_id": "MaskCube",
                "material_name": "ImageMaskMaterial",
                "layers": [{"name": "Image", "factor": 0.5, "mask": {"type": "image", "image_path": str(mask_path), "uv_map": "UVMap"}}],
            },
        )
        image_material = bpy.data.materials.get("ImageMaskMaterial")
        checks["image_mask"] = (
            not image_ok_result.get("isError")
            and image_ok.get("data", {}).get("layers", [{}])[0].get("mask", {}).get("type") == "image"
            and image_material is not None
            and any(node.type == "TEX_IMAGE" for node in image_material.node_tree.nodes)
            and any(node.type == "UVMAP" for node in image_material.node_tree.nodes)
        )
    finally:
        shutil.rmtree(mask_dir, ignore_errors=True)
    checks["scene_unchanged"] = len(bpy.context.scene.objects) == 1 and cube.name in bpy.data.objects

    print(json.dumps({"checks": checks}, indent=2))
    print("PAINT_MASKS_OK" if all(checks.values()) else "PAINT_MASKS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

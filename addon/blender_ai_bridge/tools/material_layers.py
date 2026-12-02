# SPDX-License-Identifier: GPL-3.0-or-later
"""Local node-graph layered materials.

These are Blender RGB/Mix node layers, not Mixar Paint layer objects. The tool
names mirror the agent workflow but the receipt labels the implementation.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

import bpy

from .color_management import set_image_colorspace
from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

BLEND_TYPES = (
    "MIX", "ADD", "SUBTRACT", "MULTIPLY", "SCREEN", "OVERLAY", "DIFFERENCE",
    "DARKEN", "LIGHTEN", "DIVIDE", "BURN", "DODGE", "SOFT_LIGHT", "LINEAR_LIGHT",
    "HUE", "SATURATION", "VALUE", "COLOR",
)
MAX_LAYERS = 32


def _find_object(identifier):
    scene = bpy.context.scene
    obj = scene.objects.get(str(identifier))
    if obj is not None:
        return obj
    try:
        uid = int(identifier)
    except (TypeError, ValueError):
        return None
    return next((item for item in scene.objects if getattr(item, "session_uid", None) == uid), None)


def _slug(value):
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "layer")).strip("_") or "layer"
    return cleaned[:40]


def _color(value, fallback=(0.8, 0.8, 0.8, 1.0)):
    if value is None:
        return list(fallback)
    if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
        raise ValueError("color must contain 3 or 4 numbers")
    result = [max(0.0, min(1.0, float(item))) for item in value]
    if len(result) == 3:
        result.append(1.0)
    return result


def _mix_node(nodes, material):
    try:
        node = nodes.new("ShaderNodeMixRGB")
        return node, node.inputs[1], node.inputs[2], node.inputs[0], node.outputs[0]
    except RuntimeError:
        node = nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        a = next(socket for socket in node.inputs if socket.name == "A")
        b = next(socket for socket in node.inputs if socket.name == "B")
        factor = next(socket for socket in node.inputs if socket.name == "Factor")
        output = next(socket for socket in node.outputs if socket.name == "Result")
        return node, a, b, factor, output


def _layer_nodes(material, layer_name):
    if not material.use_nodes or material.node_tree is None:
        return None, None
    color = next(
        (node for node in material.node_tree.nodes if node.get("bridge_layer_name") == layer_name and node.get("bridge_layer_role") == "color"),
        None,
    )
    mix = next(
        (node for node in material.node_tree.nodes if node.get("bridge_layer_name") == layer_name and node.get("bridge_layer_role") == "mix"),
        None,
    )
    return color, mix


def _layer_mask_nodes(material, layer_name):
    if not material.use_nodes or material.node_tree is None:
        return []
    return [
        node
        for node in material.node_tree.nodes
        if node.get("bridge_layer_name") == layer_name and node.get("bridge_layer_role") == "mask"
    ]


def _mask_spec(layer):
    mask = layer.get("mask")
    if mask is None:
        return None
    if not isinstance(mask, dict):
        raise ValueError("mask must be an object")
    mask_type = str(mask.get("type") or "").lower()
    if mask_type not in {"noise", "checker", "image"}:
        raise ValueError("mask.type must be noise, checker or image")
    try:
        scale = max(0.001, min(float(mask.get("scale", 6.0)), 1000.0))
        contrast = max(0.0, min(float(mask.get("contrast", 0.5)), 1.0))
        detail = max(0.0, min(float(mask.get("detail", 2.0)), 16.0))
    except (TypeError, ValueError):
        raise ValueError("mask scale, contrast and detail must be numbers")
    image_path = str(mask.get("image_path") or "").strip()
    if mask_type == "image":
        if not image_path or not os.path.isfile(os.path.expanduser(image_path)):
            raise ValueError("mask.image_path must be an existing image file")
    return {
        "type": mask_type,
        "scale": scale,
        "contrast": contrast,
        "detail": detail,
        "image_path": os.path.abspath(os.path.expanduser(image_path)) if image_path else "",
        "uv_map": str(mask.get("uv_map") or "").strip(),
    }


def _build_mask(nodes, links, material, spec, layer_name, index, factor_socket, base_factor):
    created = []
    if spec["uv_map"]:
        coords = nodes.new("ShaderNodeUVMap")
        coords.name = f"Layer {index + 1} {_slug(layer_name)} Mask UV"
        coords.uv_map = spec["uv_map"]
        vector = coords.outputs["UV"]
    else:
        coords = nodes.new("ShaderNodeTexCoord")
        coords.name = f"Layer {index + 1} {_slug(layer_name)} Mask Coordinates"
        vector = coords.outputs["Generated"]
    created.append(coords)
    if spec["type"] == "noise":
        texture = nodes.new("ShaderNodeTexNoise")
        texture.name = f"Layer {index + 1} {_slug(layer_name)} Mask Noise"
        texture.inputs["Scale"].default_value = spec["scale"]
        texture.inputs["Detail"].default_value = spec["detail"]
        value = texture.outputs["Fac"]
    elif spec["type"] == "checker":
        texture = nodes.new("ShaderNodeTexChecker")
        texture.name = f"Layer {index + 1} {_slug(layer_name)} Mask Checker"
        texture.inputs["Scale"].default_value = spec["scale"]
        texture.inputs["Color1"].default_value = (0.0, 0.0, 0.0, 1.0)
        texture.inputs["Color2"].default_value = (1.0, 1.0, 1.0, 1.0)
        value = texture.outputs["Fac"]
    else:
        texture = nodes.new("ShaderNodeTexImage")
        texture.name = f"Layer {index + 1} {_slug(layer_name)} Mask Image"
        image = bpy.data.images.load(spec["image_path"], check_existing=False)
        set_image_colorspace(image, "data")
        texture.image = image
        value = texture.outputs["Color"]
    created.append(texture)
    links.new(vector, texture.inputs["Vector"])
    if spec["type"] == "image":
        bw = nodes.new("ShaderNodeRGBToBW")
        bw.name = f"Layer {index + 1} {_slug(layer_name)} Mask BW"
        created.append(bw)
        links.new(value, bw.inputs["Color"])
        value = bw.outputs["Val"]
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.name = f"Layer {index + 1} {_slug(layer_name)} Mask Ramp"
    ramp.color_ramp.elements[0].position = max(0.0, 0.5 - spec["contrast"] / 2.0)
    ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    ramp.color_ramp.elements[1].position = min(1.0, 0.5 + spec["contrast"] / 2.0)
    ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    links.new(value, ramp.inputs["Fac"])
    created.append(ramp)
    multiply = nodes.new("ShaderNodeMath")
    multiply.name = f"Layer {index + 1} {_slug(layer_name)} Mask Factor"
    multiply.operation = "MULTIPLY"
    multiply.inputs[1].default_value = base_factor
    links.new(ramp.outputs["Color"], multiply.inputs[0])
    factor_socket.default_value = 1.0
    links.new(multiply.outputs[0], factor_socket)
    multiply["bridge_mask_role"] = "factor"
    created.append(multiply)
    for node in created:
        node["bridge_layer_name"] = layer_name
        node["bridge_layer_role"] = "mask"
        node["bridge_layer_index"] = index
    return {
        "type": spec["type"],
        "scale": round(spec["scale"], 6),
        "contrast": round(spec["contrast"], 6),
        "detail": round(spec["detail"], 6),
        "uv_map": spec["uv_map"] or None,
        "image_path": spec["image_path"] or None,
        "nodes": [node.name for node in created],
        "texture_node": texture.name,
        "ramp_node": ramp.name,
        "factor_node": multiply.name,
    }


def _layer_normal_nodes(material, layer_name):
    if not material.use_nodes or material.node_tree is None:
        return []
    return [
        node
        for node in material.node_tree.nodes
        if node.get("bridge_layer_name") == layer_name and node.get("bridge_layer_role") == "normal"
    ]


def _layer_channel_nodes(material, layer_name):
    if not material.use_nodes or material.node_tree is None:
        return {}
    result = {}
    for node in material.node_tree.nodes:
        if node.get("bridge_layer_name") == layer_name and node.get("bridge_layer_role") == "channel":
            result[node.get("bridge_channel")] = node
    return result


CHANNEL_ALIASES = {
    "roughness": "Roughness",
    "metallic": "Metallic",
    "emission_strength": "Emission Strength",
    "alpha": "Alpha",
    "ior": "IOR",
    "diffuse_roughness": "Diffuse Roughness",
    "subsurface_weight": "Subsurface Weight",
    "subsurface_scale": "Subsurface Scale",
    "subsurface_anisotropy": "Subsurface Anisotropy",
    "specular_ior_level": "Specular IOR Level",
    "anisotropic": "Anisotropic",
    "anisotropic_rotation": "Anisotropic Rotation",
    "transmission_weight": "Transmission Weight",
    "coat_weight": "Coat Weight",
    "coat_roughness": "Coat Roughness",
    "coat_ior": "Coat IOR",
    "sheen_weight": "Sheen Weight",
    "sheen_roughness": "Sheen Roughness",
    "thin_film_thickness": "Thin Film Thickness",
    "thin_film_ior": "Thin Film IOR",
    "emission_color": "Emission Color",
    "coat_tint": "Coat Tint",
    "sheen_tint": "Sheen Tint",
    "specular_tint": "Specular Tint",
    "subsurface_radius": "Subsurface Radius",
    "tangent": "Tangent",
}
CHANNEL_KEYS = {socket: alias for alias, socket in CHANNEL_ALIASES.items()}
COLOR_CHANNELS = {"Emission Color", "Coat Tint", "Sheen Tint", "Specular Tint"}
VECTOR_CHANNELS = {"Subsurface Radius", "Tangent"}
CHANNEL_RANGES = {
    "IOR": (1.0, 3.0),
    "Subsurface Scale": (0.0, 10.0),
    "Coat IOR": (1.0, 3.0),
    "Thin Film IOR": (1.0, 3.0),
    "Thin Film Thickness": (0.0, 10000.0),
    "Emission Strength": (0.0, 100.0),
}
CHANNEL_SCHEMA_PROPERTIES = {
    alias: (
        {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4}
        if socket in COLOR_CHANNELS
        else (
            {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
            if socket in VECTOR_CHANNELS
            else {
                "type": "number",
                "minimum": CHANNEL_RANGES.get(socket, (0.0, 1.0))[0],
                "maximum": CHANNEL_RANGES.get(socket, (0.0, 1.0))[1],
            }
        )
    )
    for alias, socket in CHANNEL_ALIASES.items()
}
CHANNEL_SCHEMA_VALUE = {"type": ["number", "array"], "items": {"type": "number"}, "minItems": 3, "maxItems": 4}


@lru_cache(maxsize=1)
def _principled_input_map():
    probe = bpy.data.materials.new("__bridge_channel_probe__")
    try:
        probe.use_nodes = True
        principled = _principled(probe)
        return tuple(
            (socket.name, socket.type)
            for socket in principled.inputs
            if socket.type in {"VALUE", "RGBA", "VECTOR"} and principled.inputs.get(socket.name) is not None
        )
    finally:
        bpy.data.materials.remove(probe)


def _float_principled_inputs():
    return tuple(name for name, kind in _principled_input_map() if kind == "VALUE")


def _color_principled_inputs():
    return tuple(name for name, kind in _principled_input_map() if kind == "RGBA" and name != "Base Color")


def _vector_principled_inputs():
    return tuple(name for name, kind in _principled_input_map() if kind == "VECTOR" and name in VECTOR_CHANNELS)


def _channel_socket_name(channel):
    value = str(channel or "").strip()
    if not value:
        return None
    if value in CHANNEL_ALIASES:
        return CHANNEL_ALIASES[value]
    for socket_name in set(CHANNEL_ALIASES.values()):
        if value.lower() == socket_name.lower():
            return socket_name
    return None


def _channel_entry_key(socket_name):
    return CHANNEL_KEYS.get(socket_name, socket_name)


def _channel_bounds(socket_name):
    return CHANNEL_RANGES.get(socket_name, (0.0, 1.0))


def _normalize_channel_value(socket_name, kind, value):
    if kind == "VALUE":
        low, high = _channel_bounds(socket_name)
        try:
            return max(low, min(float(value), high))
        except (TypeError, ValueError):
            raise ValueError(f"channel '{socket_name}' must be a number")
    if kind == "RGBA":
        if not isinstance(value, (list, tuple)) or not 3 <= len(value) <= 4:
            raise ValueError(f"channel '{socket_name}' must be an RGB or RGBA array")
        try:
            components = [max(0.0, min(float(item), 1.0)) for item in value]
        except (TypeError, ValueError):
            raise ValueError(f"channel '{socket_name}' components must be numbers")
        if len(components) == 3:
            components.append(1.0)
        return components
    if kind == "VECTOR":
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError(f"channel '{socket_name}' must be an XYZ array of three numbers")
        try:
            return [max(-1e4, min(float(item), 1e4)) for item in value]
        except (TypeError, ValueError):
            raise ValueError(f"channel '{socket_name}' components must be numbers")
    raise ValueError(f"channel '{socket_name}' is not a float, color or vector Principled input")


def _channel_spec(channel, value):
    socket_name = _channel_socket_name(channel)
    kind = dict(_principled_input_map()).get(socket_name) if socket_name else None
    if socket_name is None or kind not in {"VALUE", "RGBA", "VECTOR"}:
        raise ValueError(f"channel '{channel}' is not a supported float/color/vector Principled input")
    normalized = _normalize_channel_value(socket_name, kind, value)
    return _channel_entry_key(socket_name), {
        "socket": socket_name,
        "value": normalized,
        "kind": "vector" if kind == "VECTOR" else ("color" if kind == "RGBA" else "float"),
    }


def _channel_socket(principled, channel):
    socket_name = _channel_socket_name(channel)
    if socket_name is None:
        return None
    return principled.inputs.get(socket_name)


def _color_node_defaults(nodes, color_node, color):
    if color_node is not None:
        color_node.outputs[0].default_value = color


def _float_mix(nodes):
    node = nodes.new("ShaderNodeMix")
    node.data_type = "FLOAT"
    factor = next(socket for socket in node.inputs if socket.name == "Factor" and socket.enabled)
    a = next(socket for socket in node.inputs if socket.name == "A" and socket.enabled)
    b = next(socket for socket in node.inputs if socket.name == "B" and socket.enabled)
    result = next(socket for socket in node.outputs if socket.name == "Result" and socket.enabled)
    return node, factor, a, b, result


def _mix_socket(node, name):
    return next(socket for socket in node.inputs if socket.name == name and socket.enabled)


def _color_mix(nodes):
    node = nodes.new("ShaderNodeMix")
    node.data_type = "RGBA"
    result = next(socket for socket in node.outputs if socket.name == "Result" and socket.enabled)
    return node, _mix_socket(node, "Factor"), _mix_socket(node, "A"), _mix_socket(node, "B"), result


def _vector_mix(nodes):
    node = nodes.new("ShaderNodeMix")
    node.data_type = "VECTOR"
    result = next(socket for socket in node.outputs if socket.name == "Result" and socket.enabled)
    return node, _mix_socket(node, "Factor"), _mix_socket(node, "A"), _mix_socket(node, "B"), result


def _channel_node_value(node):
    value = _mix_socket(node, "B").default_value
    if hasattr(value, "__len__"):
        return [round(float(item), 6) for item in value]
    return round(float(value), 6)


def _principled(material):
    nodes = material.node_tree.nodes
    node = next((item for item in nodes if item.type == "BSDF_PRINCIPLED"), None)
    if node is None:
        node = nodes.new("ShaderNodeBsdfPrincipled")
        output = next((item for item in nodes if item.type == "OUTPUT_MATERIAL"), None) or nodes.new("ShaderNodeOutputMaterial")
        material.node_tree.links.new(node.outputs[0], output.inputs["Surface"])
    return node


def create_layered_material(object_id, material_name="", base_color=None, layers=None, replace_slot=-1, roughness=0.5, metallic=0.0, base_channels=None):
    request_id = _request()
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    layers = list(layers or [])
    if len(layers) > MAX_LAYERS:
        return _error("INVALID_INPUT", f"At most {MAX_LAYERS} layers are supported", {"count": len(layers)}, request_id)
    try:
        base = _color(base_color)
        roughness = max(0.0, min(float(roughness), 1.0))
        metallic = max(0.0, min(float(metallic), 1.0))
    except (TypeError, ValueError) as exc:
        return _error("INVALID_INPUT", f"material parameter: {exc}", {}, request_id)
    names = []
    mask_specs = []
    channel_specs = []
    normal_specs = []
    for layer in layers:
        name = str(layer.get("name") or "").strip()
        if not name:
            return _error("INVALID_INPUT", "Every layer needs a name", {}, request_id)
        if name in names:
            return _error("INVALID_INPUT", f"Duplicate layer name: {name}", {}, request_id)
        names.append(name)
        blend = str(layer.get("blend_type") or "MIX").upper()
        if blend not in BLEND_TYPES:
            return _error("INVALID_INPUT", f"Unknown blend_type: {blend}", {"types": list(BLEND_TYPES)}, request_id)
        try:
            mask_specs.append(_mask_spec(layer))
        except ValueError as exc:
            return _error("INVALID_INPUT", f"layer '{name}' mask: {exc}", {}, request_id)
        channels = layer.get("channels")
        if channels is None:
            channel_specs.append({})
        else:
            if not isinstance(channels, dict):
                return _error("INVALID_INPUT", f"layer '{name}' channels must be an object", {}, request_id)
            normalized = {}
            for channel, value in channels.items():
                try:
                    key, spec = _channel_spec(channel, value)
                except ValueError as exc:
                    return _error(
                        "INVALID_INPUT",
                        f"layer '{name}': {exc}",
                        {"supported_aliases": sorted(CHANNEL_ALIASES), "principled_float_inputs": sorted(_float_principled_inputs())},
                        request_id,
                    )
                normalized[key] = spec
            channel_specs.append(normalized)
        normal = layer.get("normal")
        if normal is None:
            normal_specs.append(None)
        else:
            if not isinstance(normal, dict):
                return _error("INVALID_INPUT", f"layer '{name}' normal must be an object", {}, request_id)
            try:
                normal_specs.append({
                    "strength": max(0.0, min(float(normal.get("strength", 0.3)), 1.0)),
                    "distance": max(0.0, min(float(normal.get("distance", 0.1)), 1.0)),
                })
            except (TypeError, ValueError):
                return _error("INVALID_INPUT", f"layer '{name}' normal strength/distance must be numbers", {}, request_id)
    base_channel_specs = {}
    if base_channels is not None:
        if not isinstance(base_channels, dict):
            return _error("INVALID_INPUT", "base_channels must be an object of channel name to number/color", {}, request_id)
        for channel, value in base_channels.items():
            try:
                _, spec = _channel_spec(channel, value)
            except ValueError as exc:
                return _error(
                    "INVALID_INPUT",
                    f"base_channels: {exc}",
                    {"supported_aliases": sorted(CHANNEL_ALIASES), "principled_inputs": [name for name, kind in _principled_input_map()]},
                    request_id,
                )
            base_channel_specs[spec["socket"]] = spec["value"]
    undo_pushed = False
    try:
        bpy.ops.ed.undo_push(message="Create layered material")
        undo_pushed = True
    except Exception:
        pass
    material = bpy.data.materials.new(str(material_name or f"{obj.name}_Layered").strip())
    material.use_nodes = True
    material.diffuse_color = base
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Layer Output"
    principled = nodes.new("ShaderNodeBsdfPrincipled")
    principled.name = "Layer Principled"
    principled.inputs["Roughness"].default_value = roughness
    principled.inputs["Metallic"].default_value = metallic
    for socket_name, value in base_channel_specs.items():
        principled.inputs[socket_name].default_value = value
    links.new(principled.outputs[0], output.inputs["Surface"])
    base_channels = {
        _channel_entry_key(socket_name): round(float(principled.inputs[socket_name].default_value), 6)
        for socket_name in _float_principled_inputs()
    }
    for socket_name in _color_principled_inputs():
        base_channels[_channel_entry_key(socket_name)] = [round(float(value), 6) for value in principled.inputs[socket_name].default_value]
    for socket_name in _vector_principled_inputs():
        base_channels[_channel_entry_key(socket_name)] = [round(float(value), 6) for value in principled.inputs[socket_name].default_value]
    base_channels["roughness"] = roughness
    base_channels["metallic"] = metallic
    channel_previous = {socket_name: None for socket_name in _float_principled_inputs()}
    channel_previous.update({socket_name: None for socket_name in _color_principled_inputs()})
    channel_previous.update({socket_name: None for socket_name in _vector_principled_inputs()})
    normal_previous = None
    previous = nodes.new("ShaderNodeRGB")
    previous.name = "Layer Base"
    previous.label = "Base"
    previous.outputs[0].default_value = base
    entries = []
    for index, layer in enumerate(layers):
        name = str(layer["name"])
        color_value = _color(layer.get("color"), base)
        rgb = nodes.new("ShaderNodeRGB")
        rgb.name = f"Layer {index + 1} {_slug(name)} Color"
        rgb.label = name
        rgb.outputs[0].default_value = color_value
        mix, color_a, color_b, factor, mix_output = _mix_node(nodes, material)
        mix.name = f"Layer {index + 1} {_slug(name)} Mix"
        mix.label = name
        mix.blend_type = str(layer.get("blend_type") or "MIX").upper()
        try:
            factor.default_value = max(0.0, min(1.0, float(layer.get("factor", 0.5))))
        except (TypeError, ValueError):
            return _error("INVALID_INPUT", f"layer '{name}' factor must be a number", {}, request_id)
        factor_value = float(factor.default_value)
        mix.mute = not bool(layer.get("enabled", True))
        for node, role in ((rgb, "color"), (mix, "mix")):
            node["bridge_layer_name"] = name
            node["bridge_layer_role"] = role
            node["bridge_layer_index"] = index
        links.new(previous.outputs[0], color_a)
        links.new(rgb.outputs[0], color_b)
        mask_entry = None
        if mask_specs[index] is not None:
            try:
                mask_entry = _build_mask(
                    nodes,
                    links,
                    material,
                    mask_specs[index],
                    name,
                    index,
                    factor,
                    factor_value,
                )
            except Exception as exc:
                bpy.data.materials.remove(material)
                return _error("CAPABILITY_UNAVAILABLE", f"Could not build mask for '{name}': {type(exc).__name__}: {exc}", {}, request_id)
        channel_entry = {}
        for channel, spec in channel_specs[index].items():
            if spec["kind"] == "vector":
                channel_node, channel_factor, channel_a, channel_b, channel_result = _vector_mix(nodes)
            elif spec["kind"] == "color":
                channel_node, channel_factor, channel_a, channel_b, channel_result = _color_mix(nodes)
            else:
                channel_node, channel_factor, channel_a, channel_b, channel_result = _float_mix(nodes)
            channel_node.name = f"Layer {index + 1} {_slug(name)} {channel.title()} Override"
            channel_node.label = f"{name} {channel}"
            channel_node["bridge_layer_name"] = name
            channel_node["bridge_layer_role"] = "channel"
            channel_node["bridge_layer_index"] = index
            channel_node["bridge_channel"] = channel
            channel_node["bridge_socket"] = spec["socket"]
            channel_node["bridge_kind"] = spec["kind"]
            if mask_entry is not None:
                mask_factor = next(
                    (node for node in nodes if node.name == mask_entry["factor_node"]),
                    None,
                )
                if mask_factor is not None:
                    links.new(mask_factor.outputs[0], channel_factor)
            else:
                channel_factor.default_value = factor_value
            if channel_previous[spec["socket"]] is None:
                channel_a.default_value = base_channels[channel]
            else:
                links.new(channel_previous[spec["socket"]], channel_a)
            channel_b.default_value = spec["value"]
            channel_previous[spec["socket"]] = channel_result
            channel_entry[channel] = {"value": spec["value"], "node": channel_node.name, "socket": spec["socket"], "kind": spec["kind"]}
        normal_entry = None
        if normal_specs[index] is not None:
            bump = nodes.new("ShaderNodeBump")
            bump.name = f"Layer {index + 1} {_slug(name)} Normal"
            bump.label = f"{name} normal"
            bump.inputs["Strength"].default_value = normal_specs[index]["strength"]
            bump.inputs["Distance"].default_value = normal_specs[index]["distance"]
            bump["bridge_layer_name"] = name
            bump["bridge_layer_role"] = "normal"
            bump["bridge_layer_index"] = index
            if mask_entry is not None:
                ramp = next((node for node in nodes if node.name == mask_entry["ramp_node"]), None)
                if ramp is not None:
                    links.new(ramp.outputs["Color"], bump.inputs["Height"])
            else:
                noise = nodes.new("ShaderNodeTexNoise")
                noise.name = f"Layer {index + 1} {_slug(name)} Normal Noise"
                noise.inputs["Scale"].default_value = 20.0
                noise.inputs["Detail"].default_value = 2.0
                links.new(noise.outputs["Fac"], bump.inputs["Height"])
                noise["bridge_layer_name"] = name
                noise["bridge_layer_role"] = "normal"
                noise["bridge_layer_index"] = index
            if normal_previous is not None:
                links.new(normal_previous, bump.inputs["Normal"])
            normal_previous = bump.outputs["Normal"]
            normal_entry = {
                "strength": round(normal_specs[index]["strength"], 6),
                "distance": round(normal_specs[index]["distance"], 6),
                "node": bump.name,
            }
        previous = mix
        entries.append(
            {
                "name": name,
                "index": index,
                "color": color_value,
                "factor": round(factor_value, 6),
                "blend_type": mix.blend_type,
                "enabled": not mix.mute,
                "rgb_node": rgb.name,
                "mix_node": mix.name,
                "mask": mask_entry,
                "channels": channel_entry,
                "normal": normal_entry,
            }
        )
    links.new(previous.outputs[0], principled.inputs["Base Color"])
    for socket_name, channel_output in channel_previous.items():
        if channel_output is not None:
            links.new(channel_output, principled.inputs[socket_name])
    if normal_previous is not None:
        links.new(normal_previous, principled.inputs["Normal"])
    if not layers:
        principled.inputs["Base Color"].default_value = base
    slot_index = len(obj.material_slots)
    try:
        if replace_slot >= 0:
            if replace_slot >= len(obj.material_slots):
                return _error("INVALID_INPUT", "replace_slot is outside the material slots", {"slots": len(obj.material_slots)}, request_id)
            obj.material_slots[replace_slot].material = material
            slot_index = replace_slot
        else:
            obj.data.materials.append(material)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {}, request_id)
    data = {
        "object": obj.name,
        "material": material.name,
        "slot_index": slot_index,
        "base_color": base,
        "base_channels": base_channels,
        "layers": entries,
        "layer_count": len(entries),
        "node_count": len(nodes),
        "undo_checkpoint": undo_pushed,
        "saved": False,
        "scene_revision": _scene_revision(),
        "implementation": "blender_node_layers",
        "note": "Blender RGB/Mix node layers, not Mixar Paint; no image masks or AI generation.",
    }
    return _result(envelope(request_id, "complete", data, []))


PROCEDURAL_PRESETS = ("noise", "wood", "marble", "checker", "gradient", "brick")


def create_procedural_material(
    preset="noise",
    object_id="",
    material_name="",
    color_a=None,
    color_b=None,
    scale=5.0,
    detail=2.0,
    roughness=0.5,
    metallic=0.0,
    replace_slot=-1,
):
    request_id = _request()
    preset = str(preset or "noise").lower()
    if preset not in PROCEDURAL_PRESETS:
        return _error("INVALID_INPUT", f"Unknown preset: {preset}", {"presets": list(PROCEDURAL_PRESETS)}, request_id)
    obj = None
    if str(object_id or "").strip():
        obj = _find_object(object_id)
        if obj is None:
            return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    try:
        first = _color(color_a, (0.16, 0.09, 0.04, 1.0))
        second = _color(color_b, (0.72, 0.56, 0.36, 1.0))
        scale = max(0.001, min(float(scale), 1000.0))
        detail = max(0.0, min(float(detail), 16.0))
        roughness = max(0.0, min(float(roughness), 1.0))
        metallic = max(0.0, min(float(metallic), 1.0))
    except (TypeError, ValueError) as exc:
        return _error("INVALID_INPUT", f"invalid material parameter: {exc}", {}, request_id)
    undo_pushed = False
    try:
        bpy.ops.ed.undo_push(message="Create procedural material")
        undo_pushed = True
    except Exception:
        pass
    material = bpy.data.materials.new(str(material_name or f"Procedural {preset.title()}").strip())
    material.use_nodes = True
    material.diffuse_color = first
    material["bridge_procedural_preset"] = preset
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    output.name = "Procedural Output"
    principled = nodes.new("ShaderNodeBsdfPrincipled")
    principled.name = "Procedural Principled"
    principled.inputs["Roughness"].default_value = roughness
    principled.inputs["Metallic"].default_value = metallic
    links.new(principled.outputs[0], output.inputs["Surface"])
    coordinates = nodes.new("ShaderNodeTexCoord")
    coordinates.name = "Procedural Coordinates"
    if preset == "noise":
        texture = nodes.new("ShaderNodeTexNoise")
        texture.name = "Procedural Noise"
        texture.inputs["Scale"].default_value = scale
        texture.inputs["Detail"].default_value = detail
        texture.inputs["Roughness"].default_value = 0.55
        factor_socket = texture.outputs["Fac"]
    elif preset in {"wood", "marble"}:
        texture = nodes.new("ShaderNodeTexWave")
        texture.name = f"Procedural {preset.title()}"
        texture.wave_type = "BANDS"
        texture.bands_direction = "X" if preset == "wood" else "Z"
        texture.wave_profile = "SIN"
        texture.inputs["Scale"].default_value = scale
        texture.inputs["Distortion"].default_value = 8.0 if preset == "wood" else 14.0
        texture.inputs["Detail"].default_value = detail
        texture.inputs["Detail Scale"].default_value = 2.0
        factor_socket = texture.outputs["Fac"]
    elif preset == "checker":
        texture = nodes.new("ShaderNodeTexChecker")
        texture.name = "Procedural Checker"
        texture.inputs["Scale"].default_value = scale
        texture.inputs["Color1"].default_value = first
        texture.inputs["Color2"].default_value = second
        factor_socket = texture.outputs["Color"]
    elif preset == "gradient":
        texture = nodes.new("ShaderNodeTexGradient")
        texture.name = "Procedural Gradient"
        texture.gradient_type = "LINEAR"
        factor_socket = texture.outputs["Fac"]
    else:
        texture = nodes.new("ShaderNodeTexBrick")
        texture.name = "Procedural Brick"
        texture.inputs["Scale"].default_value = scale
        texture.inputs["Color1"].default_value = first
        texture.inputs["Color2"].default_value = second
        texture.inputs["Mortar"].default_value = (0.05, 0.05, 0.05, 1.0)
        texture.inputs["Mortar Size"].default_value = 0.02
        texture.inputs["Brick Width"].default_value = 0.5
        texture.inputs["Row Height"].default_value = 0.25
        factor_socket = texture.outputs["Color"]
    links.new(coordinates.outputs["Generated"], texture.inputs["Vector"])
    if preset in {"checker", "brick"}:
        links.new(factor_socket, principled.inputs["Base Color"])
        ramp = None
    else:
        ramp = nodes.new("ShaderNodeValToRGB")
        ramp.name = "Procedural Ramp"
        ramp.color_ramp.elements[0].position = 0.3
        ramp.color_ramp.elements[0].color = first
        ramp.color_ramp.elements[1].position = 0.7
        ramp.color_ramp.elements[1].color = second
        links.new(factor_socket, ramp.inputs["Fac"])
        links.new(ramp.outputs["Color"], principled.inputs["Base Color"])
    slot_index = None
    if obj is not None:
        if not hasattr(obj.data, "materials"):
            bpy.data.materials.remove(material)
            return _error("CAPABILITY_UNAVAILABLE", f"Object '{obj.name}' cannot hold materials", {"type": obj.type}, request_id)
        try:
            if replace_slot >= 0:
                if replace_slot >= len(obj.material_slots):
                    bpy.data.materials.remove(material)
                    return _error("INVALID_INPUT", "replace_slot is outside the material slots", {"slots": len(obj.material_slots)}, request_id)
                obj.material_slots[replace_slot].material = material
                slot_index = replace_slot
            else:
                obj.data.materials.append(material)
                slot_index = len(obj.material_slots) - 1
        except Exception as exc:
            bpy.data.materials.remove(material)
            return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {}, request_id)
    data = {
        "preset": preset,
        "material": material.name,
        "object": obj.name if obj is not None else None,
        "slot_index": slot_index,
        "colors": {"a": first, "b": second},
        "scale": round(scale, 6),
        "detail": round(detail, 6),
        "roughness": round(roughness, 6),
        "metallic": round(metallic, 6),
        "nodes": [{"name": node.name, "type": node.type} for node in nodes],
        "node_count": len(nodes),
        "base_color_linked": bool(principled.inputs["Base Color"].is_linked),
        "undo_checkpoint": undo_pushed,
        "saved": False,
        "scene_revision": _scene_revision(),
        "implementation": "blender_procedural_nodes",
        "ai_generated": False,
        "note": "Local Blender procedural texture nodes; not a Mixar AI generation or a Paint layer stack.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _material(material_id):
    material = bpy.data.materials.get(str(material_id))
    if material is None:
        raise KeyError(f"Material '{material_id}' not found")
    return material


def set_paint_layer(material_id, layer_name, color=None, factor=None, enabled=None, blend_type=None, roughness=None, metallic=None, emission_strength=None, alpha=None, channels=None, normal_strength=None, normal_distance=None):
    request_id = _request()
    try:
        material = _material(material_id)
    except KeyError as exc:
        return _error("MATERIAL_NOT_FOUND", str(exc), {}, request_id)
    color_node, mix = _layer_nodes(material, str(layer_name))
    if color_node is None or mix is None:
        return _error("LAYER_NOT_FOUND", f"Layer '{layer_name}' not found in {material.name}", {}, request_id)
    if channels is not None and not isinstance(channels, dict):
        return _error("INVALID_INPUT", "channels must be an object of channel name to number", {}, request_id)
    requested_channels = dict(channels or {})
    for channel, value in (("roughness", roughness), ("metallic", metallic), ("emission_strength", emission_strength), ("alpha", alpha)):
        if value is not None:
            requested_channels[channel] = value
    if color is None and factor is None and enabled is None and blend_type is None and not requested_channels and normal_strength is None and normal_distance is None:
        return _error("INVALID_INPUT", "Provide color, factor, enabled, blend_type, a channel override or normal settings", {}, request_id)
    normal_node = next(iter(_layer_normal_nodes(material, str(layer_name))), None)
    if (normal_strength is not None or normal_distance is not None) and normal_node is None:
        return _error("INVALID_INPUT", f"Layer '{layer_name}' has no normal override", {}, request_id)
    normal_values = {}
    for key, value in (("strength", normal_strength), ("distance", normal_distance)):
        if value is None:
            continue
        try:
            normal_values[key] = max(0.0, min(float(value), 1.0))
        except (TypeError, ValueError):
            return _error("INVALID_INPUT", f"normal_{key} must be a number", {}, request_id)
    channel_nodes = _layer_channel_nodes(material, str(layer_name))
    input_kinds = dict(_principled_input_map())
    channel_values = {}
    for channel, value in requested_channels.items():
        socket_name = _channel_socket_name(channel)
        kind = input_kinds.get(socket_name) if socket_name else None
        if socket_name is None or kind not in {"VALUE", "RGBA", "VECTOR"}:
            return _error(
                "INVALID_INPUT",
                f"channel '{channel}' is not a supported float/color/vector Principled input",
                {"supported_aliases": sorted(CHANNEL_ALIASES)},
                request_id,
            )
        key = _channel_entry_key(socket_name)
        if key not in channel_nodes:
            return _error("INVALID_INPUT", f"Layer '{layer_name}' has no {key} channel override", {"channels": sorted(channel_nodes)}, request_id)
        try:
            channel_values[key] = _normalize_channel_value(socket_name, kind, value)
        except ValueError as exc:
            return _error("INVALID_INPUT", str(exc), {}, request_id)
    mask_factor = next(
        (
            node
            for node in _layer_mask_nodes(material, str(layer_name))
            if node.type == "MATH" and node.get("bridge_mask_role") == "factor"
        ),
        None,
    )
    factor_socket = mask_factor.inputs[1] if mask_factor is not None else mix.inputs[0]
    try:
        new_color = _color(color) if color is not None else None
    except (TypeError, ValueError) as exc:
        return _error("INVALID_INPUT", f"color: {exc}", {}, request_id)
    before = {
        "color": [round(float(value), 6) for value in color_node.outputs[0].default_value],
        "factor": round(float(factor_socket.default_value), 6),
        "enabled": not mix.mute,
        "blend_type": mix.blend_type,
        "masked": mask_factor is not None,
        "channels": {channel: _channel_node_value(node) for channel, node in channel_nodes.items()},
        "normal": {
            "strength": round(float(normal_node.inputs["Strength"].default_value), 6),
            "distance": round(float(normal_node.inputs["Distance"].default_value), 6),
        } if normal_node is not None else None,
    }
    undo_pushed = False
    try:
        bpy.ops.ed.undo_push(message="Set material layer")
        undo_pushed = True
    except Exception:
        pass
    if new_color is not None:
        color_node.outputs[0].default_value = new_color
    if factor is not None:
        try:
            factor_value = max(0.0, min(1.0, float(factor)))
        except (TypeError, ValueError):
            return _error("INVALID_INPUT", "factor must be a number", {}, request_id)
        factor_socket.default_value = factor_value
        if mask_factor is None:
            for node in channel_nodes.values():
                channel_factor = next(socket for socket in node.inputs if socket.name == "Factor" and socket.enabled)
                if not channel_factor.is_linked:
                    channel_factor.default_value = factor_value
    if enabled is not None:
        mix.mute = not bool(enabled)
    if blend_type is not None:
        value = str(blend_type).upper()
        if value not in BLEND_TYPES:
            return _error("INVALID_INPUT", f"Unknown blend_type: {value}", {"types": list(BLEND_TYPES)}, request_id)
        mix.blend_type = value
    for channel, value in channel_values.items():
        _mix_socket(channel_nodes[channel], "B").default_value = value
    if normal_node is not None:
        for key, value in normal_values.items():
            normal_node.inputs["Strength" if key == "strength" else "Distance"].default_value = value
    after = {
        "color": [round(float(value), 6) for value in color_node.outputs[0].default_value],
        "factor": round(float(factor_socket.default_value), 6),
        "enabled": not mix.mute,
        "blend_type": mix.blend_type,
        "masked": mask_factor is not None,
        "channels": {channel: _channel_node_value(node) for channel, node in channel_nodes.items()},
        "normal": {
            "strength": round(float(normal_node.inputs["Strength"].default_value), 6),
            "distance": round(float(normal_node.inputs["Distance"].default_value), 6),
        } if normal_node is not None else None,
    }
    data = {
        "material": material.name,
        "layer": layer_name,
        "mask_factor_node": mask_factor.name if mask_factor is not None else None,
        "before": before,
        "after": after,
        "undo_checkpoint": undo_pushed,
        "saved": False,
        "scene_revision": _scene_revision(),
        "implementation": "blender_node_layers",
    }
    return _result(envelope(request_id, "complete", data, []))


def remove_paint_layer(material_id, layer_name):
    request_id = _request()
    try:
        material = _material(material_id)
    except KeyError as exc:
        return _error("MATERIAL_NOT_FOUND", str(exc), {}, request_id)
    color_node, mix = _layer_nodes(material, str(layer_name))
    if color_node is None or mix is None:
        return _error("LAYER_NOT_FOUND", f"Layer '{layer_name}' not found in {material.name}", {}, request_id)
    undo_pushed = False
    try:
        bpy.ops.ed.undo_push(message="Remove material layer")
        undo_pushed = True
    except Exception:
        pass
    links = material.node_tree.links
    mask_nodes = _layer_mask_nodes(material, str(layer_name))
    channel_nodes = _layer_channel_nodes(material, str(layer_name))
    normal_nodes = _layer_normal_nodes(material, str(layer_name))
    upstream = mix.inputs[1].links[0].from_socket if mix.inputs[1].is_linked else None
    targets = [link.to_socket for link in mix.outputs[0].links]
    for link in list(mix.outputs[0].links):
        links.remove(link)
    if upstream is not None:
        for target in targets:
            links.new(upstream, target)
    material.node_tree.nodes.remove(mix)
    material.node_tree.nodes.remove(color_node)
    for node in mask_nodes:
        material.node_tree.nodes.remove(node)
    for node in channel_nodes.values():
        material.node_tree.nodes.remove(node)
    for node in normal_nodes:
        material.node_tree.nodes.remove(node)
    principled = _principled(material)
    normal_target = principled.inputs["Normal"]
    for link in list(normal_target.links):
        links.remove(link)
    normal_chain = sorted(
        (node for node in material.node_tree.nodes if node.get("bridge_layer_role") == "normal"),
        key=lambda node: node.get("bridge_layer_index", 0),
    )
    previous_normal = None
    for node in normal_chain:
        normal_input = node.inputs["Normal"]
        for link in list(normal_input.links):
            links.remove(link)
        if previous_normal is not None:
            links.new(previous_normal, normal_input)
        previous_normal = node.outputs["Normal"]
    if previous_normal is not None:
        links.new(previous_normal, normal_target)
    channels_in_use = sorted(
        {
            node.get("bridge_channel")
            for node in material.node_tree.nodes
            if node.get("bridge_layer_role") == "channel" and node.get("bridge_channel")
        }
    )
    for channel in channels_in_use:
        target = _channel_socket(principled, channel)
        if target is None:
            continue
        for link in list(target.links):
            links.remove(link)
        chain = sorted(
            (
                node
                for node in material.node_tree.nodes
                if node.get("bridge_layer_role") == "channel" and node.get("bridge_channel") == channel
            ),
            key=lambda node: node.get("bridge_layer_index", 0),
        )
        previous = None
        for node in chain:
            kind = node.get("bridge_kind", "float")
            a_socket = next(socket for socket in node.inputs if socket.name == "A" and socket.enabled)
            for link in list(a_socket.links):
                links.remove(link)
            if previous is None:
                if kind in {"color", "vector"}:
                    a_socket.default_value = list(target.default_value)
                else:
                    a_socket.default_value = float(target.default_value)
            else:
                links.new(previous, a_socket)
            previous = next(socket for socket in node.outputs if socket.name == "Result" and socket.enabled)
        if previous is not None:
            links.new(previous, target)
    remaining = sorted(
        node.get("bridge_layer_name")
        for node in material.node_tree.nodes
        if node.get("bridge_layer_role") == "mix"
    )
    data = {
        "material": material.name,
        "removed": layer_name,
        "remaining_layers": remaining,
        "layer_count": len(remaining),
        "undo_checkpoint": undo_pushed,
        "saved": False,
        "scene_revision": _scene_revision(),
        "implementation": "blender_node_layers",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "create_layered_material": {
        "fn": create_layered_material,
        "description": "Create and assign a local Blender node-layer material (RGB/Mix layers into Principled Base Color) with optional noise/checker/image masks, arbitrary float/color Principled channel overrides and normal bumps, plus optional non-layer base channel values. Not Mixar Paint projects or AI generation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "material_name": {"type": "string", "default": ""},
                "base_color": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4, "default": [0.8, 0.8, 0.8, 1.0]},
                "layers": {
                    "type": "array",
                    "maxItems": MAX_LAYERS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "color": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4},
                            "factor": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                            "blend_type": {"type": "string", "enum": list(BLEND_TYPES), "default": "MIX"},
                            "enabled": {"type": "boolean", "default": True},
                            "mask": {
                                "type": "object",
                                "properties": {
                                    "type": {"type": "string", "enum": ["noise", "checker", "image"]},
                                    "image_path": {"type": "string", "default": ""},
                                    "scale": {"type": "number", "minimum": 0.001, "maximum": 1000, "default": 6.0},
                                    "contrast": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                                    "detail": {"type": "number", "minimum": 0, "maximum": 16, "default": 2.0},
                                    "uv_map": {"type": "string", "default": ""},
                                },
                                "required": ["type"],
                                "additionalProperties": False,
                            },
                            "channels": {
                                "type": "object",
                                "properties": CHANNEL_SCHEMA_PROPERTIES,
                                "additionalProperties": CHANNEL_SCHEMA_VALUE,
                            },
                            "normal": {
                                "type": "object",
                                "properties": {
                                    "strength": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.3},
                                    "distance": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.1},
                                },
                                "additionalProperties": False,
                            },
                        },
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                },
                "replace_slot": {"type": "integer", "default": -1},
                "roughness": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                "metallic": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.0},
                "base_channels": {"type": "object", "additionalProperties": CHANNEL_SCHEMA_VALUE},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "create_procedural_material": {
        "fn": create_procedural_material,
        "description": "Create a local Blender procedural material preset (noise/wood/marble/checker/gradient/brick) with two colors, scale, detail, roughness and metallic; optionally assign it to an object slot. Not Mixar AI generation or a Paint layer stack.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "preset": {"type": "string", "enum": list(PROCEDURAL_PRESETS), "default": "noise"},
                "object_id": {"type": ["string", "integer"], "default": ""},
                "material_name": {"type": "string", "default": ""},
                "color_a": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4, "default": [0.16, 0.09, 0.04, 1.0]},
                "color_b": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4, "default": [0.72, 0.56, 0.36, 1.0]},
                "scale": {"type": "number", "minimum": 0.001, "maximum": 1000, "default": 5.0},
                "detail": {"type": "number", "minimum": 0, "maximum": 16, "default": 2.0},
                "roughness": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                "metallic": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.0},
                "replace_slot": {"type": "integer", "default": -1},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "set_paint_layer": {
        "fn": set_paint_layer,
        "description": "Change a local node-layer material's color, factor, enabled state, blend type, any supported float/color Principled channel override (via named fields or a channels object) or normal settings by layer name. Not Mixar Paint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "material_id": {"type": "string", "minLength": 1},
                "layer_name": {"type": "string", "minLength": 1},
                "color": {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 3, "maxItems": 4},
                "factor": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "enabled": {"type": ["boolean", "null"]},
                "blend_type": {"type": ["string", "null"], "enum": list(BLEND_TYPES) + [None]},
                "roughness": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "metallic": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "emission_strength": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                "alpha": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "channels": {"type": ["object", "null"], "additionalProperties": CHANNEL_SCHEMA_VALUE},
                "normal_strength": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                "normal_distance": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
            },
            "required": ["material_id", "layer_name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "remove_paint_layer": {
        "fn": remove_paint_layer,
        "description": "Remove a local node-layer from a material and reconnect the remaining chain. Not Mixar Paint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "material_id": {"type": "string", "minLength": 1},
                "layer_name": {"type": "string", "minLength": 1},
            },
            "required": ["material_id", "layer_name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
}

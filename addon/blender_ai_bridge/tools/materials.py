# SPDX-License-Identifier: GPL-3.0-or-later
"""Material graph, texture-channel and node-graph layer inspection.

Blender has no Mixar Paint layer object. The layer-stack tool reports a heuristic
derived from image-texture/mix-node paths to Base Color and never claims exact
Mixar Paint stack parity.
"""

from __future__ import annotations

from collections import deque

import bpy

from .color_management import image_colorspace_info
from .contract import _error, _request, _result
from .errors import ToolError
from .vision_contract import envelope

MAX_NODES = 300
MAX_DEPTH = 12
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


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


def _value(value):
    if isinstance(value, (int, float, bool, str)):
        return value
    try:
        return [round(float(item), 6) for item in value]
    except Exception:
        return str(value)


def _socket(socket):
    entry = {
        "name": socket.name,
        "type": socket.type,
        "linked": bool(socket.is_linked),
        "default": _value(getattr(socket, "default_value", None)),
    }
    if socket.is_linked and socket.links:
        link = socket.links[0]
        entry["from"] = {"node": link.from_node.name, "socket": link.from_socket.name}
    return entry


def _image_info(image):
    if image is None:
        return None
    filepath = image.filepath or ""
    colorspace = image_colorspace_info(image)
    return {
        "name": image.name,
        "source": image.source,
        "filepath": filepath,
        "filepath_raw": getattr(image, "filepath_raw", ""),
        "size": [int(image.size[0]), int(image.size[1])],
        "channels": int(image.channels),
        "is_float": bool(image.is_float),
        "packed": bool(image.packed_file),
        "colorspace": colorspace["name"] if colorspace else None,
        "interop_id": colorspace["interop_id"] if colorspace else None,
        "is_data": colorspace["is_data"] if colorspace else None,
        "alpha_mode": getattr(image, "alpha_mode", None),
    }


def _uv_for(node):
    value = getattr(node, "uv_map", "") or None
    if value:
        return value
    for socket in node.inputs:
        if socket.name == "Vector" and socket.is_linked:
            source = socket.links[0].from_node
            if source.type == "UVMAP":
                return getattr(source, "uv_map", None)
    return None


def _node_summary(node):
    entry = {
        "name": node.name,
        "type": node.type,
        "label": node.label,
        "mute": bool(node.mute),
        "location": [round(float(node.location[0]), 2), round(float(node.location[1]), 2)],
    }
    if node.type == "TEX_IMAGE":
        entry["image"] = _image_info(node.image)
        entry["uv_map"] = _uv_for(node)
        entry["interpolation"] = getattr(node, "interpolation", None)
        entry["extension"] = getattr(node, "extension", None)
        entry["projection"] = getattr(node, "projection", None)
    if node.type == "GROUP" and getattr(node, "node_tree", None):
        entry["node_tree"] = node.node_tree.name
    if node.type in {"MIX_RGB", "MIX"}:
        entry["blend_type"] = getattr(node, "blend_type", None)
        entry["data_type"] = getattr(node, "data_type", None)
    return entry


def _materials_for(obj=None, material_id=""):
    if material_id:
        material = bpy.data.materials.get(str(material_id))
        if material is None:
            raise ToolError(f"Material '{material_id}' not found")
        return [material]
    if obj is not None:
        materials = []
        for slot in getattr(obj, "material_slots", []):
            if slot.material is not None and slot.material not in materials:
                materials.append(slot.material)
        return materials
    raise ToolError("Provide material_id or object_id")


def _principled(nodes):
    return next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)


def _reachable_textures(material):
    """Textures reachable backward from Principled inputs, with socket names."""
    nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else []
    principled = _principled(nodes)
    if principled is None:
        return []
    result = {}
    for socket in principled.inputs:
        if not socket.is_linked:
            continue
        start = socket.links[0].from_node
        queue = deque([(start, [socket.name], [start], 0)])
        seen = set()
        while queue:
            node, path, path_nodes, depth = queue.popleft()
            if node.name in seen or depth > MAX_DEPTH:
                continue
            seen.add(node.name)
            if node.type == "TEX_IMAGE":
                entry = result.setdefault(
                    node.name,
                    {
                        "node": node.name,
                        "image": _node_summary(node).get("image"),
                        "uv_map": _uv_for(node),
                        "feeds": [],
                        "path_types": [],
                        "path_nodes": [],
                    },
                )
                if socket.name not in entry["feeds"]:
                    entry["feeds"].append(socket.name)
                for path_node in path_nodes:
                    if path_node.name not in entry["path_nodes"]:
                        entry["path_nodes"].append(path_node.name)
                    if path_node.type not in entry["path_types"]:
                        entry["path_types"].append(path_node.type)
                continue
            for input_socket in node.inputs:
                if not input_socket.is_linked:
                    continue
                queue.append((input_socket.links[0].from_node, path + [node.type], path_nodes + [input_socket.links[0].from_node], depth + 1))
    return sorted(result.values(), key=lambda item: item["node"])


def _material_summary(material):
    nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else []
    principled = _principled(nodes)
    return {
        "name": material.name,
        "users": material.users,
        "use_nodes": bool(material.use_nodes),
        "node_tree": material.node_tree.name if material.node_tree else None,
        "node_count": len(nodes),
        "link_count": len(material.node_tree.links) if material.node_tree else 0,
        "surface_render_method": getattr(material, "surface_render_method", None),
        "blend_method": getattr(material, "blend_method", None),
        "use_backface_culling": bool(getattr(material, "use_backface_culling", False)),
        "use_screen_refraction": bool(getattr(material, "use_screen_refraction", False)),
        "alpha_threshold": float(getattr(material, "alpha_threshold", 0.5)),
        "principled": principled.name if principled else None,
    }


def inspect_material(material_id="", object_id="", include_nodes=True, max_nodes=MAX_NODES):
    request_id = _request()
    try:
        obj = _find_object(object_id) if object_id else None
        if object_id and obj is None:
            return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
        materials = _materials_for(obj, material_id)
    except ToolError as exc:
        return _error("MATERIAL_NOT_FOUND", str(exc), {}, request_id)
    limit = max(1, min(int(max_nodes), MAX_NODES))
    entries = []
    for material in materials:
        entry = _material_summary(material)
        nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else []
        if include_nodes:
            entry["nodes"] = [_node_summary(node) for node in list(nodes)[:limit]]
            entry["nodes_truncated"] = len(nodes) > limit
            principled = _principled(nodes)
            if principled is not None:
                entry["inputs"] = [_socket(socket) for socket in principled.inputs]
                entry["outputs"] = [_socket(socket) for socket in principled.outputs]
            entry["textures"] = _reachable_textures(material)
            entry["images"] = sorted(
                {
                    image.name: _image_info(image)
                    for node in nodes if node.type == "TEX_IMAGE" and node.image is not None
                    for image in [node.image]
                }.values(),
                key=lambda item: item["name"],
            )
        entries.append(entry)
    data = {
        "object": obj.name if obj else None,
        "object_id": obj.name if obj else None,
        "count": len(entries),
        "materials": entries,
    }
    return _result(envelope(request_id, "complete", data, []))


def inspect_paint_channels(object_id, max_items=100):
    request_id = _request()
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    limit = max(1, min(int(max_items), 200))
    materials = _materials_for(obj, "")
    entries = []
    for material in materials:
        nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else []
        entry = _material_summary(material)
        entry["textures"] = _reachable_textures(material)[:limit]
        entry["image_nodes"] = [
            _node_summary(node)
            for node in nodes
            if node.type == "TEX_IMAGE" and node.image is not None
        ][:limit]
        entries.append(entry)
    attributes = []
    mesh = obj.data if obj.type == "MESH" else None
    if mesh is not None:
        for attribute in getattr(mesh, "color_attributes", []):
            attributes.append(
                {
                    "name": attribute.name,
                    "domain": attribute.domain,
                    "data_type": attribute.data_type,
                    "active_color": bool(getattr(mesh.color_attributes, "active_color", None) is attribute),
                    "active_render": bool(getattr(mesh.color_attributes, "active_color", None) is attribute and getattr(attribute, "active_render", False)),
                }
            )
    data = {
        "object": obj.name,
        "material_slots": len(getattr(obj, "material_slots", [])),
        "materials": entries,
        "color_attributes": attributes,
        "texture_count": sum(len(item.get("textures", [])) for item in entries),
        "local_only": True,
        "note": "Reports Blender image-texture channels and color attributes, not Mixar Paint layer objects.",
    }
    return _result(envelope(request_id, "complete", data, []))


def inspect_paint_layer_stack(object_id, max_layers=50):
    request_id = _request()
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    limit = max(1, min(int(max_layers), 100))
    materials = _materials_for(obj, "")
    layers = []
    for material in materials:
        for texture in _reachable_textures(material):
            if "Base Color" not in texture.get("feeds", []):
                continue
            nodes = material.node_tree.nodes if material.node_tree else []
            blend_node = next(
                (node for node in nodes if node.type in {"MIX_RGB", "MIX"} and node.name in texture.get("path_nodes", [])),
                None,
            )
            factor = None
            if blend_node is not None:
                factor_socket = next((socket for socket in blend_node.inputs if socket.name in {"Factor", "Fac"}), None)
                if factor_socket is not None:
                    factor = _socket(factor_socket)
            layers.append(
                {
                    "material": material.name,
                    "node": texture["node"],
                    "image": texture.get("image"),
                    "uv_map": texture.get("uv_map"),
                    "feeds": texture.get("feeds", []),
                    "path_types": texture.get("path_types", []),
                    "blend_type": getattr(blend_node, "blend_type", None) if blend_node else None,
                    "factor": factor,
                }
            )
    layers = layers[:limit]
    data = {
        "object": obj.name,
        "count": len(layers),
        "layers": layers,
        "method": "node_graph_heuristic",
        "exact": False,
        "note": (
            "Blender has no Mixar Paint layer object. Layers here are image-texture nodes "
            "reachable to Principled Base Color; mix blend/factor is read from the first "
            "mixing node on the path. This is not a full paint-layer stack."
        ),
    }
    return _result(envelope(request_id, "complete", data, []))


TOOLS = {
    "inspect_material": {
        "fn": inspect_material,
        "description": "Inspect a material or all materials on an object: nodes, Principled inputs, reachable image textures, UV maps, image settings and links. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "material_id": {"type": "string", "default": ""},
                "object_id": {"type": ["string", "integer"]},
                "include_nodes": {"type": "boolean", "default": True},
                "max_nodes": {"type": "integer", "minimum": 1, "maximum": MAX_NODES, "default": MAX_NODES},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "inspect_paint_channels": {
        "fn": inspect_paint_channels,
        "description": "Inspect texture channels feeding a mesh object's materials, image settings, UV maps and color attributes. Local Blender data, not Mixar Paint layers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 200, "default": 100},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "inspect_paint_layer_stack": {
        "fn": inspect_paint_layer_stack,
        "description": "Heuristically list image-texture layers feeding Base Color with mix blend/factor and UV map. Not an exact Mixar Paint layer stack; read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "max_layers": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

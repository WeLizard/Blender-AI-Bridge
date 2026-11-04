# SPDX-License-Identifier: GPL-3.0-or-later
"""Assembly/hierarchy inspection for parented parts and constraints."""

from __future__ import annotations

import bpy

from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

MAX_DEPTH = 12
MAX_CHILDREN = 200
MAX_NODES = 1000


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


def _bounds(obj, depsgraph):
    try:
        evaluated = obj.evaluated_get(depsgraph)
        corners = [evaluated.matrix_world @ type(evaluated.location)(corner) for corner in evaluated.bound_box]
        low = [min(float(corner[index]) for corner in corners) for index in range(3)]
        high = [max(float(corner[index]) for corner in corners) for index in range(3)]
        return {"min": [round(v, 6) for v in low], "max": [round(v, 6) for v in high], "size": [round(high[i] - low[i], 6) for i in range(3)]}
    except Exception:
        return None


def _constraints(obj):
    result = []
    for constraint in getattr(obj, "constraints", []):
        target = getattr(constraint, "target", None)
        result.append(
            {
                "name": constraint.name,
                "type": constraint.type,
                "target": target.name if target else None,
                "subtarget": getattr(constraint, "subtarget", None) or None,
                "influence": round(float(getattr(constraint, "influence", 1.0)), 4),
                "mute": bool(getattr(constraint, "mute", False)),
            }
        )
    return result


def _entry(obj, depsgraph):
    mesh = obj.data if obj.type == "MESH" else None
    return {
        "name": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "type": obj.type,
        "parent": obj.parent.name if obj.parent else None,
        "children": sorted(child.name for child in obj.children),
        "collections": sorted(collection.name for collection in obj.users_collection),
        "location": [round(float(v), 6) for v in obj.location],
        "rotation_euler": [round(float(v), 6) for v in obj.rotation_euler],
        "scale": [round(float(v), 6) for v in obj.scale],
        "dimensions": [round(float(v), 6) for v in obj.dimensions],
        "bounds": _bounds(obj, depsgraph),
        "hide_viewport": bool(obj.hide_viewport),
        "hide_render": bool(obj.hide_render),
        "modifiers": [
            {"name": modifier.name, "type": modifier.type, "show_viewport": bool(modifier.show_viewport), "show_render": bool(modifier.show_render)}
            for modifier in getattr(obj, "modifiers", [])
        ],
        "constraints": _constraints(obj),
        "drivers": len(getattr(getattr(obj, "animation_data", None), "drivers", [])),
        "materials": [slot.material.name if slot.material else None for slot in getattr(obj, "material_slots", [])],
        "mesh": (
            {
                "vertices": len(mesh.vertices),
                "edges": len(mesh.edges),
                "polygons": len(mesh.polygons),
                "uv_layers": [layer.name for layer in mesh.uv_layers],
            }
            if mesh is not None
            else None
        ),
        "armature_bones": len(obj.data.bones) if obj.type == "ARMATURE" and obj.data else None,
    }


def _merge_bounds(boxes):
    boxes = [box for box in boxes if box]
    if not boxes:
        return None
    low = [min(box["min"][i] for box in boxes) for i in range(3)]
    high = [max(box["max"][i] for box in boxes) for i in range(3)]
    return {"min": low, "max": high, "size": [round(high[i] - low[i], 6) for i in range(3)]}


def inspect_assembly(object_id="", max_depth=4, max_children=100, include_constraints=True):
    request_id = _request()
    if object_id:
        root = _find_object(object_id)
        if root is None:
            return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    else:
        root = bpy.context.view_layer.objects.active
        if root is None:
            return _error("OBJECT_NOT_FOUND", "No active object; pass object_id", {}, request_id)
    depth = max(1, min(int(max_depth), MAX_DEPTH))
    child_limit = max(1, min(int(max_children), MAX_CHILDREN))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    nodes = []
    seen = set()
    bounds = []
    duplicate_index = {}
    queue = [(root, 0)]
    truncated = False
    while queue:
        obj, level = queue.pop(0)
        if obj.name in seen:
            continue
        if len(nodes) >= MAX_NODES:
            truncated = True
            break
        seen.add(obj.name)
        entry = _entry(obj, depsgraph)
        if not include_constraints:
            entry.pop("constraints", None)
        entry["depth"] = level
        entry["children_truncated"] = len(obj.children) > child_limit
        entry["children"] = entry["children"][:child_limit]
        nodes.append(entry)
        if entry.get("bounds"):
            bounds.append(entry["bounds"])
        if obj.type == "MESH" and obj.data is not None:
            duplicate_index.setdefault(obj.data.name, []).append(obj.name)
        if level < depth - 1:
            children = sorted(obj.children, key=lambda item: item.name)
            for child in children[:child_limit]:
                queue.append((child, level + 1))
        elif obj.children:
            truncated = True
    assembly_bounds = _merge_bounds(bounds)
    duplicates = [
        {"mesh_data": mesh_name, "objects": names}
        for mesh_name, names in sorted(duplicate_index.items())
        if len(names) > 1
    ]
    parts = [node["name"] for node in nodes if node["depth"] == 1]
    data = {
        "root": root.name,
        "root_type": root.type,
        "parent_chain": [item.name for item in root.parent_recursive] if root.parent else [],
        "max_depth": depth,
        "max_children": child_limit,
        "node_count": len(nodes),
        "parts": parts,
        "part_count": len(parts),
        "nodes": nodes,
        "bounds": assembly_bounds,
        "bottom_z": assembly_bounds["min"][2] if assembly_bounds else None,
        "duplicate_mesh_parts": duplicates,
        "truncated": truncated,
        "scene_revision": _scene_revision(),
        "note": "Assembly is the parent/child tree from the requested root; duplicates are objects sharing one mesh datablock.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_assembly": {
        "fn": inspect_assembly,
        "description": "Inspect a parent/child assembly from a root object: parts, transforms, world bounds, constraints, modifiers, mesh/armature stats, duplicate mesh parts and overall bounds. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"], "default": ""},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": MAX_DEPTH, "default": 4},
                "max_children": {"type": "integer", "minimum": 1, "maximum": MAX_CHILDREN, "default": 100},
                "include_constraints": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

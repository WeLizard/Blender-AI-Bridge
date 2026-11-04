# SPDX-License-Identifier: GPL-3.0-or-later
"""Typed scene-graph traversal: roots, children, descendants, ancestors, describe."""

from __future__ import annotations

import bpy

from .contract import _error, _request, _result
from .vision_contract import envelope

RELATIONS = ("roots", "children", "descendants", "ancestors", "describe")
MAX_ITEMS = 500
MAX_DEPTH = 12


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


def _summary(obj, depsgraph, depth=None, detailed=False):
    mesh = obj.data if obj.type == "MESH" else None
    selected = bool(obj.select_get()) if obj.name in bpy.context.view_layer.objects else False
    active = bpy.context.view_layer.objects.active == obj
    entry = {
        "name": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "type": obj.type,
        "parent": obj.parent.name if obj.parent else None,
        "children": sorted(child.name for child in obj.children),
        "child_count": len(obj.children),
        "collections": sorted(collection.name for collection in obj.users_collection),
        "visible": bool(obj.visible_get()),
        "selected": selected,
        "active": active,
        "location": [round(float(v), 6) for v in obj.location],
        "rotation_euler": [round(float(v), 6) for v in obj.rotation_euler],
        "scale": [round(float(v), 6) for v in obj.scale],
        "dimensions": [round(float(v), 6) for v in obj.dimensions],
        "materials": [slot.material.name if slot.material else None for slot in getattr(obj, "material_slots", [])],
    }
    if depth is not None:
        entry["depth"] = depth
    if detailed:
        entry.update(
            {
                "bounds": _bounds(obj, depsgraph),
                "modifiers": [
                    {"name": modifier.name, "type": modifier.type, "show_viewport": bool(modifier.show_viewport), "show_render": bool(modifier.show_render)}
                    for modifier in getattr(obj, "modifiers", [])
                ],
                "constraints": [
                    {
                        "name": constraint.name,
                        "type": constraint.type,
                        "target": getattr(getattr(constraint, "target", None), "name", None),
                        "influence": round(float(getattr(constraint, "influence", 1.0)), 4),
                        "mute": bool(getattr(constraint, "mute", False)),
                    }
                    for constraint in getattr(obj, "constraints", [])
                ],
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
                "drivers": len(getattr(getattr(obj, "animation_data", None), "drivers", [])),
            }
        )
    return entry


def scene_graph_query(relation, object_id="", max_depth=3, max_items=100, detailed=False):
    request_id = _request()
    if relation not in RELATIONS:
        return _error("INVALID_INPUT", f"Unknown relation: {relation}", {"relations": list(RELATIONS)}, request_id)
    limit = max(1, min(int(max_items), MAX_ITEMS))
    depth = max(1, min(int(max_depth), MAX_DEPTH))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    root = None
    if relation != "roots":
        if not object_id:
            return _error("INVALID_INPUT", f"object_id is required for relation '{relation}'", {}, request_id)
        root = _find_object(object_id)
        if root is None:
            return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)

    items = []
    truncated = False
    if relation == "roots":
        roots = sorted((obj for obj in bpy.context.scene.objects if obj.parent is None), key=lambda item: item.name)
        truncated = len(roots) > limit
        items = [_summary(obj, depsgraph, depth=0, detailed=detailed) for obj in roots[:limit]]
    elif relation == "children":
        children = sorted(root.children, key=lambda item: item.name)
        truncated = len(children) > limit
        items = [_summary(obj, depsgraph, depth=1, detailed=detailed) for obj in children[:limit]]
    elif relation == "ancestors":
        ancestors = []
        current = root.parent
        while current is not None and len(ancestors) < limit:
            ancestors.append(current)
            current = current.parent
        truncated = current is not None
        items = [_summary(obj, depsgraph, detailed=detailed) for obj in reversed(ancestors)]
    elif relation == "descendants":
        queue = [(child, 1) for child in sorted(root.children, key=lambda item: item.name)]
        visited = {root.name}
        while queue and len(items) < limit:
            obj, level = queue.pop(0)
            if obj.name in visited:
                continue
            visited.add(obj.name)
            items.append(_summary(obj, depsgraph, depth=level, detailed=detailed))
            if level < depth:
                queue.extend((child, level + 1) for child in sorted(obj.children, key=lambda item: item.name))
        truncated = bool(queue)
    else:
        items = [_summary(root, depsgraph, detailed=True)]

    data = {
        "relation": relation,
        "object": root.name if root else None,
        "max_depth": depth,
        "node_count": len(items),
        "truncated": truncated,
        "items": items,
        "note": "Parent/child hierarchy only; collection membership is reported but not traversed.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "scene_graph_query": {
        "fn": scene_graph_query,
        "description": "Query the parent/child scene graph: roots, direct children, descendants, ancestors or a detailed object description. Bounded by max_depth/max_items. Read-only; collections are reported but not traversed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "relation": {"type": "string", "enum": list(RELATIONS)},
                "object_id": {"type": ["string", "integer"], "default": ""},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": MAX_DEPTH, "default": 3},
                "max_items": {"type": "integer", "minimum": 1, "maximum": MAX_ITEMS, "default": 100},
                "detailed": {"type": "boolean", "default": False},
            },
            "required": ["relation"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

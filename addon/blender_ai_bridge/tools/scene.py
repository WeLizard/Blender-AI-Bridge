# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene inspection tools: overview, hierarchy, object details, mesh list."""

from __future__ import annotations

from collections import Counter

import bpy

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


def _r(value, digits=6):
    return round(float(value), digits)


def _vec(value, digits=6):
    return [_r(component, digits) for component in value]


def _simple(value, depth=0):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if depth >= 2:
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_simple(item, depth + 1) for item in list(value)[:20]]
    if isinstance(value, dict):
        return {str(key): _simple(item, depth + 1) for key, item in list(value.items())[:20]}
    return str(value)


def _bounds(obj, depsgraph):
    try:
        evaluated = obj.evaluated_get(depsgraph)
        corners = [evaluated.matrix_world @ type(evaluated.location)(corner) for corner in evaluated.bound_box]
        low = [min(corner[i] for corner in corners) for i in range(3)]
        high = [max(corner[i] for corner in corners) for i in range(3)]
        return {"min": _vec(low), "max": _vec(high), "size": _vec([high[i] - low[i] for i in range(3)])}
    except Exception:
        return None


def _materials(obj):
    return [
        slot.material.name if slot.material else None
        for slot in getattr(obj, "material_slots", [])
    ]


def _material_details(obj):
    details = []
    for slot in getattr(obj, "material_slots", []):
        material = slot.material
        if material is None:
            details.append(None)
            continue
        entry = {"name": material.name}
        try:
            if material.use_nodes and material.node_tree:
                entry["nodes"] = len(material.node_tree.nodes)
                entry["links"] = len(material.node_tree.links)
                entry["node_types"] = sorted({node.type for node in material.node_tree.nodes})[:20]
        except Exception:
            pass
        details.append(entry)
    return details


def _animation(obj):
    animation = getattr(obj, "animation_data", None)
    if animation is None:
        return None
    action = animation.action
    entry = {
        "action": action.name if action else None,
        "nla_tracks": len(animation.nla_tracks),
        "drivers": len(animation.drivers),
    }
    try:
        slot = animation.action_slot
        bag = action.layers[0].strips[0].channelbag(slot) if action and slot and action.layers else None
        entry["fcurves"] = len(bag.fcurves) if bag else 0
    except Exception:
        entry["fcurves"] = None
    return entry


def _visible(obj):
    try:
        return bool(obj.visible_get())
    except Exception:
        return not obj.hide_viewport


def scene_overview():
    scene = bpy.context.scene
    depsgraph = bpy.context.evaluated_depsgraph_get()
    objects = list(scene.objects)
    counts = Counter(obj.type for obj in objects)
    mesh_complexity = {"vertices": 0, "polygons": 0}
    for obj in objects:
        if obj.type == "MESH" and obj.data:
            mesh_complexity["vertices"] += len(obj.data.vertices)
            mesh_complexity["polygons"] += len(obj.data.polygons)
    roots = [obj for obj in objects if obj.parent is None]
    active = bpy.context.view_layer.objects.active
    selected = [obj.name for obj in bpy.context.selected_objects][:20]
    camera = scene.camera.name if scene.camera else None
    filepath = bpy.data.filepath
    return {
        "scene": scene.name,
        "blend_file": bpy.path.basename(filepath) if filepath else None,
        "saved": bool(filepath),
        "object_count": len(objects),
        "counts_by_type": dict(sorted(counts.items())),
        "mesh_complexity": mesh_complexity,
        "roots": [
            {
                "name": obj.name,
                "object_id": obj.name,
                "session_uid": getattr(obj, "session_uid", None),
                "type": obj.type,
                "children": len(obj.children),
                "visible": _visible(obj),
            }
            for obj in roots[:30]
        ],
        "root_count": len(roots),
        "armatures": [
            {
                "name": obj.name,
                "object_id": obj.name,
                "session_uid": getattr(obj, "session_uid", None),
                "bones": len(obj.data.bones) if obj.data else 0,
                "visible": _visible(obj),
                "pose_position": obj.data.pose_position if obj.data else None,
            }
            for obj in objects if obj.type == "ARMATURE"
        ],
        "active": active.name if active else None,
        "selected": selected,
        "mode": bpy.context.mode,
        "frame": scene.frame_current,
        "frame_range": [scene.frame_start, scene.frame_end],
        "fps": scene.render.fps,
        "camera": camera,
        "engine": scene.render.engine,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage],
        "units": scene.unit_settings.system,
        "unit_scale": scene.unit_settings.scale_length,
        "collections": len(scene.collection.children),
        "world": scene.world.name if scene.world else None,
    }


def scene_hierarchy(max_nodes=1500):
    scene = bpy.context.scene
    max_nodes = max(1, min(int(max_nodes), 5000))
    state = {"count": 0, "truncated": False}

    def node(obj):
        state["count"] += 1
        if state["count"] > max_nodes:
            state["truncated"] = True
            return None
        entry = {
            "name": obj.name,
            "object_id": obj.name,
            "session_uid": getattr(obj, "session_uid", None),
            "type": obj.type,
            "visible": _visible(obj),
            "children": [],
        }
        if obj.type == "MESH":
            entry["materials"] = _materials(obj)
        for child in obj.children:
            child_entry = node(child)
            if child_entry is not None:
                entry["children"].append(child_entry)
        return entry

    roots = [node(obj) for obj in scene.objects if obj.parent is None]
    return {
        "scene": scene.name,
        "roots": [root for root in roots if root is not None],
        "node_count": min(state["count"], max_nodes),
        "truncated": state["truncated"],
    }


def get_object_details(object_names):
    if not isinstance(object_names, list) or not object_names:
        raise ValueError("object_names must be a non-empty list")
    if len(object_names) > 32:
        raise ValueError("At most 32 objects per call")
    depsgraph = bpy.context.evaluated_depsgraph_get()
    results = []
    for name in object_names:
        obj = bpy.data.objects.get(name)
        if obj is None:
            results.append({"name": name, "error": "Object not found"})
            continue
        entry = {
            "name": obj.name,
            "object_id": obj.name,
            "session_uid": getattr(obj, "session_uid", None),
            "type": obj.type,
            "data_name": obj.data.name if obj.data else None,
            "parent": obj.parent.name if obj.parent else None,
            "parent_type": obj.parent_type if obj.parent else None,
            "children": [child.name for child in obj.children][:50],
            "collections": [collection.name for collection in obj.users_collection],
            "location": _vec(obj.location),
            "rotation_deg": _vec([value * 57.29577951308232 for value in obj.rotation_euler]),
            "scale": _vec(obj.scale),
            "dimensions": _vec(obj.dimensions),
            "world_bounds": _bounds(obj, depsgraph),
            "hide_viewport": bool(obj.hide_viewport),
            "hide_render": bool(obj.hide_render),
            "visible": _visible(obj),
            "materials": _materials(obj),
            "material_details": _material_details(obj),
            "animation": _animation(obj),
            "modifiers": [
                {
                    "name": modifier.name,
                    "type": modifier.type,
                    "show_viewport": bool(modifier.show_viewport),
                    "show_render": bool(modifier.show_render),
                    "node_group": getattr(getattr(modifier, "node_group", None), "name", None),
                }
                for modifier in obj.modifiers
            ],
            "constraints": [
                {
                    "name": constraint.name,
                    "type": constraint.type,
                    "target": getattr(getattr(constraint, "target", None), "name", None),
                }
                for constraint in obj.constraints
            ],
            "custom_properties": {
                key: _simple(value) for key, value in list(obj.items())[:20] if key != "_RNA_UI"
            },
        }
        if obj.type == "MESH" and obj.data:
            mesh = obj.data
            mesh.calc_loop_triangles()
            entry["mesh"] = {
                "vertices": len(mesh.vertices),
                "edges": len(mesh.edges),
                "polygons": len(mesh.polygons),
                "triangles": len(mesh.loop_triangles),
                "uv_layers": [layer.name for layer in mesh.uv_layers],
                "color_attributes": [
                    {"name": attribute.name, "domain": attribute.domain, "data_type": attribute.data_type}
                    for attribute in mesh.color_attributes
                ],
                "vertex_groups": {
                    "count": len(obj.vertex_groups),
                    "names": [group.name for group in obj.vertex_groups][:50],
                },
                "shape_keys": [
                    key.name for key in obj.data.shape_keys.key_blocks
                ] if obj.data.shape_keys else [],
            }
        if obj.type == "ARMATURE" and obj.data:
            entry["armature"] = {
                "bones": len(obj.data.bones),
                "bone_names": [bone.name for bone in obj.data.bones][:80],
                "pose_bones": len(obj.pose.bones) if obj.pose else 0,
                "display_type": obj.data.display_type,
            }
        if obj.type == "CAMERA" and obj.data:
            entry["camera"] = {
                "type": obj.data.type,
                "lens_mm": _r(obj.data.lens),
                "sensor_width": _r(obj.data.sensor_width),
                "clip_start": _r(obj.data.clip_start),
                "clip_end": _r(obj.data.clip_end),
                "active": bpy.context.scene.camera == obj,
            }
        if obj.type == "LIGHT" and obj.data:
            entry["light"] = {
                "type": obj.data.type,
                "energy": _r(obj.data.energy),
                "color": _vec(obj.data.color, 4),
                "use_shadow": bool(obj.data.use_shadow),
            }
        results.append(entry)
    return {"objects": results}


def list_scene_meshes(name_glob="*", limit=50):
    needle = str(name_glob or "*").strip("*").lower()
    limit = max(1, min(int(limit), 200))
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if needle:
        meshes = [obj for obj in meshes if needle in obj.name.lower()]
    active = bpy.context.view_layer.objects.active
    meshes.sort(key=lambda obj: (obj is not active, not obj.select_get(), -len(obj.data.polygons)))
    return {
        "total": len(meshes),
        "meshes": [
            {
                "name": obj.name,
                "dimensions": _vec(obj.dimensions),
                "faces": len(obj.data.polygons),
                "vertices": len(obj.data.vertices),
                "materials": len(_materials(obj)),
                "selected": bool(obj.select_get()),
                "active": obj is active,
            }
            for obj in meshes[:limit]
        ],
    }


TEXT = {"type": "string"}
NUMBER = {"type": "number"}
INTEGER = {"type": "integer"}
STRING_LIST = {"type": "array", "items": {"type": "string"}}

TOOLS = {
    "scene_overview": {
        "fn": scene_overview,
        "description": "Compact scene orientation: counts, roots, active/selected, mode, camera, render settings and units. Call this first.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": READ_ONLY,
    },
    "scene_hierarchy": {
        "fn": scene_hierarchy,
        "description": "The full outliner hierarchy in one call: roots with nested children, types, visibility and mesh materials.",
        "inputSchema": {
            "type": "object",
            "properties": {"max_nodes": {**INTEGER, "default": 1500, "minimum": 1, "maximum": 5000}},
        },
        "annotations": READ_ONLY,
    },
    "get_object_details": {
        "fn": get_object_details,
        "description": "Rich details for named objects: transforms, evaluated bounds, mesh stats, UVs, vertex groups, shape keys, modifiers, materials, armature/camera/light data and custom properties.",
        "inputSchema": {
            "type": "object",
            "properties": {"object_names": STRING_LIST},
            "required": ["object_names"],
        },
        "annotations": READ_ONLY,
    },
    "list_scene_meshes": {
        "fn": list_scene_meshes,
        "description": "List mesh objects with stable names, dimensions, face counts and selection state. Use before mesh jobs such as retopology, rigging or texturing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name_glob": {**TEXT, "default": "*"},
                "limit": {**INTEGER, "default": 50, "minimum": 1, "maximum": 200},
            },
        },
        "annotations": READ_ONLY,
    },
}

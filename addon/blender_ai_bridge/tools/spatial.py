# SPDX-License-Identifier: GPL-3.0-or-later
"""World-space AABB and constraint inspection for a set of objects."""

from __future__ import annotations

import math

import bpy
from mathutils import Euler, Matrix, Vector

from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

MAX_OBJECTS = 80
MAX_PAIRS = 1000


def _find_objects(identifiers):
    result = []
    missing = []
    for identifier in identifiers:
        obj = bpy.context.scene.objects.get(str(identifier))
        if obj is None:
            try:
                uid = int(identifier)
            except (TypeError, ValueError):
                uid = None
            obj = next((item for item in bpy.context.scene.objects if uid is not None and getattr(item, "session_uid", None) == uid), None)
        if obj is None:
            missing.append(str(identifier))
        elif obj not in result:
            result.append(obj)
    return result, missing


def _bounds(obj, depsgraph):
    try:
        evaluated = obj.evaluated_get(depsgraph)
        corners = [evaluated.matrix_world @ type(evaluated.location)(corner) for corner in evaluated.bound_box]
        low = [min(float(corner[index]) for corner in corners) for index in range(3)]
        high = [max(float(corner[index]) for corner in corners) for index in range(3)]
        return {"min": [round(v, 6) for v in low], "max": [round(v, 6) for v in high], "size": [round(high[i] - low[i], 6) for i in range(3)]}
    except Exception:
        return None


def _constraints(obj, scope_names):
    entries = []
    unresolved = []
    for constraint in getattr(obj, "constraints", []):
        target = getattr(constraint, "target", None)
        target_name = target.name if target else None
        if target_name and target_name not in scope_names:
            unresolved.append(target_name)
        entries.append(
            {
                "name": constraint.name,
                "type": constraint.type,
                "target": target_name,
                "subtarget": getattr(constraint, "subtarget", None) or None,
                "influence": round(float(getattr(constraint, "influence", 1.0)), 4),
                "mute": bool(getattr(constraint, "mute", False)),
            }
        )
    return entries, sorted(set(unresolved))


def _contains(outer, inner):
    return all(outer["min"][i] <= inner["min"][i] and outer["max"][i] >= inner["max"][i] for i in range(3))


def _pair(a, b, tolerance):
    boxes = [a["bounds"], b["bounds"]]
    if not boxes[0] or not boxes[1]:
        return None
    overlaps = [
        min(boxes[0]["max"][i], boxes[1]["max"][i]) - max(boxes[0]["min"][i], boxes[1]["min"][i])
        for i in range(3)
    ]
    gaps = [max(0.0, -value) for value in overlaps]
    distance = math.sqrt(sum(gap * gap for gap in gaps))
    if _contains(boxes[0], boxes[1]) or _contains(boxes[1], boxes[0]):
        relationship = "contains"
    elif all(value > 0 for value in overlaps):
        relationship = "overlap"
    elif distance <= tolerance:
        relationship = "touch"
    else:
        relationship = "separate"
    return {
        "a": a["name"],
        "b": b["name"],
        "relationship": relationship,
        "aabb_overlap": all(value > 0 for value in overlaps),
        "axis_overlap": [round(value, 6) for value in overlaps],
        "min_distance": round(distance, 6),
        "parent_child": a["name"] in (b.get("children") or []) or b["name"] in (a.get("children") or []),
    }


def inspect_spatial_constraints(object_ids=None, tolerance=0.0, max_pairs=200, ground_z=None):
    request_id = _request()
    identifiers = [str(item) for item in (object_ids or [])]
    if identifiers:
        objects, missing = _find_objects(identifiers)
        if missing:
            return _error("OBJECT_NOT_FOUND", "Some objects were not found", {"missing": missing}, request_id)
    else:
        objects = [obj for obj in bpy.context.scene.objects if obj.type in {"MESH", "CURVE", "SURFACE", "META", "FONT", "ARMATURE", "LATTICE", "EMPTY"}]
        missing = []
    objects = sorted(objects, key=lambda item: item.name)
    truncated_objects = len(objects) > MAX_OBJECTS
    objects = objects[:MAX_OBJECTS]
    tolerance = max(0.0, float(tolerance))
    limit = max(1, min(int(max_pairs), MAX_PAIRS))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    scope_names = {obj.name for obj in objects}
    entries = []
    for obj in objects:
        bounds = _bounds(obj, depsgraph)
        constraints, unresolved = _constraints(obj, scope_names)
        entries.append(
            {
                "name": obj.name,
                "type": obj.type,
                "parent": obj.parent.name if obj.parent else None,
                "children": sorted(child.name for child in obj.children),
                "bounds": bounds,
                "constraints": constraints,
                "unresolved_constraint_targets": unresolved,
            }
        )
    by_name = {entry["name"]: entry for entry in entries}
    pairs = []
    for index, first in enumerate(entries):
        for second in entries[index + 1:]:
            pair = _pair(first, second, tolerance)
            if pair is not None:
                pairs.append(pair)
    pairs.sort(key=lambda item: (item["min_distance"], item["a"], item["b"]))
    shown = pairs[:limit]
    relationships = {"overlap": 0, "touch": 0, "separate": 0, "contains": 0}
    for pair in pairs:
        relationships[pair["relationship"]] += 1
    below_ground = []
    if ground_z is not None:
        for entry in entries:
            if entry.get("bounds") and entry["bounds"]["min"][2] < float(ground_z):
                below_ground.append({"name": entry["name"], "min_z": entry["bounds"]["min"][2]})
    data = {
        "scope_count": len(entries),
        "scope_truncated": truncated_objects,
        "missing": missing,
        "tolerance": tolerance,
        "ground_z": float(ground_z) if ground_z is not None else None,
        "objects": entries,
        "pair_count": len(pairs),
        "relationship_counts": relationships,
        "pairs": shown,
        "pairs_truncated": len(pairs) > len(shown),
        "below_ground": below_ground,
        "scene_revision": _scene_revision(),
        "note": "World-space AABB relationships and declared constraints; not a mesh-exact collision or physical-fit verdict.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _merge_group_bounds(boxes):
    boxes = [box for box in boxes if box]
    if not boxes:
        return None
    low = [min(box["min"][i] for box in boxes) for i in range(3)]
    high = [max(box["max"][i] for box in boxes) for i in range(3)]
    return {"min": low, "max": high, "size": [round(high[i] - low[i], 6) for i in range(3)]}


def measure_groups(groups=None, tolerance=0.0, max_pairs=200):
    request_id = _request()
    groups = list(groups or [])
    if not groups:
        return _error("INVALID_INPUT", "groups must contain at least one group", {}, request_id)
    if len(groups) > 20:
        return _error("INVALID_INPUT", "At most 20 groups are supported", {"count": len(groups)}, request_id)
    tolerance = max(0.0, float(tolerance))
    limit = max(1, min(int(max_pairs), 200))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    entries = []
    missing = {}
    for group in groups:
        name = str(group.get("name") or "").strip()
        ids = group.get("object_ids") or []
        if not name:
            return _error("INVALID_INPUT", "Each group needs a name", {}, request_id)
        objects, absent = _find_objects([str(item) for item in ids])
        boxes = [_bounds(obj, depsgraph) for obj in objects]
        entry = {
            "name": name,
            "objects": [obj.name for obj in objects],
            "object_count": len(objects),
            "bounds": _merge_group_bounds(boxes),
            "missing": absent,
            "children": [],
        }
        entries.append(entry)
        if absent:
            missing[name] = absent
    pairs = []
    for index, first in enumerate(entries):
        for second in entries[index + 1:]:
            pair = _pair(first, second, tolerance)
            if pair is not None:
                pairs.append(pair)
    pairs.sort(key=lambda item: (item["min_distance"], item["a"], item["b"]))
    shown = pairs[:limit]
    relationships = {"overlap": 0, "touch": 0, "separate": 0, "contains": 0}
    for pair in pairs:
        relationships[pair["relationship"]] += 1
    data = {
        "groups": entries,
        "group_count": len(entries),
        "missing": missing,
        "tolerance": tolerance,
        "pair_count": len(pairs),
        "relationship_counts": relationships,
        "pairs": shown,
        "pairs_truncated": len(pairs) > len(shown),
        "note": "Group bounds are unions of world AABB object bounds; relationships are AABB-based, not mesh-exact.",
    }
    status = "partial" if missing else "complete"
    return _result(envelope(request_id, status, data, []))


def _arg_vector(value, label, request_id):
    try:
        vector = Vector([float(item) for item in (value or [])])
    except (TypeError, ValueError):
        return None, _error("INVALID_INPUT", f"{label} must contain three numbers", {label: value}, request_id)
    if len(vector) != 3:
        return None, _error("INVALID_INPUT", f"{label} must contain three numbers", {label: value}, request_id)
    return vector, None


def move_groups(groups=None, offset=None, expected_scene_revision="", rotation=None, scale=None, pivot=None):
    request_id = _request()
    groups = list(groups or [])
    if not groups:
        return _error("INVALID_INPUT", "groups must contain at least one group", {}, request_id)
    if len(groups) > 20:
        return _error("INVALID_INPUT", "At most 20 groups are supported", {"count": len(groups)}, request_id)
    if offset is None:
        delta = Vector((0.0, 0.0, 0.0))
    else:
        delta, error = _arg_vector(offset, "offset", request_id)
        if error:
            return error
    rotation_degrees = None
    rotation_matrix = Matrix.Identity(4)
    if rotation is not None:
        rotation_degrees, error = _arg_vector(rotation, "rotation", request_id)
        if error:
            return error
        rotation_matrix = Euler([math.radians(value) for value in rotation_degrees], "XYZ").to_matrix().to_4x4()
    scale_value = 1.0
    scale_matrix = Matrix.Identity(4)
    if scale is not None:
        if isinstance(scale, bool):
            return _error("INVALID_INPUT", "scale must be a positive number", {"scale": scale}, request_id)
        try:
            scale_value = float(scale)
        except (TypeError, ValueError):
            return _error("INVALID_INPUT", "scale must be a positive number", {"scale": scale}, request_id)
        if scale_value <= 0:
            return _error("INVALID_INPUT", "scale must be a positive number", {"scale": scale}, request_id)
        scale_matrix = Matrix.Scale(scale_value, 4)
    if delta.length < 1e-12 and rotation_degrees is None and abs(scale_value - 1.0) < 1e-12:
        return _error("INVALID_INPUT", "Provide a non-zero offset, rotation or scale", {}, request_id)
    current_revision = _scene_revision()
    if expected_scene_revision and expected_scene_revision != current_revision:
        return _error(
            "STALE_OBSERVATION",
            "The scene changed since the expected revision was issued",
            {"expected": expected_scene_revision, "actual": current_revision},
            request_id,
        )
    resolved = []
    missing = []
    for group in groups:
        name = str(group.get("name") or "").strip()
        if not name:
            return _error("INVALID_INPUT", "Each group needs a name", {}, request_id)
        objects, absent = _find_objects([str(item) for item in (group.get("object_ids") or [])])
        if absent:
            missing.append({"group": name, "objects": absent})
        resolved.append((name, objects))
    if missing:
        return _error("OBJECT_NOT_FOUND", "Some group objects were not found", {"missing": missing}, request_id)
    unique = {}
    for _name, objects in resolved:
        for obj in objects:
            unique[obj.name] = obj
    bpy.context.view_layer.update()
    if pivot is None or pivot == "median":
        pivot_vector = Vector((0.0, 0.0, 0.0))
        for obj in unique.values():
            pivot_vector += obj.matrix_world.translation
        pivot_vector /= max(1, len(unique))
    elif pivot == "cursor":
        pivot_vector = bpy.context.scene.cursor.location.copy()
    elif pivot == "origin":
        pivot_vector = Vector((0.0, 0.0, 0.0))
    elif isinstance(pivot, (list, tuple)):
        pivot_vector, error = _arg_vector(pivot, "pivot", request_id)
        if error:
            return error
    else:
        return _error("INVALID_INPUT", "pivot must be median, cursor, origin or [x, y, z]", {"pivot": pivot}, request_id)
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None
    undo_pushed = False
    try:
        bpy.ops.ed.undo_push(message="Transform groups")
        undo_pushed = True
    except Exception:
        pass

    def snapshot(obj):
        world = obj.matrix_world
        rotation_value = world.to_euler("XYZ")
        scale_components = world.to_scale()
        return {
            "matrix_basis": obj.matrix_basis.copy(),
            "location": [round(float(value), 6) for value in obj.location],
            "rotation_degrees": [round(math.degrees(float(value)), 6) for value in rotation_value],
            "scale": [round(float(value), 6) for value in scale_components],
            "world_translation": [round(float(value), 6) for value in world.translation],
        }

    before = {obj.name: snapshot(obj) for obj in unique.values()}
    parent_frames = {
        obj.name: (obj.parent.matrix_world @ obj.matrix_parent_inverse if obj.parent is not None else Matrix.Identity(4))
        for obj in unique.values()
    }
    delta_world = (
        Matrix.Translation(delta)
        @ Matrix.Translation(pivot_vector)
        @ rotation_matrix
        @ scale_matrix
        @ Matrix.Translation(-pivot_vector)
    )
    moved = {}
    sheared = []
    try:
        for obj in unique.values():
            old_basis = before[obj.name]["matrix_basis"]
            frame = parent_frames[obj.name]
            target = frame.inverted() @ delta_world @ frame @ old_basis
            obj.matrix_basis = target
            achieved = frame @ obj.matrix_basis
            expected = delta_world @ frame @ old_basis
            error_value = max(
                abs(achieved[row][column] - expected[row][column])
                for row in range(4)
                for column in range(4)
            )
            if error_value > 1e-5:
                sheared.append(obj.name)
            moved[obj.name] = True
        if sheared:
            raise ValueError("non-uniform parent scale would induce shear")
    except Exception as exc:
        for name, values in before.items():
            obj = bpy.data.objects.get(name)
            if obj is not None:
                obj.matrix_basis = values["matrix_basis"]
        return _error(
            "CAPABILITY_UNAVAILABLE",
            f"{type(exc).__name__}: {exc}",
            {"objects": sheared, "transformed_count": len(moved), "rolled_back": True},
            request_id,
        )
    bpy.context.view_layer.update()
    after = {obj.name: snapshot(obj) for obj in unique.values()}
    group_entries = []
    for name, objects in resolved:
        group_entries.append(
            {
                "name": name,
                "objects": [obj.name for obj in objects],
                "before": {
                    obj.name: {key: value for key, value in before[obj.name].items() if key != "matrix_basis"}
                    for obj in objects
                },
                "after": {
                    obj.name: {key: value for key, value in after[obj.name].items() if key != "matrix_basis"}
                    for obj in objects
                },
            }
        )
    data = {
        "groups": group_entries,
        "offset": [float(value) for value in delta],
        "rotation_degrees": [float(value) for value in rotation_degrees] if rotation_degrees is not None else None,
        "scale": scale_value,
        "pivot": [round(float(value), 6) for value in pivot_vector],
        "moved_count": len(moved),
        "transformed_count": len(moved),
        "constrained_objects": [
            obj.name
            for obj in unique.values()
            if getattr(obj, "constraints", None) or getattr(getattr(obj, "animation_data", None), "drivers", None)
        ],
        "undo_checkpoint": undo_pushed,
        "scene_revision_before": current_revision,
        "scene_revision_after": _scene_revision(),
        "selection_unchanged": selected_before == sorted(obj.name for obj in bpy.context.selected_objects),
        "active_unchanged": active_before == (bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None),
        "saved": False,
        "note": (
            "Authored transform delta around a world-space pivot (XYZ Euler degrees, uniform scale, then offset). "
            "Non-uniform parent scale that would require shear is refused and rolled back. Constraints/drivers may "
            "override the evaluated result. The file is not saved and selection is not changed."
        ),
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_spatial_constraints": {
        "fn": inspect_spatial_constraints,
        "description": "Inspect world-space AABB relationships (overlap/touch/separate/contains) for objects in scope, parent-child flags, constraint targets and optional below-ground objects. Read-only; AABB-based, not mesh-exact collision.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "tolerance": {"type": "number", "minimum": 0, "maximum": 1000, "default": 0.0},
                "max_pairs": {"type": "integer", "minimum": 1, "maximum": MAX_PAIRS, "default": 200},
                "ground_z": {"type": ["number", "null"], "default": None},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "measure_groups": {
        "fn": measure_groups,
        "description": "Measure named object groups: union world AABB bounds, member/missing objects and group-to-group AABB relationships. Read-only; AABB-based, not mesh-exact.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "groups": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "object_ids": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["name", "object_ids"],
                        "additionalProperties": False,
                    },
                },
                "tolerance": {"type": "number", "minimum": 0, "maximum": 1000, "default": 0.0},
                "max_pairs": {"type": "integer", "minimum": 1, "maximum": 200, "default": 200},
            },
            "required": ["groups"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "move_groups": {
        "fn": move_groups,
        "description": "Transform named object groups in world space: XYZ Euler rotation (degrees), uniform scale and/or offset around a pivot (median, cursor, origin or [x,y,z]). Refuses stale revisions and non-uniform-parent shear (rolled back), pushes undo when possible, preserves selection/active and never saves the file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "groups": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "object_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        },
                        "required": ["name", "object_ids"],
                        "additionalProperties": False,
                    },
                },
                "offset": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "default": [0, 0, 0]},
                "rotation": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                "scale": {"type": "number", "minimum": 0.000001, "maximum": 1000000, "default": 1},
                "pivot": {
                    "type": ["string", "array"],
                    "items": {"type": "number"},
                    "minItems": 3,
                    "maxItems": 3,
                    "default": "median",
                },
                "expected_scene_revision": {"type": "string", "default": ""},
            },
            "required": ["groups"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
}

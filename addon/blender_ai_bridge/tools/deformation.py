# SPDX-License-Identifier: GPL-3.0-or-later
"""Measured rest-vs-pose deformation evidence for an armature."""

from __future__ import annotations

import math

import bpy

from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_OBJECTS = 20
MOVE_EPSILON = 1e-7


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


def _deformed_meshes(rig, object_ids):
    if object_ids:
        objects = []
        missing = []
        for identifier in object_ids:
            obj = _find_object(identifier)
            if obj is None:
                missing.append(str(identifier))
            elif obj.type != "MESH":
                missing.append(f"{identifier} ({obj.type})")
            else:
                objects.append(obj)
        return objects, missing
    objects = []
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        uses_modifier = any(
            modifier.type == "ARMATURE" and getattr(modifier, "object", None) == rig
            for modifier in getattr(obj, "modifiers", [])
        )
        if uses_modifier or obj.parent == rig:
            objects.append(obj)
    return objects, []


def _positions(obj, depsgraph):
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        matrix = evaluated.matrix_world
        return [matrix @ vertex.co for vertex in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()


def _mesh_delta(obj, rest, posed):
    if len(rest) != len(posed):
        return {
            "object": obj.name,
            "topology_match": False,
            "rest_vertices": len(rest),
            "posed_vertices": len(posed),
            "vertex_count": min(len(rest), len(posed)),
            "max_displacement": None,
            "mean_displacement": None,
            "moved_vertices": None,
            "moved_sample": [],
            "bounds": None,
        }
    distances = [(posed[index] - rest[index]).length for index in range(len(rest))]
    moved = [index for index, distance in enumerate(distances) if distance > MOVE_EPSILON]
    maximum = max(distances) if distances else 0.0
    mean = sum(distances) / len(distances) if distances else 0.0
    rms = math.sqrt(sum(distance * distance for distance in distances) / len(distances)) if distances else 0.0
    sample = sorted(moved, key=lambda index: distances[index], reverse=True)[:20]
    return {
        "object": obj.name,
        "topology_match": True,
        "rest_vertices": len(rest),
        "posed_vertices": len(posed),
        "vertex_count": len(rest),
        "max_displacement": round(float(maximum), 9),
        "mean_displacement": round(float(mean), 9),
        "rms_displacement": round(float(rms), 9),
        "moved_vertices": len(moved),
        "moved_sample": [
            {"vertex": index, "displacement": round(float(distances[index]), 9)}
            for index in sample
        ],
        "bounds": {
            "rest_min": [round(float(min(vertex[i] for vertex in rest)), 6) for i in range(3)],
            "rest_max": [round(float(max(vertex[i] for vertex in rest)), 6) for i in range(3)],
            "posed_min": [round(float(min(vertex[i] for vertex in posed)), 6) for i in range(3)],
            "posed_max": [round(float(max(vertex[i] for vertex in posed)), 6) for i in range(3)],
        }
        if rest and posed
        else None,
    }


def _region_delta(obj, rest, posed, vertex_group, min_weight):
    """Displacement of the vertices whose ``vertex_group`` weight exceeds ``min_weight``."""
    group = obj.vertex_groups.get(vertex_group)
    if group is None:
        return {"vertex_group": vertex_group, "missing_group": True}
    if len(rest) != len(posed) or len(rest) != len(obj.data.vertices):
        return {"vertex_group": vertex_group, "topology_match": False}
    gi = group.index
    members = [
        vertex.index for vertex in obj.data.vertices
        if any(element.group == gi and element.weight > min_weight for element in vertex.groups)
    ]
    distances = {index: (posed[index] - rest[index]).length for index in members}
    top = sorted(members, key=lambda index: distances[index], reverse=True)[:10]
    return {
        "vertex_group": vertex_group,
        "min_weight": min_weight,
        "vertices": len(members),
        "max_displacement": round(float(max(distances.values())), 9) if members else None,
        "mean_displacement": round(float(sum(distances.values()) / len(members)), 9) if members else None,
        "top": [{"vertex": index, "displacement": round(float(distances[index]), 9)} for index in top],
    }


def inspect_deformation(rig_id, object_ids=None, frame=None, vertex_group="", min_weight=0.01):
    request_id = _request()
    rig = _find_object(rig_id)
    if rig is None:
        return _error("RIG_NOT_FOUND", f"Rig '{rig_id}' not found", {}, request_id)
    if rig.type != "ARMATURE" or rig.data is None:
        return _error("RIG_NOT_FOUND", f"'{rig.name}' is {rig.type}, not an armature", {}, request_id)
    objects, missing = _deformed_meshes(rig, object_ids or [])
    if missing:
        return _error("OBJECT_NOT_FOUND", "Some mesh objects were not found", {"missing": missing}, request_id)
    objects = sorted(objects, key=lambda obj: obj.name)[:MAX_OBJECTS]
    scene = bpy.context.scene
    original_frame = scene.frame_current
    original_pose_position = rig.data.pose_position
    changed_frame = frame is not None and int(frame) != original_frame
    try:
        if changed_frame:
            scene.frame_set(int(frame))
        rig.data.pose_position = "REST"
        bpy.context.view_layer.update()
        rest = {obj.name: _positions(obj, bpy.context.evaluated_depsgraph_get()) for obj in objects}
        rig.data.pose_position = "POSE"
        bpy.context.view_layer.update()
        posed = {obj.name: _positions(obj, bpy.context.evaluated_depsgraph_get()) for obj in objects}
        meshes = [_mesh_delta(obj, rest[obj.name], posed[obj.name]) for obj in objects]
        if vertex_group:
            for item, obj in zip(meshes, objects):
                item["region"] = _region_delta(obj, rest[obj.name], posed[obj.name], vertex_group, float(min_weight))
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"rig": rig.name}, request_id)
    finally:
        restored = True
        try:
            rig.data.pose_position = original_pose_position
            if changed_frame:
                scene.frame_set(original_frame)
            bpy.context.view_layer.update()
        except Exception:
            restored = False
        if not restored:
            return _error(
                "STATE_RESTORE_FAILED",
                "Could not restore pose_position/frame after deformation inspection",
                {"rig": rig.name, "frame": original_frame, "pose_position": original_pose_position},
                request_id,
            )
    moved_meshes = [item for item in meshes if item.get("max_displacement") and item["max_displacement"] > MOVE_EPSILON]
    data = {
        "rig": rig.name,
        "frame": int(frame) if frame is not None else original_frame,
        "pose_position": original_pose_position,
        "mesh_count": len(meshes),
        "moved_mesh_count": len(moved_meshes),
        "total_moved_vertices": sum(item.get("moved_vertices") or 0 for item in meshes),
        "meshes": meshes,
        "epsilon": MOVE_EPSILON,
        "note": "World-space evaluated-vertex comparison between pose_position REST and POSE; frame and pose_position are restored. Not a weight-quality or artistic verdict.",
    }
    status = "partial" if any(not item.get("topology_match") for item in meshes) else "complete"
    return _result(envelope(request_id, status, data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_deformation": {
        "fn": inspect_deformation,
        "description": "Measure rest-vs-pose evaluated mesh deformation for an armature: per-mesh max/mean/RMS displacement, moved vertices and moved sample. Optional frame; optional vertex_group (+min_weight) adds max/mean/top displacement of that region. Restores frame and pose_position. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rig_id": {"type": ["string", "integer"]},
                "object_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "frame": {"type": ["integer", "null"], "minimum": 0},
                "vertex_group": {"type": "string", "default": ""},
                "min_weight": {"type": "number", "minimum": 0, "default": 0.01},
            },
            "required": ["rig_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

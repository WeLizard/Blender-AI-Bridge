# SPDX-License-Identifier: GPL-3.0-or-later
"""Measured geometry relationships between evaluated meshes."""

from __future__ import annotations

import bpy
from mathutils.bvhtree import BVHTree

from .errors import ToolError

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


class _Mesh:
    __slots__ = ("name", "verts", "bvh", "low", "high")

    def __init__(self, name, verts, bvh, low, high):
        self.name = name
        self.verts = verts
        self.bvh = bvh
        self.low = low
        self.high = high


def _eval_mesh(obj, depsgraph):
    if obj.type != "MESH":
        raise ToolError(f"'{obj.name}' is {obj.type}, not a mesh")
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        if not mesh.polygons:
            raise ToolError(f"'{obj.name}' has no faces")
        verts = [evaluated.matrix_world @ vertex.co for vertex in mesh.vertices]
        polygons = [tuple(polygon.vertices) for polygon in mesh.polygons]
        low = [min(vertex[i] for vertex in verts) for i in range(3)]
        high = [max(vertex[i] for vertex in verts) for i in range(3)]
        bvh = BVHTree.FromPolygons(verts, polygons, all_triangles=False, epsilon=0.0)
        return _Mesh(obj.name, verts, bvh, low, high)
    finally:
        evaluated.to_mesh_clear()


def _min_distance(source, target):
    if not source.verts or not target.verts:
        return None
    best = None
    stride = max(1, len(source.verts) // 2000)
    for vertex in source.verts[::stride]:
        hit = target.bvh.find_nearest(vertex)
        if hit is not None and hit[3] is not None:
            best = hit[3] if best is None else min(best, hit[3])
    stride = max(1, len(target.verts) // 2000)
    for vertex in target.verts[::stride]:
        hit = source.bvh.find_nearest(vertex)
        if hit is not None and hit[3] is not None:
            best = hit[3] if best is None else min(best, hit[3])
    return best


def _pair(a, b, relationship, tolerance, distance_m):
    overlap_pairs = len(a.bvh.overlap(b.bvh))
    distance = 0.0 if overlap_pairs else _min_distance(a, b)
    box_overlap = all(
        min(a.high[i], b.high[i]) - max(a.low[i], b.low[i]) > 0 for i in range(3)
    )
    footprint = (
        min(a.high[0], b.high[0]) - max(a.low[0], b.low[0]) > 0
        and min(a.high[1], b.high[1]) - max(a.low[1], b.low[1]) > 0
    )
    gap = a.low[2] - b.high[2]
    result = {
        "relationship": relationship,
        "passes": False,
        "overlap_pairs": overlap_pairs,
        "min_distance_m": None if distance is None else round(float(distance), 6),
        "tolerance_m": tolerance,
        "bbox_overlap": bool(box_overlap),
        "footprint_overlap": bool(footprint),
        "gap_m": round(float(gap), 6),
        "penetration_m": round(float(max(0.0, -gap)), 6),
    }
    if relationship == "clearance":
        required = distance_m if distance_m is not None else 0.01
        result["required_clearance_m"] = required
        result["passes"] = distance is not None and distance >= required - tolerance
        result["note"] = "Minimum sampled surface distance; overlaps report zero."
    elif relationship == "rests_on":
        result["passes"] = footprint and abs(gap) <= tolerance
        result["note"] = "Compares source lowest Z with target highest Z over a shared XY footprint."
    elif relationship in {"contact", "surface"}:
        result["passes"] = overlap_pairs > 0 or (distance is not None and distance <= tolerance)
        result["note"] = "Contact means touching within tolerance or actual surface overlap."
    else:
        raise ToolError(f"Unknown relationship '{relationship}'")
    return result


def inspect_geometry(checks):
    if not isinstance(checks, list) or not checks:
        raise ToolError("checks must be a non-empty list")
    if len(checks) > 16:
        raise ToolError("At most 16 checks per call")
    scene = bpy.context.scene
    depsgraph = bpy.context.evaluated_depsgraph_get()
    cache = {}
    results = []

    def mesh_for(name):
        if name in cache:
            return cache[name]
        obj = scene.objects.get(name)
        if obj is None:
            raise ToolError(f"Object '{name}' not found in the scene")
        cache[name] = _eval_mesh(obj, depsgraph)
        return cache[name]

    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            raise ToolError(f"Check {index} must be an object")
        source_name = check.get("source")
        target_name = check.get("target")
        relationship = check.get("relationship")
        if not source_name or not target_name or not relationship:
            raise ToolError(f"Check {index} needs source, target and relationship")
        tolerance = float(check.get("tolerance_m", 0.005))
        if tolerance <= 0 or tolerance > 0.05:
            raise ToolError("tolerance_m must be in (0, 0.05]")
        distance_m = check.get("distance_m")
        try:
            source = mesh_for(source_name)
            target = mesh_for(target_name)
            result = _pair(source, target, relationship, tolerance, distance_m)
            result.update({"id": check.get("id", f"check_{index}"), "source": source_name, "target": target_name})
            results.append(result)
        except ToolError as exc:
            results.append(
                {
                    "id": check.get("id", f"check_{index}"),
                    "source": source_name,
                    "target": target_name,
                    "relationship": relationship,
                    "passes": False,
                    "error": str(exc),
                }
            )
    failed = [item for item in results if not item.get("passes")]
    return {
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "checks": results,
    }


CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "source": {"type": "string"},
        "target": {"type": "string"},
        "relationship": {"type": "string", "enum": ["rests_on", "contact", "surface", "clearance"]},
        "tolerance_m": {"type": "number", "default": 0.005, "minimum": 0.0001, "maximum": 0.05},
        "distance_m": {"type": "number", "default": 0.01, "minimum": 0.0001, "maximum": 10},
    },
    "required": ["source", "target", "relationship"],
}

TOOLS = {
    "inspect_geometry": {
        "fn": inspect_geometry,
        "description": (
            "Measure relationships between evaluated meshes: rests_on compares the source's lowest Z with the "
            "target's highest Z over a shared footprint, contact/surface accept overlap or distance within tolerance, "
            "clearance requires a minimum sampled distance. Changes nothing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"checks": {"type": "array", "items": CHECK_SCHEMA, "minItems": 1, "maxItems": 16}},
            "required": ["checks"],
        },
        "annotations": READ_ONLY,
    },
}

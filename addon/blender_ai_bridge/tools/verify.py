# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic measured-vs-expected verdicts: pixels guess, numbers prove.

Extension tool (outside the frozen Agent Eyes contract). Read-only; evaluates the
depsgraph for geometry and reads RAW vertex groups for weight validation, because
Blender auto-normalizes weights at evaluation time and hides export defects.
"""

from __future__ import annotations

import bmesh
import bpy

from .errors import ToolError
from . import render as R

KINDS = ("dimensions", "location", "volume", "closed", "manifold", "counts", "weights_gltf")
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
MAX_CHECKS = 64
DEFAULT_MAX_JOINTS = 4
DEFAULT_SUM_TOLERANCE = 1e-3


def _object(name):
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ToolError(f"OBJECT_NOT_FOUND: {name}")
    return obj


def _evaluated_mesh(obj, depsgraph):
    return obj.evaluated_get(depsgraph).to_mesh()


def _world_bounds(obj, mesh):
    matrix = obj.matrix_world
    xs, ys, zs = [], [], []
    for vertex in mesh.vertices:
        co = matrix @ vertex.co
        xs.append(co.x)
        ys.append(co.y)
        zs.append(co.z)
    return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]


def _topology(mesh):
    bm = bmesh.new()
    bm.from_mesh(mesh)
    boundary = sum(1 for edge in bm.edges if len(edge.link_faces) == 1)
    non_manifold = sum(1 for edge in bm.edges if len(edge.link_faces) not in (1, 2))
    volume = bm.calc_volume(signed=True)
    bm.free()
    return boundary, non_manifold, volume


def _vector_pass(measured, expected, tolerance):
    if len(expected) != 3:
        raise ToolError("EXPECTED_VECTOR3: expected must be [x, y, z]")
    deviation = max(abs(a - b) for a, b in zip(measured, expected))
    return deviation <= tolerance, {"max_deviation": deviation}


def _check(check, depsgraph):
    kind = check.get("kind")
    if kind not in KINDS:
        raise ToolError(f"UNKNOWN_CHECK_KIND: {kind!r} (allowed: {', '.join(KINDS)})")
    obj = _object(check["object"])
    tolerance = float(check.get("tolerance", 1e-4))
    expected = check.get("expected")
    result = {"kind": kind, "object": obj.name, "expected": expected, "tolerance": tolerance}

    if kind == "location":
        measured = list(obj.matrix_world.translation)
        passed, detail = _vector_pass(measured, expected, tolerance)
    elif kind == "weights_gltf":
        limits = expected or {}
        max_joints = int(limits.get("max_joints", DEFAULT_MAX_JOINTS))
        sum_tolerance = float(limits.get("sum_tolerance", DEFAULT_SUM_TOLERANCE))
        joints = 0
        deviation = 0.0
        weighted = 0
        for vertex in obj.data.vertices:
            groups = vertex.groups
            if not groups:
                continue
            weighted += 1
            joints = max(joints, len(groups))
            deviation = max(deviation, abs(sum(element.weight for element in groups) - 1.0))
        measured = {
            "max_joints": joints,
            "max_sum_deviation": deviation,
            "weighted_verts": weighted,
            "unreferenced_verts": len(obj.data.vertices) - weighted,
        }
        passed = joints <= max_joints and deviation <= sum_tolerance
        detail = {"max_joints_allowed": max_joints, "sum_tolerance": sum_tolerance}
        result["tolerance"] = sum_tolerance
    else:
        if obj.type != "MESH":
            raise ToolError(f"NOT_A_MESH: {obj.name} is {obj.type}")
        mesh = _evaluated_mesh(obj, depsgraph)
        try:
            if kind == "dimensions":
                low, high = _world_bounds(obj, mesh)
                measured = [high[i] - low[i] for i in range(3)]
                passed, detail = _vector_pass(measured, expected, tolerance)
            elif kind == "counts":
                measured = {
                    "verts": len(mesh.vertices),
                    "edges": len(mesh.edges),
                    "polys": len(mesh.polygons),
                    "tris": sum(len(poly.vertices) - 2 for poly in mesh.polygons),
                }
                if not isinstance(expected, dict) or not expected:
                    raise ToolError("EXPECTED_COUNTS: expected must be a non-empty dict of counts")
                passed = all(measured.get(key) == value for key, value in expected.items())
                detail = {}
            else:
                boundary, non_manifold, volume = _topology(mesh)
                if kind == "volume":
                    measured = abs(volume)
                    passed = abs(measured - float(expected)) <= tolerance
                    detail = {"signed_volume": volume, "closed": boundary == 0 and non_manifold == 0}
                elif kind == "closed":
                    measured = boundary == 0 and non_manifold == 0
                    passed = measured == bool(expected)
                    detail = {"boundary_edges": boundary, "non_manifold_edges": non_manifold}
                else:
                    measured = {"non_manifold_edges": non_manifold, "boundary_edges": boundary}
                    passed = non_manifold <= int(expected)
                    detail = {}
        finally:
            obj.evaluated_get(depsgraph).to_mesh_clear()
    result.update({"measured": measured, "passed": bool(passed), "detail": detail})
    return result


def verify_geometry(checks):
    if not isinstance(checks, list) or not checks:
        raise ToolError("CHECKS_REQUIRED: provide a non-empty list of checks")
    if len(checks) > MAX_CHECKS:
        raise ToolError(f"TOO_MANY_CHECKS: limit {MAX_CHECKS}")
    depsgraph = bpy.context.evaluated_depsgraph_get()
    results = [_check(check, depsgraph) for check in checks]
    return {
        "results": results,
        "passed": all(item["passed"] for item in results),
        "scene_revision": R._scene_revision(),
    }


TOOLS = {
    "verify_geometry": {
        "fn": verify_geometry,
        "description": (
            "Deterministic measured-vs-expected verdicts on the evaluated scene: dimensions, location, "
            "volume (+closed), closed, manifold edge counts, evaluated vert/edge/poly/tri counts, and "
            "weights_gltf (RAW vertex-group joint count and sum deviation vs glTF limits, before "
            "Blender's auto-normalization hides defects). Each check returns measured, expected, "
            "tolerance and passed; overall passed is the conjunction. Read-only, no lease needed. "
            "Use instead of judging scale/topology/weights from pixels."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "checks": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_CHECKS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": list(KINDS)},
                            "object": {"type": "string"},
                            "expected": {},
                            "tolerance": {"type": "number", "minimum": 0, "default": 1e-4},
                        },
                        "required": ["kind", "object"],
                    },
                },
            },
            "required": ["checks"],
        },
        "annotations": READ_ONLY,
    },
}
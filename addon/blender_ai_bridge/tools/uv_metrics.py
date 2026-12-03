# SPDX-License-Identifier: GPL-3.0-or-later
"""Exact UV triangle overlap and texel-density metrics.

Overlap is computed by clipping UV triangles from different polygons; there is no
grid sampling. Work is bounded by triangle/pair budgets and reports truncation.
"""

from __future__ import annotations

import math

import bpy

from .contract import _error, _request, _result
from .mesh_inspect import _authored_uv_edit_mode_error
from .vision_contract import envelope

MAX_TRIANGLES = 6000
MAX_PAIR_CHECKS = 500000
MAX_REPORTED_PAIRS = 50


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


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _signed_area(points):
    total = 0.0
    for index in range(len(points)):
        a = points[index]
        b = points[(index + 1) % len(points)]
        total += a[0] * b[1] - b[0] * a[1]
    return total / 2.0


def _area(points):
    if len(points) < 3:
        return 0.0
    total = 0.0
    for index in range(1, len(points) - 1):
        total += _cross(points[0], points[index], points[index + 1])
    return abs(total) / 2.0


def _intersection(a, b, p, q):
    a1 = b[1] - a[1]
    b1 = a[0] - b[0]
    c1 = a1 * a[0] + b1 * a[1]
    a2 = q[1] - p[1]
    b2 = p[0] - q[0]
    c2 = a2 * p[0] + b2 * p[1]
    determinant = a1 * b2 - a2 * b1
    if abs(determinant) < 1e-14:
        return b
    return ((b2 * c1 - b1 * c2) / determinant, (a1 * c2 - a2 * c1) / determinant)


def _clip(subject, clip):
    if _area(clip) <= 1e-14:
        return []
    if _signed_area(clip) < 0:
        clip = [clip[0], clip[2], clip[1]]
    polygon = list(subject)
    for index in range(3):
        if not polygon:
            break
        p = clip[index]
        q = clip[(index + 1) % 3]
        output = []
        for current in range(len(polygon)):
            a = polygon[current]
            b = polygon[(current + 1) % len(polygon)]
            inside_a = _cross(p, q, a) >= -1e-12
            inside_b = _cross(p, q, b) >= -1e-12
            if inside_a:
                output.append(a)
            if inside_a != inside_b:
                output.append(_intersection(a, b, p, q))
        polygon = output
    return polygon


def _triangle_areas(uv, world):
    a, b, c = world
    return _area(uv), ((b - a).cross(c - a)).length / 2.0


def _triangles(mesh, layer, matrix_world):
    triangles = []
    for polygon in mesh.polygons:
        loops = list(polygon.loop_indices)
        if len(loops) < 3:
            continue
        uv = []
        world = []
        for loop_index in loops:
            value = layer.data[loop_index].uv
            uv.append((float(value.x), float(value.y)))
            world.append(matrix_world @ mesh.vertices[mesh.loops[loop_index].vertex_index].co)
        for index in range(1, len(loops) - 1):
            tri_uv = (uv[0], uv[index], uv[index + 1])
            uv_area, world_area = _triangle_areas(tri_uv, (world[0], world[index], world[index + 1]))
            triangles.append(
                {
                    "polygon": polygon.index,
                    "uv": tri_uv,
                    "uv_area": uv_area,
                    "world_area": world_area,
                    "bbox": (
                        min(point[0] for point in tri_uv),
                        min(point[1] for point in tri_uv),
                        max(point[0] for point in tri_uv),
                        max(point[1] for point in tri_uv),
                    ),
                }
            )
    return triangles


def _boxes_overlap(first, second):
    return not (
        first[2] <= second[0] + 1e-12
        or second[2] <= first[0] + 1e-12
        or first[3] <= second[1] + 1e-12
        or second[3] <= first[1] + 1e-12
    )


def _authored_uv_source(object_id, uv_set, request_id):
    obj = _find_object(object_id)
    if obj is None:
        return None, _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    if obj.type != "MESH" or obj.data is None:
        return None, _error("OBJECT_NOT_FOUND", f"'{obj.name}' is {obj.type}, not a mesh", {}, request_id)
    mesh = obj.data
    mode_error = _authored_uv_edit_mode_error(obj, mesh, request_id)
    if mode_error is not None:
        return None, mode_error
    layer = mesh.uv_layers.get(uv_set) if uv_set else mesh.uv_layers.active
    if layer is None:
        return None, _error(
            "UV_UNAVAILABLE",
            f"UV layer '{uv_set}' is unavailable" if uv_set else "The mesh has no active UV layer",
            {"available": [item.name for item in mesh.uv_layers]},
            request_id,
        )
    if not mesh.polygons:
        return None, _error("CAPABILITY_UNAVAILABLE", "The mesh has no polygons", {}, request_id)
    return (obj, mesh, layer), None


def inspect_uv_metrics(object_id, uv_set="", texel_resolution=1024, max_pairs=100):
    request_id = _request()
    source, failure = _authored_uv_source(object_id, uv_set, request_id)
    if failure is not None:
        return failure
    obj, mesh, layer = source
    try:
        texel_resolution = max(1, min(int(texel_resolution), 16384))
        max_pairs = max(1, min(int(max_pairs), 500))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "texel_resolution and max_pairs must be integers", {}, request_id)
    obj.data.calc_loop_triangles()
    triangles = _triangles(mesh, layer, obj.matrix_world)
    truncated = len(triangles) > MAX_TRIANGLES
    triangles = triangles[:MAX_TRIANGLES]
    total_uv = sum(item["uv_area"] for item in triangles)
    total_world = sum(item["world_area"] for item in triangles)
    overlap_area = 0.0
    pair_area = {}
    checks = 0
    for first in range(len(triangles)):
        for second in range(first + 1, len(triangles)):
            if triangles[first]["polygon"] == triangles[second]["polygon"]:
                continue
            if not _boxes_overlap(triangles[first]["bbox"], triangles[second]["bbox"]):
                continue
            checks += 1
            if checks > MAX_PAIR_CHECKS:
                truncated = True
                break
            clipped = _clip(triangles[first]["uv"], triangles[second]["uv"])
            area = _area(clipped)
            if area <= 1e-10:
                continue
            overlap_area += area
            pair = tuple(sorted((triangles[first]["polygon"], triangles[second]["polygon"])))
            pair_area[pair] = pair_area.get(pair, 0.0) + area
        if checks > MAX_PAIR_CHECKS:
            break
    union_area = max(0.0, total_uv - overlap_area)
    density = math.sqrt(total_uv / total_world) * texel_resolution if total_world > 0 else None
    pairs = sorted(pair_area.items(), key=lambda item: (-item[1], item[0]))
    data = {
        "object": obj.name,
        "mesh": mesh.name,
        "uv_layer": layer.name,
        "uv_layers": [item.name for item in mesh.uv_layers],
        "polygon_count": len(mesh.polygons),
        "triangle_count": len(triangles),
        "texel_resolution": texel_resolution,
        "uv_area": round(total_uv, 10),
        "world_area": round(total_world, 10),
        "texel_density": round(density, 6) if density is not None else None,
        "texels_per_unit": round(density, 6) if density is not None else None,
        "overlap_area": round(overlap_area, 10),
        "overlap_fraction_of_total": round(overlap_area / total_uv, 8) if total_uv else 0.0,
        "overlap_fraction_of_union": round(overlap_area / union_area, 8) if union_area else None,
        "union_area": round(union_area, 10),
        "overlapping_polygon_pairs": len(pairs),
        "pair_checks": checks,
        "pairs": [
            {"a": pair[0], "b": pair[1], "area": round(area, 10)}
            for pair, area in pairs[:max_pairs]
        ],
        "pairs_truncated": len(pairs) > max_pairs,
        "method": "exact_uv_triangle_clipping",
        "truncated": truncated,
        "budget": {"max_triangles": MAX_TRIANGLES, "max_pair_checks": MAX_PAIR_CHECKS},
        "note": "Exact triangle clipping within the work budget; texel density uses sqrt(UV area / world area) * texel_resolution. Self-overlap within one polygon is not counted.",
    }
    return _result(envelope(request_id, "partial" if truncated else "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_uv_metrics": {
        "fn": inspect_uv_metrics,
        "description": "Measure exact UV triangle overlap (clipping, not grid sampling), UV/world area and texel density for one UV layer. Bounded by triangle/pair budgets; read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "uv_set": {"type": "string", "default": ""},
                "texel_resolution": {"type": "integer", "minimum": 1, "maximum": 16384, "default": 1024},
                "max_pairs": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

# SPDX-License-Identifier: GPL-3.0-or-later
"""Approximate UV overlap analysis by bounded UV-space raster sampling.

This is an area/impact estimate, not exact polygon intersection. It samples cell
centres on a resolution grid and counts distinct polygons covering each cell.
"""

from __future__ import annotations

import math

import bpy

from .contract import _error, _request, _result
from .errors import ToolError
from .mesh_inspect import _authored_uv_edit_mode_error
from .vision_contract import envelope

MAX_RESOLUTION = 512
DEFAULT_RESOLUTION = 256
MAX_PAIRS = 500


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


def _mesh(identifier):
    obj = _find_object(identifier)
    if obj is None:
        raise ToolError(f"Object '{identifier}' not found in the active scene")
    if obj.type != "MESH" or obj.data is None:
        raise ToolError(f"'{obj.name}' is {obj.type}, not a mesh")
    return obj, obj.data


def _uv_at(layer, loop_index):
    if loop_index >= len(layer.data):
        return None
    uv = layer.data[loop_index].uv
    return (float(uv.x), float(uv.y))


def _inside(point, a, b, c, epsilon=1e-12):
    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    d1 = cross(a, b, point)
    d2 = cross(b, c, point)
    d3 = cross(c, a, point)
    has_negative = d1 < -epsilon or d2 < -epsilon or d3 < -epsilon
    has_positive = d1 > epsilon or d2 > epsilon or d3 > epsilon
    return not (has_negative and has_positive)


def _cells_for_triangle(triangle, bounds, resolution):
    low_u, low_v, high_u, high_v = bounds
    span_u = high_u - low_u
    span_v = high_v - low_v
    if span_u <= 0 or span_v <= 0:
        return
    cell_u = span_u / resolution
    cell_v = span_v / resolution
    min_x = max(0, int(math.floor((min(point[0] for point in triangle) - low_u) / cell_u)))
    max_x = min(resolution - 1, int(math.floor((max(point[0] for point in triangle) - low_u) / cell_u)))
    min_y = max(0, int(math.floor((min(point[1] for point in triangle) - low_v) / cell_v)))
    max_y = min(resolution - 1, int(math.floor((max(point[1] for point in triangle) - low_v) / cell_v)))
    for y in range(min_y, max_y + 1):
        v = low_v + (y + 0.5) * cell_v
        for x in range(min_x, max_x + 1):
            u = low_u + (x + 0.5) * cell_u
            if _inside((u, v), triangle[0], triangle[1], triangle[2]):
                yield x, y


def inspect_uv_overlap(object_id, uv_set="", resolution=DEFAULT_RESOLUTION, max_pairs=MAX_PAIRS):
    request_id = _request()
    try:
        obj, mesh = _mesh(object_id)
        mode_error = _authored_uv_edit_mode_error(obj, mesh, request_id)
        if mode_error is not None:
            return mode_error
        layer = mesh.uv_layers.get(uv_set) if uv_set else mesh.uv_layers.active
        if layer is None:
            return _error(
                "UV_UNAVAILABLE",
                f"UV layer '{uv_set}' is unavailable" if uv_set else "The mesh has no active UV layer",
                {"available": [item.name for item in mesh.uv_layers]},
                request_id,
            )
        if not mesh.polygons:
            return _error("CAPABILITY_UNAVAILABLE", "The mesh has no polygons", {}, request_id)
    except ToolError as exc:
        return _error("OBJECT_NOT_FOUND", str(exc), {}, request_id)

    resolution = max(32, min(int(resolution), MAX_RESOLUTION))
    max_pairs = max(1, min(int(max_pairs), MAX_PAIRS))
    uvs = []
    for loop in mesh.loops:
        uv = _uv_at(layer, loop.index)
        if uv is None:
            return _error("UV_UNAVAILABLE", "UV data is shorter than the loop array", {"layer": layer.name}, request_id)
        uvs.append(uv)
    low_u = min(uv[0] for uv in uvs)
    high_u = max(uv[0] for uv in uvs)
    low_v = min(uv[1] for uv in uvs)
    high_v = max(uv[1] for uv in uvs)
    if high_u - low_u <= 0 or high_v - low_v <= 0:
        return _error("CAPABILITY_UNAVAILABLE", "UV bounds have zero area", {"bounds": [low_u, low_v, high_u, high_v]}, request_id)

    cells = {}
    triangles = 0
    cell_samples = 0
    cell_budget = 2_000_000
    truncated = False
    for polygon in mesh.polygons:
        if truncated:
            break
        indices = list(polygon.loop_indices)
        if len(indices) < 3:
            continue
        corners = [uvs[index] for index in indices]
        for index in range(1, len(corners) - 1):
            triangles += 1
            triangle = (corners[0], corners[index], corners[index + 1])
            for cell in _cells_for_triangle(triangle, (low_u, low_v, high_u, high_v), resolution):
                cell_samples += 1
                if cell_samples > cell_budget:
                    truncated = True
                    break
                cells.setdefault(cell, set()).add(polygon.index)
            if truncated:
                break

    occupied = len(cells)
    overlap_cells = sum(1 for values in cells.values() if len(values) > 1)
    pair_cells = {}
    for cell, polygons in cells.items():
        if len(polygons) < 2:
            continue
        ordered = sorted(polygons)
        for first in range(len(ordered)):
            for second in range(first + 1, len(ordered)):
                pair = (ordered[first], ordered[second])
                pair_cells[pair] = pair_cells.get(pair, 0) + 1
    pairs = sorted(pair_cells.items(), key=lambda item: (-item[1], item[0]))
    cell_area = ((high_u - low_u) / resolution) * ((high_v - low_v) / resolution)
    overlap_area = overlap_cells * cell_area
    union_area = occupied * cell_area
    data = {
        "object": obj.name,
        "mesh": mesh.name,
        "uv_layer": layer.name,
        "polygon_count": len(mesh.polygons),
        "triangle_count": triangles,
        "resolution": resolution,
        "bounds": {"min": [low_u, low_v], "max": [high_u, high_v]},
        "occupied_cells": occupied,
        "overlap_cells": overlap_cells,
        "cell_samples": cell_samples,
        "cell_budget": cell_budget,
        "truncated": truncated,
        "overlap_area_estimate": overlap_area,
        "union_area_estimate": union_area,
        "overlap_fraction_of_union": (overlap_area / union_area) if union_area else 0.0,
        "overlapping_polygon_pairs": len(pairs),
        "pairs": [
            {"a": pair[0], "b": pair[1], "shared_cells": count}
            for pair, count in pairs[:max_pairs]
        ],
        "pairs_truncated": len(pairs) > max_pairs,
        "method": "uv_grid_center_sampling",
        "note": "Approximate overlap estimate from sampled UV cell centres; not an exact polygon intersection or texel-density map.",
    }
    return _result(envelope(request_id, "partial" if truncated else "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_uv_overlap": {
        "fn": inspect_uv_overlap,
        "description": "Estimate UV overlap impact by sampling a bounded UV grid: occupied/overlap cells, area estimate, overlap fraction and overlapping polygon pairs. Approximate, read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "uv_set": {"type": "string", "default": ""},
                "resolution": {"type": "integer", "minimum": 32, "maximum": MAX_RESOLUTION, "default": DEFAULT_RESOLUTION},
                "max_pairs": {"type": "integer", "minimum": 1, "maximum": MAX_PAIRS, "default": MAX_PAIRS},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

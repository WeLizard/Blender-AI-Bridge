# SPDX-License-Identifier: GPL-3.0-or-later
"""Authored mesh seam and UV-map inspection."""

from __future__ import annotations

import math

import bpy
from mathutils.bvhtree import BVHTree

from .contract import _error
from .errors import ToolError

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
DEFAULT_TOLERANCE = 1e-6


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


def _authored_uv_edit_mode_error(obj, mesh, request_id=None):
    if obj.mode != "EDIT" and not mesh.is_editmode:
        return None
    return _error(
        "CAPABILITY_UNAVAILABLE",
        f"Mesh of object '{obj.name}' is in Edit Mode. Exit Edit Mode and retry in Object Mode.",
        {"object": obj.name, "mode": "EDIT"},
        request_id,
    )


def _uv_layers(mesh, uv_set):
    layers = list(mesh.uv_layers)
    if uv_set:
        layer = mesh.uv_layers.get(uv_set)
        if layer is None:
            raise ToolError(f"UV layer '{uv_set}' not found; available: {[item.name for item in layers]}")
        return [layer]
    return layers


def _edge_loops(mesh):
    result = [[] for _ in mesh.edges]
    for loop in mesh.loops:
        index = loop.edge_index
        if 0 <= index < len(result):
            result[index].append(loop.index)
    return result


def _uv_at(layer, loop_index):
    if loop_index >= len(layer.data):
        return None
    uv = layer.data[loop_index].uv
    return (float(uv.x), float(uv.y))


def _edge_uv_seam(layer, loop_indices, tolerance):
    values = [_uv_at(layer, index) for index in loop_indices]
    values = [value for value in values if value is not None]
    if len(values) < 2:
        return False
    base = values[0]
    return any(abs(value[0] - base[0]) > tolerance or abs(value[1] - base[1]) > tolerance for value in values[1:])


def _polygon_uv_area(polygon, layer, tolerance):
    coords = [_uv_at(layer, index) for index in polygon.loop_indices]
    coords = [value for value in coords if value is not None]
    if len(coords) < 3:
        return 0.0
    area = 0.0
    for index, current in enumerate(coords):
        following = coords[(index + 1) % len(coords)]
        area += current[0] * following[1] - following[0] * current[1]
    return abs(area) * 0.5


def _island_count(mesh, layer, tolerance):
    if not mesh.loops:
        return 0
    parent = list(range(len(mesh.loops)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(a, b):
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    first_for_key = {}
    keys = []
    for loop in mesh.loops:
        uv = _uv_at(layer, loop.index)
        if uv is None:
            keys.append(None)
            continue
        key = (round(uv[0] / tolerance), round(uv[1] / tolerance))
        keys.append(key)
        if key in first_for_key:
            union(loop.index, first_for_key[key])
        else:
            first_for_key[key] = loop.index
    for polygon in mesh.polygons:
        indices = [index for index in polygon.loop_indices if keys[index] is not None]
        for index in indices[1:]:
            union(indices[0], index)
    roots = {find(index) for index, key in enumerate(keys) if key is not None}
    return len(roots)


def _layer_stats(mesh, layer, tolerance):
    polygon_count = len(mesh.polygons)
    uv_area = 0.0
    degenerate = 0
    outside = 0
    for polygon in mesh.polygons:
        area = _polygon_uv_area(polygon, layer, tolerance)
        uv_area += area
        if area <= 1e-12:
            degenerate += 1
        for loop_index in polygon.loop_indices:
            uv = _uv_at(layer, loop_index)
            if uv is not None and (uv[0] < -tolerance or uv[0] > 1.0 + tolerance or uv[1] < -tolerance or uv[1] > 1.0 + tolerance):
                outside += 1
                break
    return {
        "name": layer.name,
        "active_render": bool(getattr(layer, "active_render", False)),
        "loop_count": len(mesh.loops),
        "polygon_count": polygon_count,
        "uv_area": round(uv_area, 8),
        "degenerate_polygons": degenerate,
        "outside_unit_square_polygons": outside,
        "island_count": _island_count(mesh, layer, tolerance),
        "island_method": "uv_coordinate_welding",
        "island_tolerance": tolerance,
    }


def inspect_mesh_seams(object_id, uv_set="", max_edges=200, tolerance=DEFAULT_TOLERANCE):
    obj, mesh = _mesh(object_id)
    mode_error = _authored_uv_edit_mode_error(obj, mesh)
    if mode_error is not None:
        return mode_error
    tolerance = max(1e-9, float(tolerance))
    edge_loops = _edge_loops(mesh)
    layers = _uv_layers(mesh, uv_set)
    by_layer = {}
    uv_flags = {}
    for layer in layers:
        flags = []
        for index, loops in enumerate(edge_loops):
            if _edge_uv_seam(layer, loops, tolerance):
                flags.append(index)
        uv_flags[layer.name] = set(flags)
        by_layer[layer.name] = len(flags)
    uv_union = set().union(*uv_flags.values()) if uv_flags else set()

    records = []
    for edge in mesh.edges:
        loops = edge_loops[edge.index]
        record = {
            "index": edge.index,
            "vertices": [int(value) for value in edge.vertices],
            "use_seam": bool(edge.use_seam),
            "boundary": len(loops) == 1,
            "nonmanifold": len(loops) > 2,
            "uv_seams": {name: edge.index in flags for name, flags in uv_flags.items()},
        }
        if record["use_seam"] or record["boundary"] or record["nonmanifold"] or any(record["uv_seams"].values()):
            records.append(record)
    limit = max(1, int(max_edges))
    return {
        "object": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "mesh": mesh.name,
        "counts": {
            "edges": len(mesh.edges),
            "seam_edges": sum(1 for edge in mesh.edges if edge.use_seam),
            "boundary_edges": sum(1 for loops in edge_loops if len(loops) == 1),
            "nonmanifold_edges": sum(1 for loops in edge_loops if len(loops) > 2),
            "uv_seam_edges": len(uv_union),
            "uv_seam_edges_by_layer": by_layer,
        },
        "uv_layers": [layer.name for layer in layers],
        "tolerance": tolerance,
        "flagged_edges": records[:limit],
        "flagged_edge_count": len(records),
        "truncated": len(records) > limit,
    }


def _source_surface_map(authored, evaluated_mesh, sample_limit):
    if sample_limit <= 0 or not authored.polygons or not evaluated_mesh.vertices:
        return None
    try:
        bvh = BVHTree.FromPolygons(
            [tuple(vertex.co) for vertex in authored.vertices],
            [tuple(polygon.vertices) for polygon in authored.polygons],
        )
    except Exception as exc:
        return {
            "method": "nearest_authored_surface",
            "exact": False,
            "available": False,
            "reason": f"{type(exc).__name__}: {exc}",
        }
    total = len(evaluated_mesh.vertices)
    stride = max(1, math.ceil(total / sample_limit))
    distances = []
    samples = []
    for index in range(0, total, stride):
        _location, _normal, polygon_index, distance = bvh.find_nearest(evaluated_mesh.vertices[index].co)
        if polygon_index is None:
            continue
        distance = float(distance)
        distances.append(distance)
        if len(samples) < 50:
            samples.append(
                {
                    "evaluated_vertex": index,
                    "source_polygon": int(polygon_index),
                    "source_vertices": [int(value) for value in authored.polygons[polygon_index].vertices],
                    "distance": round(distance, 6),
                }
            )
    if not distances:
        return {
            "method": "nearest_authored_surface",
            "exact": False,
            "available": False,
            "reason": "No evaluated vertex found a nearest authored polygon",
        }
    ordered = sorted(distances)
    p95 = ordered[min(len(ordered) - 1, int(round((len(ordered) - 1) * 0.95)))]
    return {
        "method": "nearest_authored_surface",
        "exact": False,
        "available": True,
        "space": "object_local",
        "sampled_vertices": len(distances),
        "total_vertices": total,
        "stride": stride,
        "distance": {
            "min": round(ordered[0], 6),
            "mean": round(sum(ordered) / len(ordered), 6),
            "p95": round(p95, 6),
            "max": round(ordered[-1], 6),
        },
        "samples": samples,
        "note": "Approximate nearest authored surface per evaluated vertex; this is not a stable source index through topology-changing modifiers.",
    }


def inspect_evaluated_mesh(object_id, uv_set="", max_edges=200, tolerance=DEFAULT_TOLERANCE, source_map_sample=500):
    obj, _authored = _mesh(object_id)
    tolerance = max(1e-9, float(tolerance))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        authored_counts = {
            "vertices": len(_authored.vertices),
            "edges": len(_authored.edges),
            "polygons": len(_authored.polygons),
            "loops": len(_authored.loops),
        }
        topology_preserved = (
            len(mesh.vertices) == authored_counts["vertices"]
            and len(mesh.edges) == authored_counts["edges"]
            and len(mesh.polygons) == authored_counts["polygons"]
            and len(mesh.loops) == authored_counts["loops"]
        )
        edge_loops = _edge_loops(mesh)
        layers = _uv_layers(mesh, uv_set)
        by_layer = {}
        uv_flags = {}
        for layer in layers:
            flags = []
            for index, loops in enumerate(edge_loops):
                if _edge_uv_seam(layer, loops, tolerance):
                    flags.append(index)
            uv_flags[layer.name] = set(flags)
            by_layer[layer.name] = len(flags)
        uv_union = set().union(*uv_flags.values()) if uv_flags else set()
        records = []
        for edge in mesh.edges:
            loops = edge_loops[edge.index]
            record = {
                "index": edge.index,
                "vertices": [int(value) for value in edge.vertices],
                "use_seam": bool(edge.use_seam),
                "boundary": len(loops) == 1,
                "nonmanifold": len(loops) > 2,
                "uv_seams": {name: edge.index in flags for name, flags in uv_flags.items()},
            }
            if record["use_seam"] or record["boundary"] or record["nonmanifold"] or any(record["uv_seams"].values()):
                records.append(record)
        limit = max(1, int(max_edges))
        surface_map = None if topology_preserved else _source_surface_map(_authored, mesh, max(0, min(int(source_map_sample or 0), 5000)))
        return {
            "object": obj.name,
            "mesh": mesh.name,
            "evaluated": True,
            "source_modifiers": [modifier.name for modifier in obj.modifiers],
            "session_uid": getattr(obj, "session_uid", None),
            "counts": {
                "edges": len(mesh.edges),
                "vertices": len(mesh.vertices),
                "polygons": len(mesh.polygons),
                "seam_edges": sum(1 for edge in mesh.edges if edge.use_seam),
                "boundary_edges": sum(1 for loops in edge_loops if len(loops) == 1),
                "nonmanifold_edges": sum(1 for loops in edge_loops if len(loops) > 2),
                "uv_seam_edges": len(uv_union),
                "uv_seam_edges_by_layer": by_layer,
            },
            "uv_layers": [layer.name for layer in layers],
            "uv_stats": [_layer_stats(mesh, layer, tolerance) for layer in layers],
            "tolerance": tolerance,
            "flagged_edges": records[:limit],
            "flagged_edge_count": len(records),
            "truncated": len(records) > limit,
            "authored_counts": authored_counts,
            "source_mapping": "index_preserved" if topology_preserved else "unavailable",
            "source_surface_map": surface_map,
            "source_mapping_note": (
                "Vertex/edge/polygon/loop counts match the authored mesh, so evaluated indices can be used as source indices."
                if topology_preserved
                else (
                    "Exact evaluated indices do not map back through topology-changing modifiers; source_surface_map gives a bounded nearest-authored-surface sample."
                    if surface_map and surface_map.get("available")
                    else "Evaluated indices do not map back through topology-changing modifiers; UV seams and topology are measured on the evaluated mesh."
                )
            ),
            "seam_flags_available": topology_preserved,
        }
    finally:
        evaluated.to_mesh_clear()


def inspect_uv_map(object_id, uv_set="", tolerance=DEFAULT_TOLERANCE):
    obj, mesh = _mesh(object_id)
    mode_error = _authored_uv_edit_mode_error(obj, mesh)
    if mode_error is not None:
        return mode_error
    tolerance = max(1e-9, float(tolerance))
    layers = _uv_layers(mesh, uv_set)
    if not layers:
        raise ToolError(f"'{obj.name}' has no UV layers")
    edge_loops = _edge_loops(mesh)
    surface_area = sum(float(polygon.area) for polygon in mesh.polygons)
    stats = []
    for layer in layers:
        entry = _layer_stats(mesh, layer, tolerance)
        low = [math.inf, math.inf]
        high = [-math.inf, -math.inf]
        for loop in mesh.loops:
            uv = _uv_at(layer, loop.index)
            if uv is None:
                continue
            low[0] = min(low[0], uv[0])
            low[1] = min(low[1], uv[1])
            high[0] = max(high[0], uv[0])
            high[1] = max(high[1], uv[1])
        if math.isinf(low[0]):
            low, high = [0.0, 0.0], [0.0, 0.0]
        entry["bounds"] = {
            "min": [round(low[0], 8), round(low[1], 8)],
            "max": [round(high[0], 8), round(high[1], 8)],
        }
        entry["uv_area_ratio"] = round(entry["uv_area"] / surface_area, 8) if surface_area > 0 else None
        entry["uv_seam_edges"] = sum(
            1 for loops in edge_loops if _edge_uv_seam(layer, loops, tolerance)
        )
        stats.append(entry)
    return {
        "object": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "mesh": mesh.name,
        "uv_layers": [layer.name for layer in layers],
        "active_uv": getattr(mesh.uv_layers, "active", None).name if mesh.uv_layers.active else None,
        "polygon_count": len(mesh.polygons),
        "loop_count": len(mesh.loops),
        "mesh_surface_area": round(surface_area, 8),
        "layers": stats,
        "note": "Islands use UV-coordinate welding; shells that touch at a UV point are counted as one island.",
    }


TOOLS = {
    "inspect_mesh_seams": {
        "fn": inspect_mesh_seams,
        "description": "Inspect authored mesh seams: seam/boundary/non-manifold edges and UV-discontinuity edges per UV layer. Returns counts and a bounded flagged-edge list. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "uv_set": {"type": "string", "default": ""},
                "max_edges": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 200},
                "tolerance": {"type": "number", "default": DEFAULT_TOLERANCE},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "inspect_evaluated_mesh": {
        "fn": inspect_evaluated_mesh,
        "description": "Inspect the evaluated mesh after modifiers: evaluated seam/boundary/non-manifold and UV-discontinuity edges plus UV stats. Exact source indices are not mapped across topology changes; an optional bounded nearest-authored-surface sample is returned instead. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "uv_set": {"type": "string", "default": ""},
                "max_edges": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 200},
                "tolerance": {"type": "number", "default": DEFAULT_TOLERANCE},
                "source_map_sample": {"type": "integer", "minimum": 0, "maximum": 5000, "default": 500},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "inspect_uv_map": {
        "fn": inspect_uv_map,
        "description": "Inspect authored UV maps: per-layer bounds, UV area, area ratio, island count, degenerate/outside polygons and UV-seam edge counts. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "uv_set": {"type": "string", "default": ""},
                "tolerance": {"type": "number", "default": DEFAULT_TOLERANCE},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

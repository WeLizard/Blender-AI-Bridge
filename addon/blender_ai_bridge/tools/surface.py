# SPDX-License-Identifier: GPL-3.0-or-later
"""Pixel-to-surface lookup against a saved observation."""

from __future__ import annotations

import json
import math

import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

from .errors import ToolError
from .vision import _load, _scene_revision
from .vision_contract import source_size


def _error(payload):
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": True,
    }


def _matrix(record):
    values = record["camera_matrix"]
    return Matrix([values[index * 4:(index + 1) * 4] for index in range(4)])


def _frame(record):
    width = int(record["width"])
    height = int(record["height"])
    sensor_fit = record.get("sensor_fit", "AUTO")
    fit = sensor_fit if sensor_fit in {"HORIZONTAL", "VERTICAL"} else (
        "HORIZONTAL" if width >= height else "VERTICAL"
    )
    ortho = record.get("camera_type") == "ORTHO"
    if ortho:
        side = float(record.get("ortho_scale", 6.0))
        if fit == "HORIZONTAL":
            frame_width, frame_height = side, side * height / width
        else:
            frame_height, frame_width = side, side * width / height
    else:
        lens = max(1e-6, float(record.get("lens", 50.0)))
        if fit == "HORIZONTAL":
            frame_width = float(record.get("sensor_width", 36.0)) / lens
            frame_height = frame_width * height / width
        else:
            frame_height = float(record.get("sensor_height", 24.0)) / lens
            frame_width = frame_height * width / height
    center_x = float(record.get("shift_x", 0.0)) * frame_width
    center_y = float(record.get("shift_y", 0.0)) * frame_height
    return frame_width, frame_height, center_x, center_y, ortho


def _ray(record, x, y):
    width = int(record["width"])
    height = int(record["height"])
    u = float(x) / width
    v = 1.0 - float(y) / height
    frame_width, frame_height, center_x, center_y, ortho = _frame(record)
    local_x = (u - 0.5) * frame_width + center_x
    local_y = (v - 0.5) * frame_height + center_y
    matrix = _matrix(record)
    if ortho:
        origin = matrix @ Vector((local_x, local_y, 0.0))
        direction = (matrix.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
    else:
        origin = matrix.translation
        direction = (matrix.to_3x3() @ Vector((local_x, local_y, -1.0))).normalized()
    return origin, direction, {"u": round(u, 6), "v": round(v, 6), "local": [round(local_x, 6), round(local_y, 6)]}


def _root_coordinates(record, x, y):
    while record.get("crop"):
        crop = record["crop"]
        x = crop["x0"] + float(x) / float(crop.get("scale", 1.0))
        y = crop["y0"] + float(y) / float(crop.get("scale", 1.0))
        record = _load(crop.get("parent_id") or record["parent_id"])
    return record, x, y


def _barycentric(point, a, b, c):
    v0 = b - a
    v1 = c - a
    v2 = point - a
    d00 = v0.dot(v0)
    d01 = v0.dot(v1)
    d11 = v1.dot(v1)
    d20 = v2.dot(v0)
    d21 = v2.dot(v1)
    denominator = d00 * d11 - d01 * d01
    if abs(denominator) < 1e-12:
        return None
    v = (d11 * d20 - d01 * d21) / denominator
    w = (d00 * d21 - d01 * d20) / denominator
    return 1.0 - v - w, v, w


def _uv_sets(mesh):
    return [layer.name for layer in mesh.uv_layers]


def _uv_layer(mesh, uv_set_id=""):
    layers = list(mesh.uv_layers)
    if not layers:
        return None
    layer = next((item for item in layers if item.name == uv_set_id), None) if uv_set_id else mesh.uv_layers.active
    if layer is None and not uv_set_id:
        layer = layers[0]
    return layer


def _uv_record(layer, u, v, polygon_index):
    return {
        "uv_set_id": layer.name,
        "uv_layer": layer.name,
        "uv": [round(float(u), 6), round(float(v), 6)],
        "udim": 1001 + math.floor(u) + 10 * math.floor(v),
        "polygon_index": polygon_index,
    }


def _uv_on_triangle(mesh, triangle, polygon_index, uv_set_id=""):
    """Corner UVs of the reported loop triangle (the renderer's tessellation) at its barycentrics.

    A fan over the polygon's corners gives a different, wrong UV for n-gons whose UVs are
    not an affine image of their positions (BAB-67)."""
    layer = _uv_layer(mesh, uv_set_id)
    loops = (triangle or {}).get("triangle_loops")
    weights = (triangle or {}).get("barycentric")
    if layer is None or not loops or not weights or max(loops) >= len(layer.data):
        return None
    u = sum(weight * layer.data[loop].uv[0] for weight, loop in zip(weights, loops))
    v = sum(weight * layer.data[loop].uv[1] for weight, loop in zip(weights, loops))
    return _uv_record(layer, u, v, polygon_index)


def _uv_at(mesh, polygon_index, point_world, matrix_world, uv_set_id=""):
    """Fallback when no loop triangle contains the hit (degenerate polygons)."""
    if polygon_index is None or polygon_index < 0 or polygon_index >= len(mesh.polygons):
        return None
    layer = _uv_layer(mesh, uv_set_id)
    if layer is None:
        return None
    polygon = mesh.polygons[polygon_index]
    loop_start = polygon.loop_start
    count = polygon.loop_total
    if count < 3 or loop_start + count > len(layer.data):
        return None
    corners = []
    for offset in range(count):
        loop_index = loop_start + offset
        vertex_index = mesh.loops[loop_index].vertex_index
        corners.append((matrix_world @ mesh.vertices[vertex_index].co, loop_index))
    for offset in range(1, count - 1):
        a, loop_a = corners[0]
        b, loop_b = corners[offset]
        c, loop_c = corners[offset + 1]
        weights = _barycentric(point_world, a, b, c)
        if weights is None:
            continue
        wa, wb, wc = weights
        if min(wa, wb, wc) < -1e-5:
            continue
        ua, va = layer.data[loop_a].uv
        ub, vb = layer.data[loop_b].uv
        uc, vc = layer.data[loop_c].uv
        u = wa * ua + wb * ub + wc * uc
        v = wa * va + wb * vb + wc * vc
        return _uv_record(layer, u, v, polygon_index)
    return None


def _triangle_at(mesh, polygon_index, location, matrix_world):
    try:
        mesh.calc_loop_triangles()
    except Exception:
        return None
    best = None
    for triangle_index, triangle in enumerate(mesh.loop_triangles):
        if triangle.polygon_index != polygon_index:
            continue
        loops = list(triangle.loops)
        vertices = list(getattr(triangle, "vertices", []) or [])
        if len(vertices) != 3:
            vertices = [mesh.loops[loop].vertex_index for loop in loops]
        if len(vertices) != 3:
            continue
        a, b, c = [matrix_world @ mesh.vertices[index].co for index in vertices]
        weights = _barycentric(location, a, b, c)
        if weights is None or min(weights) < -1e-5:
            continue
        quality = min(weights)
        if best is None or quality > best[0]:
            best = (quality, triangle_index, vertices, loops, list(weights), a, b, c)
    if best is None:
        return None
    _, triangle_index, vertices, loops, weights, a, b, c = best
    normal = (b - a).cross(c - a)
    normal_world = normal.normalized() if normal.length > 1e-12 else None
    shading_world = None
    try:
        split = getattr(mesh.loop_triangles[triangle_index], "split_normals", None)
        if split and len(split) == 3:
            accumulated = Vector((0.0, 0.0, 0.0))
            for weight, value in zip(weights, split):
                accumulated += (matrix_world.to_3x3() @ Vector(value)) * weight
            if accumulated.length > 1e-12:
                shading_world = accumulated.normalized()
        if shading_world is None:
            corner_normals = getattr(mesh, "corner_normals", None)
            if corner_normals:
                accumulated = Vector((0.0, 0.0, 0.0))
                for weight, loop in zip(weights, loops):
                    accumulated += (matrix_world.to_3x3() @ Vector(corner_normals[loop].vector)) * weight
                if accumulated.length > 1e-12:
                    shading_world = accumulated.normalized()
    except Exception:
        shading_world = None
    return {
        "triangle_index": triangle_index,
        "triangle_vertices": [int(index) for index in vertices],
        "triangle_loops": [int(index) for index in loops],
        "barycentric": [round(float(value), 6) for value in weights],
        "_weights": [float(value) for value in weights],
        "geometric_normal_world": [round(float(value), 6) for value in normal_world] if normal_world else None,
        "shading_normal_world": [round(float(value), 6) for value in shading_world] if shading_world else None,
    }


def _instance_info(obj, instance, matrix):
    persistent = []
    random_id = None
    parent = None
    instance_object = None
    is_instance = False
    if instance is not None:
        is_instance = bool(getattr(instance, "is_instance", False))
        parent = getattr(getattr(instance, "parent", None), "name", None)
        instance_object = getattr(getattr(instance, "instance_object", None), "name", None)
        random_id = getattr(instance, "random_id", None)
        try:
            persistent = [int(value) for value in (getattr(instance, "persistent_id", None) or [])]
        except Exception:
            persistent = []
    suffix = "-".join(str(value) for value in persistent)
    if not suffix and random_id is not None:
        suffix = "r%s" % random_id
    instance_id = ("instance-%s-%s" % (obj.name, suffix or "0")) if is_instance else ("object-%s" % obj.name)
    return {
        "instance_id": instance_id,
        "is_instance": is_instance,
        "persistent_id": persistent,
        "random_id": int(random_id) if isinstance(random_id, int) else None,
        "parent": parent,
        "instance_object": instance_object,
        "matrix_world": [[round(float(value), 6) for value in row] for row in matrix],
    }


def _mapping(obj):
    exact = not obj.modifiers and not (obj.data and getattr(obj.data, "shape_keys", None))
    return "exact" if exact else "evaluated"


def _payload(obj, mesh, matrix, polygon_index, location, normal, distance, origin, instance=None, uv_set_id=""):
    triangle = _triangle_at(mesh, polygon_index, location, matrix)
    uv = None
    if triangle:
        uv = _uv_on_triangle(mesh, {**triangle, "barycentric": triangle["_weights"]}, polygon_index, uv_set_id)
    if uv is None and _uv_layer(mesh, uv_set_id) is not None and not triangle:
        uv = _uv_at(mesh, polygon_index, location, matrix, uv_set_id)
    mapping_quality = _mapping(obj)
    polygon = mesh.polygons[polygon_index] if 0 <= polygon_index < len(mesh.polygons) else None
    material_index = int(polygon.material_index) if polygon is not None else None
    material_name = None
    if material_index is not None and 0 <= material_index < len(obj.material_slots):
        material = obj.material_slots[material_index].material
        material_name = material.name if material else None
    if mapping_quality == "exact" and triangle:
        source_mapping = {
            "status": "exact",
            "source_polygon_index": polygon_index,
            "source_triangle_index": triangle["triangle_index"],
        }
    else:
        source_mapping = {
            "status": "unavailable",
            "reason": "Evaluated mesh may not preserve source polygon/triangle indices.",
        }
    info = _instance_info(obj, instance, matrix)
    geometric = normal.normalized() if normal is not None else None
    return {
        "object": obj.name,
        "object_id": obj.name,
        "object_type": obj.type,
        "instance_id": info["instance_id"],
        "instance": info,
        "instance_note": "Evaluated depsgraph instance; persistent_id identifies instanced copies." if info["is_instance"] else "Evaluated depsgraph object.",
        "location": [round(float(value), 6) for value in location],
        "normal": [round(float(value), 6) for value in geometric] if geometric else None,
        "normals": {
            "geometric_world": [round(float(value), 6) for value in geometric] if geometric else None,
            "geometric_space": "world",
            "geometric_method": "BVH face normal",
            "shading_world": triangle["shading_normal_world"] if triangle else None,
            "shading_space": "world",
            "shading_status": "available" if triangle and triangle["shading_normal_world"] else "unavailable",
        },
        "distance": round(float(distance), 6),
        "polygon_index": polygon_index,
        "triangle_index": triangle["triangle_index"] if triangle else None,
        "triangle_vertices": triangle["triangle_vertices"] if triangle else None,
        "triangle_loops": triangle["triangle_loops"] if triangle else None,
        "barycentric": triangle["barycentric"] if triangle else None,
        "source_face_mapping": source_mapping,
        "material": {
            "index": material_index,
            "name": material_name,
        } if material_index is not None else None,
        "mapping_quality": mapping_quality,
        "uv": uv,
        "uv_quality": "available" if uv else "unavailable",
        "uv_set_id": uv["uv_set_id"] if uv else (uv_set_id or None),
        "uv_sets": _uv_sets(mesh),
    }


def _instance_hits(origin, direction, depsgraph, clip_end, object_ids=None, uv_set_id="", max_hits=64):
    hits = []
    ids = {str(value) for value in (object_ids or [])}
    for instance in depsgraph.object_instances:
        obj = getattr(instance, "object", None)
        if obj is None or obj.type != "MESH" or obj.data is None:
            continue
        if obj.name == "__BridgePreviewCam":
            continue
        parent = getattr(instance, "parent", None)
        if getattr(obj, "hide_render", False) or (parent is not None and getattr(parent, "hide_render", False)):
            continue
        if ids:
            names = {obj.name, getattr(parent, "name", None), getattr(getattr(instance, "instance_object", None), "name", None)}
            if not names & ids:
                continue
        mesh = obj.to_mesh()
        if mesh is None:
            continue
        matrix = instance.matrix_world.copy()
        try:
            vertices = [matrix @ vertex.co for vertex in mesh.vertices]
            polygons = [tuple(polygon.vertices) for polygon in mesh.polygons]
            if not polygons:
                continue
            bvh = BVHTree.FromPolygons(vertices, polygons, all_triangles=False, epsilon=0.0)
            hit = bvh.ray_cast(origin, direction, clip_end)
            if hit[0] is None or hit[2] is None:
                continue
            location, normal, polygon_index, distance = hit
            hits.append(
                _payload(
                    obj,
                    mesh,
                    matrix,
                    polygon_index,
                    location,
                    normal,
                    distance,
                    origin,
                    instance=instance,
                    uv_set_id=uv_set_id,
                )
            )
        finally:
            obj.to_mesh_clear()
    hits.sort(key=lambda item: item["distance"])
    truncated = len(hits) > max_hits
    return hits[:max_hits], truncated
def pick_surface(
    observation_id,
    x,
    y,
    object_name="",
    allow_stale=False,
    coordinates_are_source=False,
    object_ids=None,
    uv_set_id="",
    layer_policy="first_visible",
):
    record = _load(observation_id)
    current = _scene_revision()
    if record["scene_revision"] != current and not allow_stale:
        return _error(
            {
                "error": "Observation is stale for the current scene revision",
                "code": "STALE_OBSERVATION",
                "observation_id": observation_id,
                "observation_revision": record["scene_revision"],
                "current_revision": current,
                "hint": "Capture a new observation, or pass allow_stale=true knowingly.",
            }
        )
    source_width, source_height = source_size(record)
    if coordinates_are_source:
        if not (0 <= float(x) < float(source_width) and 0 <= float(y) < float(source_height)):
            raise ToolError(f"Pixel ({x}, {y}) is outside {source_width}x{source_height}")
        root = dict(record)
        root["width"] = source_width
        root["height"] = source_height
        source_x, source_y = float(x), float(y)
    else:
        if not (0 <= float(x) < float(record["width"]) and 0 <= float(y) < float(record["height"])):
            raise ToolError(f"Pixel ({x}, {y}) is outside {record['width']}x{record['height']}")
        root, source_x, source_y = _root_coordinates(record, int(x), int(y))
    origin, direction, ray = _ray(root, source_x, source_y)
    scene = bpy.context.scene
    depsgraph = bpy.context.evaluated_depsgraph_get()
    clip_end = float(root.get("clip_end", 1e6))
    # Every surface is cast so a selected target still reports what hides it (BAB-67);
    # object_ids filters the answer below, not the occluder search.
    all_hits, truncated = _instance_hits(
        origin,
        direction,
        depsgraph,
        clip_end,
        uv_set_id=uv_set_id,
    )

    ids = {str(value) for value in (object_ids or [])}
    if object_name:
        ids.add(object_name)
    filtered = all_hits
    if ids:
        filtered = [
            hit for hit in all_hits
            if hit["object"] in ids or (hit.get("instance") or {}).get("parent") in ids
        ]
    target_hit = None
    if object_name:
        target_hit = next(
            (
                hit for hit in filtered
                if hit["object"] == object_name or (hit.get("instance") or {}).get("parent") == object_name
            ),
            None,
        )
    if object_name and target_hit is None:
        selected_hit = None
    elif target_hit is not None:
        selected_hit = target_hit
    else:
        selected_hit = filtered[0] if filtered else None
    occluders = []
    if selected_hit is not None:
        occluders = [
            hit for hit in all_hits
            if hit is not selected_hit and hit["distance"] < selected_hit["distance"]
        ][:8]
    payload = {
        "observation_id": observation_id,
        "parent_id": record.get("parent_id"),
        "pixel": [int(x), int(y)],
        "source_pixel": [round(source_x, 3), round(source_y, 3)],
        "observation_revision": record["scene_revision"],
        "current_revision": current,
        "stale": record["scene_revision"] != current,
        "layer_policy": layer_policy,
        "uv_set_id": uv_set_id or None,
        "ray": {
            "origin": [round(float(value), 6) for value in origin],
            "direction": [round(float(value), 6) for value in direction],
            **ray,
        },
        "hit": selected_hit,
        "hits": filtered,
        "hit_count": len(filtered),
        "truncated": truncated,
        "scene_hit": all_hits[0] if all_hits else None,
        "target_hit": target_hit,
        "occluders": occluders,
        "camera": {
            "name": root.get("camera_name"),
            "type": root.get("camera_type"),
            "lens": root.get("lens"),
            "ortho_scale": root.get("ortho_scale"),
        },
    }
    return payload
TOOLS = {
    "vision_pick_surface": {
        "fn": pick_surface,
        "description": (
            "Map a pixel from a saved observation to the evaluated surface: object, world hit, normal, distance, "
            "polygon, UV/UDIM and mapping quality. Optionally target one object and report occluders. Refuses when "
            "the observation revision is stale unless allow_stale=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string"},
                "x": {"type": "integer", "minimum": 0},
                "y": {"type": "integer", "minimum": 0},
                "object_name": {"type": "string", "default": ""},
                "allow_stale": {"type": "boolean", "default": False},
            },
            "required": ["observation_id", "x", "y"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

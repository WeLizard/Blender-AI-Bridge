# SPDX-License-Identifier: GPL-3.0-or-later
"""Frozen evaluated geometry for immutable-snapshot surface picks.

The snapshot stores visible evaluated mesh triangles, instance metadata, material
slots and UV sets in a gzipped JSON file next to the observation. Picks against it
do not consult the live scene, so they remain valid after edits. The capture is
bounded; oversized scenes are reported as unavailable instead of a partial snapshot.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import time
from pathlib import Path

import bpy
from mathutils import Vector

VERSION = 1
MAX_TRIANGLES = 120000
MAX_INSTANCES = 1024
MAX_SNAPSHOT_BYTES = 128 * 1024 * 1024


def _round(value):
    return round(float(value), 6)


def _vector(value):
    return [_round(value[0]), _round(value[1]), _round(value[2])]


def _path(store, observation_id):
    return Path(store) / f"{observation_id}.geometry.json.gz"


def _write(path, snapshot):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8") as handle:
        json.dump(snapshot, handle, ensure_ascii=False, separators=(",", ":"))
    temporary.replace(path)


def _uv_data(mesh, triangle, layers):
    data = {}
    loops = list(triangle.loops)
    for layer in layers:
        values = []
        for loop_index in loops:
            uv = layer.data[loop_index].uv
            values.append([_round(uv[0]), _round(uv[1])])
        data[layer.name] = values
    return data


def capture(store, observation_id, camera_data, width, height, scene, frame):
    """Freeze visible evaluated meshes under the observation camera.

    Returns a status dict; it never raises for an oversized or unreadable scene.
    """
    from .surface import _instance_info, _mapping

    depsgraph = bpy.context.evaluated_depsgraph_get()
    instances = []
    triangle_count = 0
    for instance in depsgraph.object_instances:
        obj = getattr(instance, "object", None)
        if obj is None or obj.type != "MESH" or obj.data is None:
            continue
        if obj.name == "__BridgePreviewCam" or getattr(obj, "hide_render", False):
            continue
        parent = getattr(instance, "parent", None)
        if parent is not None and getattr(parent, "hide_render", False):
            continue
        if len(instances) >= MAX_INSTANCES:
            return {"ok": False, "reason": f"snapshot is limited to {MAX_INSTANCES} mesh instances"}
        mesh = obj.to_mesh()
        if mesh is None:
            continue
        try:
            mesh.calc_loop_triangles()
            if not mesh.loop_triangles:
                continue
            triangle_count += len(mesh.loop_triangles)
            if triangle_count > MAX_TRIANGLES:
                return {"ok": False, "reason": f"snapshot is limited to {MAX_TRIANGLES} evaluated triangles"}
            matrix = instance.matrix_world.copy()
            layers = list(mesh.uv_layers)
            active = getattr(mesh.uv_layers, "active", None)
            materials = [
                slot.material.name if slot.material is not None else None
                for slot in obj.material_slots
            ]
            triangles = []
            for triangle_index, triangle in enumerate(mesh.loop_triangles):
                vertices = list(getattr(triangle, "vertices", []) or [])
                if len(vertices) != 3:
                    vertices = [mesh.loops[loop].vertex_index for loop in triangle.loops]
                if len(vertices) != 3:
                    continue
                a, b, c = [matrix @ mesh.vertices[index].co for index in vertices]
                normal = (b - a).cross(c - a)
                polygon = mesh.polygons[triangle.polygon_index]
                triangles.append(
                    {
                        "p": int(triangle.polygon_index),
                        "t": int(triangle_index),
                        "v": [int(index) for index in vertices],
                        "x": [_vector(a), _vector(b), _vector(c)],
                        "n": _vector(normal.normalized()) if normal.length > 1e-12 else None,
                        "m": int(polygon.material_index),
                        "uv": _uv_data(mesh, triangle, layers),
                    }
                )
            instances.append(
                {
                    "object": obj.name,
                    "object_type": obj.type,
                    "instance": _instance_info(obj, instance, matrix),
                    "mapping_quality": _mapping(obj),
                    "materials": materials,
                    "uv_sets": [layer.name for layer in layers],
                    "uv_active": active.name if active is not None else None,
                    "triangles": triangles,
                }
            )
        finally:
            obj.to_mesh_clear()

    if not instances:
        return {"ok": False, "reason": "no visible evaluated mesh geometry at observation time"}
    snapshot = {
        "version": VERSION,
        "observation_id": observation_id,
        "captured_at": time.time(),
        "frame": int(frame),
        "width": int(width),
        "height": int(height),
        "camera": camera_data,
        "triangle_count": triangle_count,
        "instance_count": len(instances),
        "instances": instances,
    }
    path = _path(store, observation_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, snapshot)
    except OSError as exc:
        return {"ok": False, "reason": f"could not write geometry snapshot: {type(exc).__name__}: {exc}"}
    if path.stat().st_size > MAX_SNAPSHOT_BYTES:
        try:
            path.unlink()
        except OSError:
            pass
        return {"ok": False, "reason": f"geometry snapshot exceeds {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MB"}
    return {
        "ok": True,
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "triangles": triangle_count,
        "instances": len(instances),
    }


def load(record):
    uri = record.get("geometry_snapshot_uri")
    if not uri:
        return None
    try:
        with gzip.open(uri, "rt", encoding="utf-8") as handle:
            snapshot = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(snapshot, dict) or snapshot.get("version") != VERSION:
        return None
    if snapshot.get("observation_id") != record.get("observation_id"):
        return None
    return snapshot


def _intersect(origin, direction, a, b, c):
    edge1 = b - a
    edge2 = c - a
    pvec = direction.cross(edge2)
    determinant = edge1.dot(pvec)
    if abs(determinant) < 1e-12:
        return None
    inverse = 1.0 / determinant
    tvec = origin - a
    u = tvec.dot(pvec) * inverse
    if u < -1e-6 or u > 1.0 + 1e-6:
        return None
    qvec = tvec.cross(edge1)
    v = direction.dot(qvec) * inverse
    if v < -1e-6 or u + v > 1.0 + 1e-6:
        return None
    distance = edge2.dot(qvec) * inverse
    if distance < 0:
        return None
    return distance, u, v


def _payload(instance, triangle, distance, weights, location, origin, ray, uv_set_id):
    uv = None
    layer_name = uv_set_id or instance.get("uv_active") or (instance.get("uv_sets") or [None])[0]
    corners = (triangle.get("uv") or {}).get(layer_name) if layer_name else None
    if corners and len(corners) == 3:
        wa, wb, wc = weights
        u = wa * corners[0][0] + wb * corners[1][0] + wc * corners[2][0]
        v = wa * corners[0][1] + wb * corners[1][1] + wc * corners[2][1]
        uv = {
            "uv_set_id": layer_name,
            "uv_layer": layer_name,
            "uv": [_round(u), _round(v)],
            "udim": 1001 + math.floor(u) + 10 * math.floor(v),
            "polygon_index": triangle.get("p"),
        }
    material_index = triangle.get("m")
    materials = instance.get("materials") or []
    material_name = (
        materials[material_index]
        if isinstance(material_index, int) and 0 <= material_index < len(materials)
        else None
    )
    mapping_quality = instance.get("mapping_quality") or "evaluated"
    source_mapping = (
        {
            "status": "exact",
            "source_polygon_index": triangle.get("p"),
            "source_triangle_index": triangle.get("t"),
        }
        if mapping_quality == "exact"
        else {
            "status": "unavailable",
            "reason": "Frozen evaluated mesh may not preserve source polygon/triangle indices.",
        }
    )
    info = dict(instance.get("instance") or {})
    return {
        "object": instance["object"],
        "object_id": instance["object"],
        "object_type": instance.get("object_type", "MESH"),
        "instance_id": info.get("instance_id"),
        "instance": info,
        "instance_note": (
            "Frozen evaluated depsgraph instance; persistent_id identifies instanced copies."
            if info.get("is_instance")
            else "Frozen evaluated depsgraph object."
        ),
        "location": [_round(value) for value in location],
        "normal": list(triangle["n"]) if triangle.get("n") else None,
        "normals": {
            "geometric_world": list(triangle["n"]) if triangle.get("n") else None,
            "geometric_space": "world",
            "geometric_method": "frozen triangle cross product",
            "shading_world": None,
            "shading_space": "world",
            "shading_status": "unavailable",
        },
        "distance": _round(distance),
        "polygon_index": triangle.get("p"),
        "triangle_index": triangle.get("t"),
        "triangle_vertices": list(triangle.get("v") or []),
        "barycentric": [_round(value) for value in weights],
        "source_face_mapping": source_mapping,
        "material": {"index": material_index, "name": material_name} if material_index is not None else None,
        "mapping_quality": mapping_quality,
        "uv": uv,
        "uv_quality": "available" if uv else "unavailable",
        "uv_set_id": uv["uv_set_id"] if uv else (uv_set_id or None),
        "uv_sets": list(instance.get("uv_sets") or []),
    }


def pick(record, snapshot, source_x, source_y, pixel, layer_policy="first_visible", object_ids=None, object_name="", uv_set_id=""):
    from . import vision
    from .surface import _ray

    origin, direction, ray = _ray(record, source_x, source_y)
    try:
        current_revision = vision._scene_revision()
    except Exception:
        current_revision = record.get("scene_revision")
    clip_end = float((snapshot.get("camera") or {}).get("clip_end") or record.get("clip_end") or 1e6)
    ids = {str(value) for value in (object_ids or [])}
    if object_name:
        ids.add(str(object_name))
    candidates = []
    for instance in snapshot.get("instances") or []:
        if ids:
            info = instance.get("instance") or {}
            names = {instance.get("object"), info.get("parent"), info.get("instance_object")}
            if not names & ids:
                continue
        for triangle in instance.get("triangles") or []:
            points = triangle.get("x") or []
            if len(points) != 3:
                continue
            a = Vector(points[0])
            b = Vector(points[1])
            c = Vector(points[2])
            hit = _intersect(origin, direction, a, b, c)
            if hit is None:
                continue
            distance, u, v = hit
            if distance > clip_end:
                continue
            weights = [1.0 - u - v, u, v]
            location = origin + direction * distance
            candidates.append(
                (distance, _payload(instance, triangle, distance, weights, location, origin, ray, uv_set_id))
            )
    candidates.sort(key=lambda item: item[0])
    all_hits = [item[1] for item in candidates]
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
    selected_hit = target_hit if target_hit is not None else (filtered[0] if filtered else None)
    occluders = []
    if selected_hit is not None:
        occluders = [
            hit for hit in all_hits
            if hit is not selected_hit and hit["distance"] < selected_hit["distance"]
        ][:8]
    truncated = len(filtered) > 64
    payload = {
        "observation_id": record["observation_id"],
        "parent_id": record.get("parent_id"),
        "pixel": list(pixel),
        "source_pixel": [round(float(source_x), 3), round(float(source_y), 3)],
        "observation_revision": record["scene_revision"],
        "current_revision": current_revision,
        "stale": record.get("scene_revision") != current_revision,
        "frozen": True,
        "layer_policy": layer_policy,
        "uv_set_id": uv_set_id or None,
        "ray": {
            "origin": [_round(value) for value in origin],
            "direction": [_round(value) for value in direction],
            **ray,
        },
        "hit": selected_hit,
        "hits": filtered[:64],
        "hit_count": len(filtered),
        "truncated": truncated,
        "scene_hit": all_hits[0] if all_hits else None,
        "target_hit": target_hit,
        "occluders": occluders,
        "camera": {
            "name": record.get("camera_name"),
            "type": record.get("camera_type"),
            "lens": record.get("lens"),
            "ortho_scale": record.get("ortho_scale"),
        },
    }
    return payload

# SPDX-License-Identifier: GPL-3.0-or-later
"""Measured rest-vs-pose deformation evidence for an armature."""

from __future__ import annotations

import bpy
import numpy as np

from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_OBJECTS = 20
MAX_TOP = 50
MAX_SHAPE_KEYS = 256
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


def _evaluated(obj, depsgraph, topology=False):
    """World-space evaluated vertex positions (V, 3); with ``topology`` also edges and loop triangles."""
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        flat = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", flat)
        mw = np.array(evaluated.matrix_world, dtype=np.float64)
        points = flat.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
        if not topology:
            return points, None
        from .skin_query import mesh_edges
        edges = mesh_edges(mesh)
        mesh.calc_loop_triangles()
        tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int64)
        mesh.loop_triangles.foreach_get("vertices", tris)
        tri_poly = np.empty(len(mesh.loop_triangles), dtype=np.int64)
        mesh.loop_triangles.foreach_get("polygon_index", tri_poly)
        return points, {"edges": edges, "tris": tris.reshape(-1, 3), "tri_poly": tri_poly,
                        "polygons": len(mesh.polygons)}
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
    distances = np.linalg.norm(posed - rest, axis=1)
    moved = np.nonzero(distances > MOVE_EPSILON)[0]
    sample = moved[np.argsort(-distances[moved], kind="stable")[:20]]
    empty = not len(distances)
    return {
        "object": obj.name,
        "topology_match": True,
        "rest_vertices": len(rest),
        "posed_vertices": len(posed),
        "vertex_count": len(rest),
        "max_displacement": 0.0 if empty else round(float(distances.max()), 9),
        "mean_displacement": 0.0 if empty else round(float(distances.mean()), 9),
        "rms_displacement": 0.0 if empty else round(float(np.sqrt((distances * distances).mean())), 9),
        "moved_vertices": int(len(moved)),
        "moved_sample": [
            {"vertex": int(index), "displacement": round(float(distances[index]), 9)}
            for index in sample
        ],
        "bounds": None if empty else {
            "rest_min": [round(float(x), 6) for x in rest.min(axis=0)],
            "rest_max": [round(float(x), 6) for x in rest.max(axis=0)],
            "posed_min": [round(float(x), 6) for x in posed.min(axis=0)],
            "posed_max": [round(float(x), 6) for x in posed.max(axis=0)],
        },
    }


def _members(obj, vertex_group, min_weight):
    """Indices of authored vertices whose ``vertex_group`` weight exceeds ``min_weight``."""
    gi = obj.vertex_groups[vertex_group].index
    return np.array([
        vertex.index for vertex in obj.data.vertices
        if any(element.group == gi and element.weight > min_weight for element in vertex.groups)
    ], dtype=np.int64)


def _region_delta(obj, rest, posed, vertex_group, min_weight):
    """Displacement of the vertices whose ``vertex_group`` weight exceeds ``min_weight``."""
    if obj.vertex_groups.get(vertex_group) is None:
        return {"vertex_group": vertex_group, "missing_group": True}
    if len(rest) != len(posed) or len(rest) != len(obj.data.vertices):
        return {"vertex_group": vertex_group, "topology_match": False}
    members = _members(obj, vertex_group, min_weight)
    distances = np.linalg.norm(posed[members] - rest[members], axis=1)
    top = np.argsort(-distances, kind="stable")[:10]
    return {
        "vertex_group": vertex_group,
        "min_weight": min_weight,
        "vertices": int(len(members)),
        "max_displacement": round(float(distances.max()), 9) if len(members) else None,
        "mean_displacement": round(float(distances.mean()), 9) if len(members) else None,
        "top": [{"vertex": int(members[k]), "displacement": round(float(distances[k]), 9)} for k in top],
    }


def _r(value, digits=4):
    return round(float(value), digits)


def _co(values):
    return [_r(x) for x in values]


def _deform_weights(obj, rig, count):
    """(V, G) deform-weight matrix and names when the evaluated mesh keeps the authored vertex order."""
    if rig is None or count != len(obj.data.vertices):
        return None, None
    from .garment import _deform_names, _weights
    W, names = _weights(obj, _deform_names(rig))
    return (W, names) if names else (None, None)


def _stretch(obj, rig, rest, posed, topo, members, tolerance, top_n):
    """Edge-length and face-area change from rest to pose: where the skin stretches or squashes."""
    edges, tris, tri_poly = topo["edges"], topo["tris"], topo["tri_poly"]
    if members is not None:
        keep = np.zeros(len(rest), dtype=bool)
        keep[members] = True
        edges = edges[keep[edges[:, 0]] & keep[edges[:, 1]]]
        tri_in = keep[tris].all(axis=1)
    else:
        tri_in = np.ones(len(tris), dtype=bool)
    a, b = edges[:, 0], edges[:, 1]
    rest_len = np.linalg.norm(rest[a] - rest[b], axis=1)
    posed_len = np.linalg.norm(posed[a] - posed[b], axis=1)
    valid = rest_len > 1e-9
    ratio = np.ones(len(edges))
    ratio[valid] = posed_len[valid] / rest_len[valid]
    hi, lo = 1.0 + tolerance, max(1.0 - tolerance, 0.0)
    stretched = np.nonzero(valid & (ratio > hi))[0]
    compressed = np.nonzero(valid & (ratio < lo))[0]
    W, names = _deform_weights(obj, rig, len(rest))

    def bone_of(*vertices):
        if W is None:
            return None
        row = W[list(vertices)].sum(axis=0)
        return names[int(np.argmax(row))] if row.max() > 0 else None

    def edge_row(k):
        i, j = int(a[k]), int(b[k])
        row = {"vertices": [i, j], "rest_length": _r(rest_len[k], 5), "posed_length": _r(posed_len[k], 5),
               "ratio": _r(ratio[k], 3), "co": _co((posed[i] + posed[j]) / 2)}
        if W is not None:
            row["bones"] = [bone_of(i), bone_of(j)]
        return row

    top_stretched = stretched[np.argsort(-ratio[stretched], kind="stable")[:top_n]]
    top_compressed = compressed[np.argsort(ratio[compressed], kind="stable")[:top_n]]
    strain = np.abs(ratio[valid] - 1.0)
    out = {
        "scope": "vertex_group" if members is not None else "mesh", "tolerance": tolerance,
        "edges": int(valid.sum()), "stretched_edges": int(len(stretched)), "compressed_edges": int(len(compressed)),
        "max_ratio": _r(ratio[valid].max(), 3) if valid.any() else None,
        "min_ratio": _r(ratio[valid].min(), 3) if valid.any() else None,
        "strain_p50": _r(np.percentile(strain, 50)) if len(strain) else None,
        "strain_p99": _r(np.percentile(strain, 99)) if len(strain) else None,
        "top_stretched": [edge_row(k) for k in top_stretched],
        "top_compressed": [edge_row(k) for k in top_compressed],
    }
    if W is not None:
        by_bone = {}
        for k in np.concatenate([stretched, compressed]).tolist():
            name = bone_of(int(a[k]), int(b[k]))
            row = by_bone.setdefault(name, {"bone": name, "stretched": 0, "compressed": 0,
                                            "max_ratio": 1.0, "min_ratio": 1.0})
            if ratio[k] > hi:
                row["stretched"] += 1
                row["max_ratio"] = max(row["max_ratio"], _r(ratio[k], 3))
            else:
                row["compressed"] += 1
                row["min_ratio"] = min(row["min_ratio"], _r(ratio[k], 3))
        out["by_bone"] = sorted(by_bone.values(), key=lambda r: -(r["stretched"] + r["compressed"]))[:MAX_TOP]
    else:
        out["note_bones"] = ("no bone attribution: no armature, or the evaluated mesh does not keep the authored "
                             "vertex order (topology-changing modifier)")
    # face areas: loop-triangle areas summed per polygon; a polygon counts when all its triangles are in scope
    count = topo["polygons"]
    t, polys = tris[tri_in], tri_poly[tri_in]
    if len(t):
        def area(p):
            return 0.5 * np.linalg.norm(np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]]), axis=1)

        rest_area = np.bincount(polys, area(rest), minlength=count)
        posed_area = np.bincount(polys, area(posed), minlength=count)
        tri_count = np.bincount(polys, minlength=count)
        whole = tri_count == np.bincount(tri_poly, minlength=count)
        used = np.nonzero(whole & (tri_count > 0) & (rest_area > 1e-14))[0]
        area_ratio = posed_area[used] / rest_area[used]
        middle = posed[t].mean(axis=1)
        center = np.stack([np.bincount(polys, middle[:, axis], minlength=count) for axis in range(3)], axis=1)
        center = center[used] / tri_count[used][:, None]
        big = np.nonzero(area_ratio > hi * hi)[0]
        small = np.nonzero(area_ratio < lo * lo)[0]

        def face_row(k):
            return {"polygon": int(used[k]), "area_ratio": _r(area_ratio[k], 3), "co": _co(center[k])}

        out["faces"] = {
            "polygons": int(len(used)), "stretched": int(len(big)), "compressed": int(len(small)),
            "max_area_ratio": _r(area_ratio.max(), 3) if len(used) else None,
            "min_area_ratio": _r(area_ratio.min(), 3) if len(used) else None,
            "top_stretched": [face_row(k) for k in big[np.argsort(-area_ratio[big], kind="stable")[:top_n]]],
            "top_compressed": [face_row(k) for k in small[np.argsort(area_ratio[small], kind="stable")[:top_n]]],
        }
    return out


def _key_coordinates(block, count):
    flat = np.empty(count * 3, dtype=np.float64)
    block.data.foreach_get("co", flat)
    return flat.reshape(-1, 3)


def _key_drivers(shape_keys):
    """{key name: driver state} for drivers on key_blocks[...].value: active, muted (the driver F-curve is
    muted, the value stays frozen), invalid, or python (a scripted expression that needs Python: Blender
    evaluates it only where auto-run of scripts is allowed)."""
    animation = getattr(shape_keys, "animation_data", None)
    states = {}
    for fcurve in (animation.drivers if animation is not None else []):
        path = fcurve.data_path
        if not (path.startswith('key_blocks["') and path.endswith('"].value')):
            continue
        driver = fcurve.driver
        if fcurve.mute:
            state = "muted"
        elif not driver.is_valid:
            state = "invalid"
        elif driver.type == "SCRIPTED" and not driver.is_simple_expression:
            state = "python"
        else:
            state = "active"
        states[path[len('key_blocks["'):-len('"].value')]] = state
    return states


def _shape_keys(obj, members, names, top_n, epsilon):
    """Per shape key: what it moves relative to its relative key, its value in the measured pose and
    the displacement it contributes there (value x delta, vertex-group mask applied). Bounds and top
    vertices only for keys active in this pose or named in ``names``, so 100+ keys stay compact."""
    shape_keys = obj.data.shape_keys
    if shape_keys is None:
        return {"has_shape_keys": False, "keys": []}
    count = len(obj.data.vertices)
    linear = np.array(obj.matrix_world, dtype=np.float64)[:3, :3]
    rest = _key_coordinates(shape_keys.reference_key, count) @ linear.T
    drivers = _key_drivers(shape_keys)
    scope = None
    if members is not None:
        scope = np.zeros(count, dtype=bool)
        scope[members] = True
    blocks = [block for block in shape_keys.key_blocks if block != shape_keys.reference_key]
    unknown = [name for name in (names or []) if name not in shape_keys.key_blocks]
    if names:
        blocks = [block for block in blocks if block.name in names]
    cache, masks = {}, {}

    def group_mask(name):
        if name not in masks:
            mask = np.zeros(count)
            group = obj.vertex_groups.get(name)
            if group is not None:
                gi = group.index
                for vertex in obj.data.vertices:
                    for element in vertex.groups:
                        if element.group == gi:
                            mask[vertex.index] = element.weight
            masks[name] = mask
        return masks[name]

    def coordinates(block):
        if block.name not in cache:
            cache[block.name] = _key_coordinates(block, count) @ linear.T
        return cache[block.name]

    rows = []
    for block in blocks[:MAX_SHAPE_KEYS]:
        relative = block.relative_key or shape_keys.reference_key
        delta = np.linalg.norm(coordinates(block) - coordinates(relative), axis=1)
        effective = delta * group_mask(block.vertex_group) if block.vertex_group else delta
        if scope is not None:
            effective = np.where(scope, effective, 0.0)
        moved = np.nonzero(effective > epsilon)[0]
        value = float(block.value)
        row = {
            "name": block.name, "relative_key": relative.name, "value": _r(value, 4),
            "slider": [_r(block.slider_min, 3), _r(block.slider_max, 3)], "mute": bool(block.mute),
            "vertex_group": block.vertex_group or None, "driver": drivers.get(block.name),
            "moved_vertices": int(len(moved)),
            "max_delta": _r(effective.max(), 6) if count else 0.0,
            "mean_delta": _r(effective[moved].mean(), 6) if len(moved) else 0.0,
            "applied_max": 0.0 if block.mute else _r(abs(value) * effective.max(), 6) if count else 0.0,
        }
        detail = bool(names) or row["applied_max"] > epsilon
        if detail and len(moved):
            points = rest[moved]
            row["bounds"] = {"min": _co(points.min(axis=0)), "max": _co(points.max(axis=0))}
            order = moved[np.argsort(-effective[moved], kind="stable")[:top_n]]
            row["top"] = [{"vertex": int(i), "delta": _r(effective[i], 6), "co": _co(rest[i])} for i in order]
        rows.append(row)
    active = sorted((row for row in rows if row["applied_max"] > epsilon), key=lambda row: -row["applied_max"])
    return {
        "has_shape_keys": True, "reference_key": shape_keys.reference_key.name, "use_relative": bool(shape_keys.use_relative),
        "key_count": len(shape_keys.key_blocks) - 1, "reported": len(rows),
        "truncated": len(blocks) > MAX_SHAPE_KEYS, "unknown_names": unknown,
        "scope": "vertex_group" if scope is not None else "mesh", "epsilon": epsilon,
        "active_in_pose": [{"name": row["name"], "value": row["value"], "applied_max": row["applied_max"]}
                           for row in active[:top_n]],
        "drivers": {state: sum(1 for row in rows if row["driver"] == state)
                    for state in ("active", "muted", "invalid", "python")},
        "muted_drivers": [row["name"] for row in rows if row["driver"] == "muted"][:64],
        "keys": rows,
    }


def inspect_deformation(rig_id, object_ids=None, frame=None, vertex_group="", min_weight=0.01, stretch=False,
                        stretch_tolerance=0.2, top_n=10, ignore_masks=True, shape_keys=False, shape_key_names=None,
                        shape_key_epsilon=1e-5):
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
    # Mask modifiers (outfit cut-outs) drop vertices from the evaluated mesh, which breaks the authored
    # vertex order that regions, stretch bones and vertex ids rely on; they are switched off while measuring.
    masks = [modifier for obj in objects for modifier in obj.modifiers
             if ignore_masks and modifier.type == "MASK" and modifier.show_viewport]
    try:
        for modifier in masks:
            modifier.show_viewport = False
        if changed_frame:
            scene.frame_set(int(frame))
        rig.data.pose_position = "REST"
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        rest, topology = {}, {}
        for obj in objects:
            rest[obj.name], topology[obj.name] = _evaluated(obj, depsgraph, bool(stretch))
        rig.data.pose_position = "POSE"
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        posed = {obj.name: _evaluated(obj, depsgraph)[0] for obj in objects}
        meshes = [_mesh_delta(obj, rest[obj.name], posed[obj.name]) for obj in objects]
        if vertex_group:
            for item, obj in zip(meshes, objects):
                item["region"] = _region_delta(obj, rest[obj.name], posed[obj.name], vertex_group, float(min_weight))
        limit = max(0, min(int(top_n), MAX_TOP))
        if stretch:
            for item, obj in zip(meshes, objects):
                if not item.get("topology_match"):
                    continue
                region = item.get("region") or {}
                members = None
                if vertex_group:
                    if region.get("missing_group") or region.get("topology_match") is False:
                        item["stretch"] = {"scope": "vertex_group", "unavailable": True}
                        continue
                    members = _members(obj, vertex_group, float(min_weight))
                item["stretch"] = _stretch(obj, rig, rest[obj.name], posed[obj.name], topology[obj.name], members,
                                           float(stretch_tolerance), limit)
        if shape_keys:
            # values are read in the measured pose (frame set, pose_position POSE): drivers have run
            for item, obj in zip(meshes, objects):
                members = None
                if vertex_group:
                    if obj.vertex_groups.get(vertex_group) is None:
                        item["shape_keys"] = {"scope": "vertex_group", "unavailable": True}
                        continue
                    members = _members(obj, vertex_group, float(min_weight))
                item["shape_keys"] = _shape_keys(obj, members, list(shape_key_names or []), limit,
                                                 float(shape_key_epsilon))
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"rig": rig.name}, request_id)
    finally:
        restored = True
        try:
            for modifier in masks:
                modifier.show_viewport = True
            rig.data.pose_position = original_pose_position
            if changed_frame:
                scene.frame_set(original_frame)
            bpy.context.view_layer.update()
        except Exception:
            restored = False
        if not restored:
            return _error(
                "STATE_RESTORE_FAILED",
                "Could not restore pose_position/frame/mask modifiers after deformation inspection",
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
        "masks_ignored": [f"{modifier.id_data.name}/{modifier.name}" for modifier in masks][:50],
        "epsilon": MOVE_EPSILON,
        "note": "World-space evaluated-vertex comparison between pose_position REST and POSE; frame, pose_position and switched-off mask modifiers are restored. Not a weight-quality or artistic verdict.",
    }
    status = "partial" if any(not item.get("topology_match") for item in meshes) else "complete"
    return _result(envelope(request_id, status, data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_deformation": {
        "fn": inspect_deformation,
        "description": "Measure rest-vs-pose evaluated mesh deformation for an armature: per-mesh max/mean/RMS displacement, moved vertices and moved sample. Optional frame; optional vertex_group (+min_weight) adds max/mean/top displacement of that region. stretch=true adds edge-length and face-area ratios posed/rest: counts beyond stretch_tolerance, strain percentiles, top stretched/compressed edges and faces with their dominant deform bones, and a per-bone breakdown (scoped to vertex_group when given). shape_keys=true adds per shape key (optionally only shape_key_names): relative key, value in the measured pose, slider, mute, vertex-group mask, driver state (active/muted/invalid/python), moved vertices, max/mean world delta against the relative key and applied_max (value x delta); bounds and top vertices for keys active in this pose or named; plus the keys active in this pose. Mask modifiers are switched off while measuring (ignore_masks) so vertex ids stay authored; frame, pose_position and masks are restored. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rig_id": {"type": ["string", "integer"]},
                "object_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "frame": {"type": ["integer", "null"], "minimum": 0},
                "vertex_group": {"type": "string", "default": ""},
                "min_weight": {"type": "number", "minimum": 0, "default": 0.01},
                "stretch": {"type": "boolean", "default": False},
                "stretch_tolerance": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.2},
                "top_n": {"type": "integer", "minimum": 0, "maximum": MAX_TOP, "default": 10},
                "ignore_masks": {"type": "boolean", "default": True},
                "shape_keys": {"type": "boolean", "default": False},
                "shape_key_names": {"type": "array", "items": {"type": "string"}, "maxItems": 64, "default": []},
                "shape_key_epsilon": {"type": "number", "minimum": 0, "default": 0.00001},
            },
            "required": ["rig_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

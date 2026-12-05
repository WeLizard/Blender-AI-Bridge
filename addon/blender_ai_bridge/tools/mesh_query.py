# SPDX-License-Identifier: GPL-3.0-or-later
"""UV-seam MeshQuery vertical slice (GEO-08): snapshot, SQLite query, path/loop candidates,
background trial unwrap with exact Euler chart QA, and guarded commit.

All snapshot/query/path/loop operations are strictly read-only on the live scene (supporting
both Object Mode and live Edit Mode without mode switching or undo pushes). Trial unwraps run
in a disposable background Blender subprocess. Commit requires matching topology + geometry
hashes and an S3 write lease, never mutating geometry, weights, shape keys, or source UVs.
"""

from __future__ import annotations

from collections import OrderedDict, deque
import hashlib
import heapq
import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree

from . import agent_desk
from .contract import _error, _request, _result
from .errors import ToolError
from .vision_contract import envelope
from .. import revision_context

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
WRITE_GUARDED = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}

MAX_SNAPSHOTS = 16
MAX_TRIALS = 16
MAX_QUERY_LIMIT = 2000
MAX_SAMPLE_ROWS = 20
MAX_PATH_EDGES_FOR_TURN = 50000
WORKER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mesh_query_unwrap_worker.py")

_SNAPSHOTS: OrderedDict[str, dict] = OrderedDict()
_TRIALS: OrderedDict[str, dict] = OrderedDict()


# ---------------------------------------------------------------- basic helpers

def _r(value, digits=5):
    return round(float(value), digits)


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


def _revision_hint():
    if revision_context.TRACKER is None:
        return None
    try:
        revision, changed = revision_context.TRACKER.peek()
    except ValueError:
        return None
    return {"last_observed": revision, "changed_since": bool(changed)}


def _hash_topology_geometry(edges, faces, verts_local, matrix_world_arr, uv_name, loop_uvs, seam_ids):
    top_h = hashlib.sha256()
    top_h.update(f"{len(verts_local)}:{len(edges)}:{len(faces)}|".encode("utf-8"))
    if len(edges):
        edge_arr = np.asarray(edges, dtype=np.int64)
        top_h.update(edge_arr.tobytes())
    top_h.update(b"|")
    if len(faces):
        flat_faces = []
        for f in faces:
            flat_faces.append(len(f))
            flat_faces.extend(f)
        top_h.update(np.asarray(flat_faces, dtype=np.int64).tobytes())
    topology_hash = top_h.hexdigest()

    geo_h = hashlib.sha256()
    geo_h.update(topology_hash.encode("ascii"))
    if len(verts_local):
        coords_q = np.round(np.asarray(verts_local, dtype=np.float64), 5)
        geo_h.update(coords_q.tobytes())
    geometry_hash = geo_h.hexdigest()

    uv_h = hashlib.sha256()
    uv_h.update((uv_name or "<none>").encode("utf-8"))
    if len(loop_uvs):
        uv_q = np.round(np.asarray(loop_uvs, dtype=np.float64), 5)
        uv_h.update(uv_q.tobytes())
    uv_hash = uv_h.hexdigest() if uv_name else "none"

    xf_q = np.round(np.asarray(matrix_world_arr, dtype=np.float64), 6)
    transform_hash = hashlib.sha256(xf_q.tobytes()).hexdigest()

    seam_hash = hashlib.sha256(np.asarray(sorted(seam_ids), dtype=np.int64).tobytes()).hexdigest()
    return {
        "topology_hash": topology_hash,
        "geometry_hash": geometry_hash,
        "uv_hash": uv_hash,
        "transform_hash": transform_hash,
        "seam_hash": seam_hash,
    }


def _read_mesh_data(obj, source="authored", uv_layer=""):
    """Read raw mesh topology, world/local geometry, attributes and UVs without mutating scene."""
    if obj.type != "MESH" or obj.data is None:
        raise ToolError(f"Object '{obj.name}' is {obj.type}, not a mesh")

    ev_obj = None
    ev_mesh = None
    bm = None
    should_free_bm = False
    mode_at_read = obj.mode
    try:
        if source == "evaluated":
            depsgraph = bpy.context.evaluated_depsgraph_get()
            ev_obj = obj.evaluated_get(depsgraph)
            ev_mesh = ev_obj.to_mesh()
            bm = bmesh.new()
            bm.from_mesh(ev_mesh)
            should_free_bm = True
            target_mesh = ev_mesh
        else:
            target_mesh = obj.data
            if obj.mode == "EDIT" and target_mesh.is_editmode:
                bm = bmesh.from_edit_mesh(target_mesh)
                should_free_bm = False
            else:
                bm = bmesh.new()
                bm.from_mesh(target_mesh)
                should_free_bm = True

        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        verts_local = [(float(v.co.x), float(v.co.y), float(v.co.z)) for v in bm.verts]
        vert_selected = [bool(v.select) for v in bm.verts]

        mw = obj.matrix_world.copy()
        mw_arr = np.array(mw, dtype=np.float64)
        verts_world_vec = [mw @ v.co for v in bm.verts]
        verts_world = [(float(c.x), float(c.y), float(c.z)) for c in verts_world_vec]

        edges = [(e.verts[0].index, e.verts[1].index) for e in bm.edges]
        edge_seam = [bool(e.seam) for e in bm.edges]
        edge_sharp = [not bool(e.smooth) for e in bm.edges]
        edge_selected = [bool(e.select) for e in bm.edges]
        edge_link_faces = [[f.index for f in e.link_faces] for e in bm.edges]

        vert_edges = [[] for _ in bm.verts]
        for ei, (v0, v1) in enumerate(edges):
            vert_edges[v0].append(ei)
            vert_edges[v1].append(ei)

        faces = []
        face_loops_edges = []
        face_mat_idx = []
        face_selected = []
        for f in bm.faces:
            vs = []
            es = []
            for lp in f.loops:
                vs.append(lp.vert.index)
                es.append(lp.edge.index)
            faces.append(vs)
            face_loops_edges.append(es)
            face_mat_idx.append(int(f.material_index))
            face_selected.append(bool(f.select))

        fs_layer = bm.faces.layers.int.get(".sculpt_face_set")
        if fs_layer is not None:
            face_sets = [int(f[fs_layer]) for f in bm.faces]
        else:
            attr = target_mesh.attributes.get(".sculpt_face_set") if hasattr(target_mesh, "attributes") else None
            if attr is not None and attr.domain == "FACE" and len(attr.data) == len(faces):
                face_sets = [int(item.value) for item in attr.data]
            else:
                face_sets = [0] * len(faces)

        uv_names = list(bm.loops.layers.uv.keys())
        if uv_layer:
            uv_bm_layer = bm.loops.layers.uv.get(uv_layer)
            if uv_bm_layer is None:
                raise ToolError(f"UV layer '{uv_layer}' not found on '{obj.name}'; available: {uv_names}")
            resolved_uv_name = uv_layer
        else:
            uv_bm_layer = bm.loops.layers.uv.active
            resolved_uv_name = uv_bm_layer.name if uv_bm_layer is not None else ""

        loop_uvs = []
        face_loop_uvs = []
        if uv_bm_layer is not None:
            for f in bm.faces:
                f_uv = []
                for lp in f.loops:
                    uv = lp[uv_bm_layer].uv
                    pair = (float(uv.x), float(uv.y))
                    f_uv.append(pair)
                    loop_uvs.append(pair)
                face_loop_uvs.append(f_uv)

        slot_materials = [slot.material.name if slot.material is not None else "" for slot in obj.material_slots]

        # World-space face areas, centroids, normals
        face_normals = []
        face_areas = []
        face_centroids = []
        for fverts in faces:
            n_f = len(fverts)
            c = Vector((0.0, 0.0, 0.0))
            for vi in fverts:
                c += verts_world_vec[vi]
            c /= max(n_f, 1)
            face_centroids.append((float(c.x), float(c.y), float(c.z)))
            p0 = verts_world_vec[fverts[0]]
            norm_accum = Vector((0.0, 0.0, 0.0))
            area = 0.0
            for k in range(1, n_f - 1):
                e1 = verts_world_vec[fverts[k]] - p0
                e2 = verts_world_vec[fverts[k + 1]] - p0
                cr = e1.cross(e2)
                area += cr.length * 0.5
                norm_accum += cr
            if norm_accum.length > 1e-12:
                norm_accum.normalize()
            face_normals.append(norm_accum)
            face_areas.append(area)

        seam_ids = [ei for ei, s in enumerate(edge_seam) if s]
        hashes = _hash_topology_geometry(edges, faces, verts_local, mw_arr, resolved_uv_name, loop_uvs, seam_ids)

        return {
            "object_name": obj.name,
            "session_uid": getattr(obj, "session_uid", None),
            "source": source,
            "mode_at_read": mode_at_read,
            "commit_eligible": bool(source == "authored"),
            "verts_local": verts_local,
            "verts_world": verts_world,
            "verts_world_vec": verts_world_vec,
            "vert_selected": vert_selected,
            "edges": edges,
            "edge_seam": edge_seam,
            "edge_sharp": edge_sharp,
            "edge_selected": edge_selected,
            "edge_link_faces": edge_link_faces,
            "vert_edges": vert_edges,
            "faces": faces,
            "face_loops_edges": face_loops_edges,
            "face_mat_idx": face_mat_idx,
            "face_selected": face_selected,
            "face_sets": face_sets,
            "slot_materials": slot_materials,
            "uv_layer": resolved_uv_name,
            "uv_layers": uv_names,
            "loop_uvs": loop_uvs,
            "face_loop_uvs": face_loop_uvs,
            "face_normals": face_normals,
            "face_areas": face_areas,
            "face_centroids": face_centroids,
            "matrix_world_arr": mw_arr,
            "hashes": hashes,
        }
    finally:
        if should_free_bm and bm is not None:
            bm.free()
        if ev_obj is not None and ev_mesh is not None:
            ev_obj.to_mesh_clear()


def _live_hashes(obj, source="authored", uv_layer=""):
    """Recompute live hashes without allocating full SQLite tables."""
    if obj.type != "MESH" or obj.data is None:
        return None
    if source == "authored" and obj.mode != "EDIT" and not obj.data.is_editmode:
        me = obj.data
        nv = len(me.vertices)
        co = np.empty(nv * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        verts_local = co.reshape(-1, 3) if nv else np.zeros((0, 3), dtype=np.float64)
        edges = [tuple(e.vertices) for e in me.edges]
        faces = [list(p.vertices) for p in me.polygons]
        seam_ids = [e.index for e in me.edges if e.use_seam]
        uv = me.uv_layers.get(uv_layer) if uv_layer else me.uv_layers.active
        uv_name = uv.name if uv is not None else ""
        loop_uvs = []
        if uv is not None and len(me.loops):
            buf = np.empty(len(me.loops) * 2, dtype=np.float64)
            uv.data.foreach_get("uv", buf)
            loop_uvs = buf.reshape(-1, 2)
        mw_arr = np.array(obj.matrix_world, dtype=np.float64)
        return _hash_topology_geometry(edges, faces, verts_local, mw_arr, uv_name, loop_uvs, seam_ids)
    mesh_data = _read_mesh_data(obj, source=source, uv_layer=uv_layer)
    return mesh_data["hashes"]


def _verify_live_snapshot(snap, require_geometry=False):
    uid = snap.get("session_uid")
    obj = None
    if uid is not None:
        obj = next((o for o in bpy.context.scene.objects if getattr(o, "session_uid", None) == uid), None)
    if obj is None:
        obj = bpy.context.scene.objects.get(snap.get("object_name", ""))
        if obj is not None and uid is not None and getattr(obj, "session_uid", None) != uid:
            obj = None
    if obj is None or obj.type != "MESH":
        return None, "OBJECT_NOT_FOUND", f"Object '{snap.get('object_name')}' no longer exists in active scene", []
    live = _live_hashes(obj, source=snap["source"], uv_layer=snap["uv_layer"])
    if live is None or live["topology_hash"] != snap["hashes"]["topology_hash"]:
        return None, "STALE_SNAPSHOT", "Mesh topology changed since snapshot; take a fresh mesh_snapshot", []
    if require_geometry and live["geometry_hash"] != snap["hashes"]["geometry_hash"]:
        return None, "STALE_SNAPSHOT", "Vertex coordinates changed since snapshot; take a fresh mesh_snapshot", []
    warnings = []
    if live["geometry_hash"] != snap["hashes"]["geometry_hash"]:
        warnings.append("GEOMETRY_CHANGED_SINCE_SNAPSHOT")
    if live["transform_hash"] != snap["hashes"]["transform_hash"]:
        warnings.append("TRANSFORM_CHANGED_SINCE_SNAPSHOT")
    if live["uv_hash"] != snap["hashes"]["uv_hash"]:
        warnings.append("UV_CHANGED_SINCE_SNAPSHOT")
    return obj, None, None, warnings


# ---------------------------------------------------------------- exact cut-chart Euler topology

class _DSU:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, x):
        p = self.parent
        while p[x] != x:
            p[x] = p[p[x]]
            x = p[x]
        return x

    def union(self, a, b):
        ra = self.find(a)
        rb = self.find(b)
        if ra != rb:
            self.parent[rb] = ra
            return True
        return False


def _compute_chart_topology(mesh_data, cut_edge_set):
    """Partition faces along cut_edge_set and compute exact split-vertex Euler topology per chart."""
    faces = mesh_data["faces"]
    face_edges = mesh_data["face_loops_edges"]
    edge_link_faces = mesh_data["edge_link_faces"]
    face_areas = mesh_data["face_areas"]
    face_centroids = mesh_data["face_centroids"]

    n_edges = len(mesh_data["edges"])
    blocking = [
        (ei in cut_edge_set) or (len(edge_link_faces[ei]) != 2)
        for ei in range(n_edges)
    ]

    seen = set()
    charts_faces = []
    for f0 in range(len(faces)):
        if f0 in seen:
            continue
        stack = [f0]
        seen.add(f0)
        group = []
        while stack:
            fi = stack.pop()
            group.append(fi)
            for ei in face_edges[fi]:
                if blocking[ei]:
                    continue
                for g in edge_link_faces[ei]:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
        group.sort()
        charts_faces.append(group)

    charts_faces.sort(key=lambda g: (-len(g), g[0]))
    face_to_chart = {}
    charts = []

    for cid, f_list in enumerate(charts_faces):
        for fi in f_list:
            face_to_chart[fi] = cid

        corner_offset = {}
        total_corners = 0
        for fi in f_list:
            corner_offset[fi] = total_corners
            total_corners += len(faces[fi])

        dsu = _DSU(total_corners)
        by_orig_edge = {}
        for fi in f_list:
            fverts = faces[fi]
            fedges = face_edges[fi]
            nf = len(fverts)
            off = corner_offset[fi]
            for k in range(nf):
                u = fverts[k]
                v = fverts[(k + 1) % nf]
                ei = fedges[k]
                cu = off + k
                cv = off + ((k + 1) % nf)
                by_orig_edge.setdefault(ei, []).append((fi, cu, cv, u, v))

        glued_interior = 0
        boundary_hes = []
        interior_adj = {fi: [] for fi in f_list}
        consistent_winding = True
        manifold_interior = True

        for ei, hes in by_orig_edge.items():
            if (not blocking[ei]) and len(hes) == 2:
                glued_interior += 1
                (f1, cu1, cv1, u1, v1), (f2, cu2, cv2, u2, v2) = hes[0], hes[1]
                if u1 == v2 and v1 == u2:
                    parity = 0
                    dsu.union(cu1, cv2)
                    dsu.union(cv1, cu2)
                elif u1 == u2 and v1 == v2:
                    parity = 1
                    consistent_winding = False
                    dsu.union(cu1, cu2)
                    dsu.union(cv1, cv2)
                else:
                    manifold_interior = False
                    parity = 0
                interior_adj[f1].append((f2, parity))
                interior_adj[f2].append((f1, parity))
            else:
                if (not blocking[ei]) and len(hes) != 2:
                    manifold_interior = False
                for fi, cu, cv, _u, _v in hes:
                    boundary_hes.append((cu, cv))

        orientable = True
        color = {}
        for f_start in f_list:
            if f_start in color:
                continue
            color[f_start] = 0
            q = deque([f_start])
            while q:
                cur = q.popleft()
                for nxt, par in interior_adj[cur]:
                    expected = color[cur] ^ par
                    if nxt not in color:
                        color[nxt] = expected
                        q.append(nxt)
                    elif color[nxt] != expected:
                        orientable = False

        v_chart = len({dsu.find(i) for i in range(total_corners)})
        e_chart = glued_interior + len(boundary_hes)
        f_chart = len(f_list)
        euler_chi = v_chart - e_chart + f_chart

        bnd_edges = [(dsu.find(cu), dsu.find(cv)) for cu, cv in boundary_hes]
        bnd_verts = sorted({v for edge in bnd_edges for v in edge})
        if not bnd_edges:
            borders = 0
            manifold_boundary = True
        else:
            deg = {v: 0 for v in bnd_verts}
            idx_map = {v: idx for idx, v in enumerate(bnd_verts)}
            bnd_dsu = _DSU(len(bnd_verts))
            for su, sv in bnd_edges:
                deg[su] += 1
                deg[sv] += 1
                bnd_dsu.union(idx_map[su], idx_map[sv])
            manifold_boundary = all(d == 2 for d in deg.values())
            borders = len({bnd_dsu.find(i) for i in range(len(bnd_verts))})

        is_manifold = bool(manifold_interior and manifold_boundary)
        genus = None
        if orientable and is_manifold:
            two_g = 2 - euler_chi - borders
            if two_g >= 0 and two_g % 2 == 0:
                genus = two_g // 2

        is_disk = bool(orientable and is_manifold and borders == 1 and euler_chi == 1 and genus == 0)

        if not is_manifold:
            topo_class = "non_manifold"
        elif not orientable:
            topo_class = "non_orientable"
        elif borders == 0:
            topo_class = "closed_sphere" if genus == 0 else "closed_higher_genus"
        elif is_disk:
            topo_class = "disk"
        elif genus == 0 and borders == 2:
            topo_class = "annulus"
        elif genus == 0 and borders > 2:
            topo_class = "planar_with_holes"
        elif genus is not None and genus > 0:
            topo_class = "punctured_higher_genus"
        else:
            topo_class = "other"

        w_area = sum(face_areas[fi] for fi in f_list)
        if w_area > 1e-12:
            cx = sum(face_centroids[fi][0] * face_areas[fi] for fi in f_list) / w_area
            cy = sum(face_centroids[fi][1] * face_areas[fi] for fi in f_list) / w_area
            cz = sum(face_centroids[fi][2] * face_areas[fi] for fi in f_list) / w_area
        else:
            cx = sum(face_centroids[fi][0] for fi in f_list) / f_chart
            cy = sum(face_centroids[fi][1] for fi in f_list) / f_chart
            cz = sum(face_centroids[fi][2] for fi in f_list) / f_chart

        charts.append({
            "chart_id": cid,
            "face_count": f_chart,
            "face_ids": f_list,
            "V": v_chart,
            "E": e_chart,
            "F": f_chart,
            "euler_chi": euler_chi,
            "borders": borders,
            "orientable": orientable,
            "consistent_winding": consistent_winding,
            "manifold": is_manifold,
            "genus": genus,
            "is_disk": is_disk,
            "topology_class": topo_class,
            "world_area": _r(w_area, 6),
            "centroid_world": [_r(cx, 4), _r(cy, 4), _r(cz, 4)],
        })

    return charts, face_to_chart


def _seam_metric(mesh_data, cut_edge_set):
    verts = mesh_data["verts_world_vec"]
    edges = mesh_data["edges"]
    seam_len = 0.0
    for ei in cut_edge_set:
        v0, v1 = edges[ei]
        seam_len += (verts[v1] - verts[v0]).length
    surface_area = sum(mesh_data["face_areas"])
    ratio = seam_len / math.sqrt(surface_area) if surface_area > 1e-12 else 0.0
    return {
        "metric_id": "bab_meshquery.seam_ratio_v1",
        "definition": "total_seam_world_length / sqrt(total_surface_world_area)",
        "normalization": "scale_invariant",
        "value": round(ratio, 6),
        "seam_world_length": round(seam_len, 6),
        "surface_world_area": round(surface_area, 6),
    }


def _mirror_edges_info(mesh_data, edge_ids, axis="X", space="local", mirror_tolerance=0.002):
    ax = {"X": 0, "Y": 1, "Z": 2}.get(str(axis).upper(), 0)
    coords = mesh_data["verts_world"] if space == "world" else mesh_data["verts_local"]
    kd = KDTree(len(coords))
    for i, c in enumerate(coords):
        kd.insert(c, i)
    kd.balance()

    vert_pair_to_edge = {}
    for ei, (v0, v1) in enumerate(mesh_data["edges"]):
        key = (v0, v1) if v0 < v1 else (v1, v0)
        vert_pair_to_edge[key] = ei

    tol = float(mirror_tolerance)
    center_edges = 0
    matched = []
    unmatched = []
    mirror_edge_ids = []
    seen_mirror = set()

    for ei in edge_ids:
        v0, v1 = mesh_data["edges"][ei]
        c0 = coords[v0]
        c1 = coords[v1]
        mid_axis = (c0[ax] + c1[ax]) * 0.5
        if abs(mid_axis) <= tol:
            center_edges += 1
            continue
        p0 = list(c0)
        p0[ax] = -p0[ax]
        p1 = list(c1)
        p1[ax] = -p1[ax]
        _, m0, d0 = kd.find(p0)
        _, m1, d1 = kd.find(p1)
        if d0 > tol or d1 > tol or m0 == m1:
            unmatched.append(ei)
            continue
        key = (m0, m1) if m0 < m1 else (m1, m0)
        me = vert_pair_to_edge.get(key)
        if me is None:
            unmatched.append(ei)
        else:
            matched.append(ei)
            if me not in seen_mirror:
                seen_mirror.add(me)
                mirror_edge_ids.append(me)

    non_center = len(matched) + len(unmatched)
    coverage = (len(matched) / non_center) if non_center > 0 else 1.0
    return {
        "mirror_axis": axis,
        "mirror_space": space,
        "mirror_tolerance": tol,
        "input_edge_count": len(edge_ids),
        "center_edge_count": center_edges,
        "non_center_edge_count": non_center,
        "matched_edge_count": len(matched),
        "unmatched_edge_ids": unmatched[:50],
        "mirror_edge_ids": mirror_edge_ids,
        "mirror_coverage": round(coverage, 4),
        "asymmetric_warning": bool(non_center > 0 and coverage < 0.95),
    }


# ---------------------------------------------------------------- snapshot builder + SQLite index

def _assign_components_and_parts(mesh_data, part_annotations):
    faces = mesh_data["faces"]
    face_edges = mesh_data["face_loops_edges"]
    edge_link_faces = mesh_data["edge_link_faces"]
    face_mat_idx = mesh_data["face_mat_idx"]
    slot_materials = mesh_data["slot_materials"]
    face_sets = mesh_data["face_sets"]

    seen = set()
    comps = []
    for f0 in range(len(faces)):
        if f0 in seen:
            continue
        stack = [f0]
        seen.add(f0)
        group = []
        while stack:
            fi = stack.pop()
            group.append(fi)
            for ei in face_edges[fi]:
                for g in edge_link_faces[ei]:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
        group.sort()
        comps.append(group)
    comps.sort(key=lambda g: (-len(g), g[0]))
    face_comp = [0] * len(faces)
    for cid, grp in enumerate(comps):
        for fi in grp:
            face_comp[fi] = cid

    ann = part_annotations if isinstance(part_annotations, dict) else {}
    explicit_face_map = {}
    for label, fids in (ann.get("face_ids") or {}).items():
        if isinstance(fids, list):
            for fi in fids:
                explicit_face_map[int(fi)] = str(label)
    for fi_str, label in (ann.get("by_face") or {}).items():
        explicit_face_map[int(fi_str)] = str(label)
    mat_ann = {str(k): str(v) for k, v in (ann.get("material_names") or {}).items()}
    fs_ann = {int(k): str(v) for k, v in (ann.get("face_sets") or {}).items()}
    has_multiple_mats = len({m for m in face_mat_idx}) > 1

    face_parts = []
    face_origins = []
    face_confidences = []
    for fi in range(len(faces)):
        mslot = face_mat_idx[fi]
        mname = slot_materials[mslot] if 0 <= mslot < len(slot_materials) else ""
        fs_val = face_sets[fi]
        if fi in explicit_face_map:
            face_parts.append(explicit_face_map[fi])
            face_origins.append("user")
            face_confidences.append(1.0)
        elif fs_val in fs_ann:
            face_parts.append(fs_ann[fs_val])
            face_origins.append("user")
            face_confidences.append(0.95)
        elif mname and mname in mat_ann:
            face_parts.append(mat_ann[mname])
            face_origins.append("user")
            face_confidences.append(0.95)
        elif fs_val != 0:
            face_parts.append(f"faceset_{fs_val}")
            face_origins.append("face_set")
            face_confidences.append(0.8)
        elif mname and (has_multiple_mats or len(slot_materials) > 1 or mname):
            face_parts.append(f"mat:{mname}")
            face_origins.append("material_slot")
            face_confidences.append(0.5)
        else:
            face_parts.append(f"component_{face_comp[fi]}")
            face_origins.append("connected_component")
            face_confidences.append(0.7)

    return face_comp, face_parts, face_origins, face_confidences, len(comps)


def _edge_is_uv_seam(mesh_data, ei, tol=1e-5):
    if not mesh_data["uv_layer"]:
        return False
    faces = mesh_data["faces"]
    face_edges = mesh_data["face_loops_edges"]
    face_uvs = mesh_data["face_loop_uvs"]
    link_fs = mesh_data["edge_link_faces"][ei]
    if len(link_fs) != 2:
        return False
    uvs_by_vert = {}
    for fi in link_fs:
        fverts = faces[fi]
        fedges = face_edges[fi]
        nf = len(fverts)
        for k in range(nf):
            if fedges[k] == ei:
                u0 = face_uvs[fi][k]
                u1 = face_uvs[fi][(k + 1) % nf]
                v0 = fverts[k]
                v1 = fverts[(k + 1) % nf]
                uvs_by_vert.setdefault(v0, []).append(u0)
                uvs_by_vert.setdefault(v1, []).append(u1)
    for pairs in uvs_by_vert.values():
        if len(pairs) >= 2:
            ax, ay = pairs[0]
            for bx, by in pairs[1:]:
                if abs(ax - bx) > tol or abs(ay - by) > tol:
                    return True
    return False


def _build_sqlite_index(mesh_data, face_comp, face_parts, face_origins, face_confidences, face_to_chart):
    verts_world = mesh_data["verts_world"]
    verts_world_vec = mesh_data["verts_world_vec"]
    if verts_world:
        xs = [c[0] for c in verts_world]
        ys = [c[1] for c in verts_world]
        zs = [c[2] for c in verts_world]
        bmin = (min(xs), min(ys), min(zs))
        bmax = (max(xs), max(ys), max(zs))
    else:
        bmin = (0.0, 0.0, 0.0)
        bmax = (0.0, 0.0, 0.0)
    spans = (max(bmax[0] - bmin[0], 1e-9), max(bmax[1] - bmin[1], 1e-9), max(bmax[2] - bmin[2], 1e-9))
    bbox_diag = math.sqrt(sum((bmax[i] - bmin[i]) ** 2 for i in range(3)))

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE verts (
            id INTEGER PRIMARY KEY,
            x REAL, y REAL, z REAL,
            rel_x REAL, rel_y REAL, rel_z REAL,
            selected INTEGER
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY,
            vert_count INTEGER,
            is_quad INTEGER, is_tri INTEGER, is_ngon INTEGER,
            world_area REAL,
            cx REAL, cy REAL, cz REAL,
            rel_x REAL, rel_y REAL, rel_z REAL,
            nx REAL, ny REAL, nz REAL,
            material_slot INTEGER,
            material_name TEXT,
            face_set INTEGER,
            component_id INTEGER,
            part_label TEXT,
            part_origin TEXT,
            part_confidence REAL,
            chart_id INTEGER,
            selected INTEGER
        );
        CREATE TABLE edges (
            id INTEGER PRIMARY KEY,
            v0 INTEGER, v1 INTEGER,
            world_length REAL,
            mid_x REAL, mid_y REAL, mid_z REAL,
            rel_x REAL, rel_y REAL, rel_z REAL,
            nx REAL, ny REAL, nz REAL,
            dihedral_deg REAL,
            is_seam INTEGER,
            is_boundary INTEGER,
            is_non_manifold INTEGER,
            is_sharp INTEGER,
            is_material_boundary INTEGER,
            is_part_boundary INTEGER,
            is_faceset_boundary INTEGER,
            is_uv_seam INTEGER,
            link_face_count INTEGER,
            component_id INTEGER,
            part_label_a TEXT,
            part_label_b TEXT,
            material_slot_a INTEGER,
            material_slot_b INTEGER,
            face_set_a INTEGER,
            face_set_b INTEGER,
            selected INTEGER
        );
        CREATE TABLE edge_faces (
            edge_id INTEGER,
            face_id INTEGER,
            PRIMARY KEY (edge_id, face_id)
        );
        CREATE INDEX idx_faces_part ON faces(part_label);
        CREATE INDEX idx_faces_comp ON faces(component_id);
        CREATE INDEX idx_faces_chart ON faces(chart_id);
        CREATE INDEX idx_edges_comp ON edges(component_id);
        CREATE INDEX idx_edges_seam ON edges(is_seam);
        CREATE INDEX idx_edges_part ON edges(part_label_a, part_label_b);
    """)

    vert_rows = []
    vert_sel = mesh_data["vert_selected"]
    for vi, (x, y, z) in enumerate(verts_world):
        vert_rows.append((
            vi, x, y, z,
            (x - bmin[0]) / spans[0],
            (y - bmin[1]) / spans[1],
            (z - bmin[2]) / spans[2],
            int(vert_sel[vi]),
        ))
    cur.executemany("INSERT INTO verts VALUES (?,?,?,?,?,?,?,?)", vert_rows)

    slot_materials = mesh_data["slot_materials"]
    face_rows = []
    for fi, fverts in enumerate(mesh_data["faces"]):
        nv = len(fverts)
        cx, cy, cz = mesh_data["face_centroids"][fi]
        n = mesh_data["face_normals"][fi]
        ms = mesh_data["face_mat_idx"][fi]
        mname = slot_materials[ms] if 0 <= ms < len(slot_materials) else ""
        face_rows.append((
            fi, nv,
            int(nv == 4), int(nv == 3), int(nv > 4),
            mesh_data["face_areas"][fi],
            cx, cy, cz,
            (cx - bmin[0]) / spans[0],
            (cy - bmin[1]) / spans[1],
            (cz - bmin[2]) / spans[2],
            float(n.x), float(n.y), float(n.z),
            ms, mname, mesh_data["face_sets"][fi],
            face_comp[fi], face_parts[fi], face_origins[fi], face_confidences[fi],
            face_to_chart.get(fi, -1),
            int(mesh_data["face_selected"][fi]),
        ))
    cur.executemany("INSERT INTO faces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", face_rows)

    edge_rows = []
    ef_rows = []
    edge_lengths = []
    edge_normals = []
    edge_dihedrals = []

    for ei, (v0, v1) in enumerate(mesh_data["edges"]):
        p0 = verts_world_vec[v0]
        p1 = verts_world_vec[v1]
        elen = float((p1 - p0).length)
        mid = (p0 + p1) * 0.5
        lfs = mesh_data["edge_link_faces"][ei]
        n_lf = len(lfs)
        e_norm = Vector((0.0, 0.0, 0.0))
        for fi in lfs:
            e_norm += mesh_data["face_normals"][fi]
        if e_norm.length > 1e-12:
            e_norm.normalize()

        if n_lf == 2:
            n0 = mesh_data["face_normals"][lfs[0]]
            n1 = mesh_data["face_normals"][lfs[1]]
            dih = math.degrees(n0.angle(n1, 0.0)) if (n0.length > 1e-12 and n1.length > 1e-12) else 0.0
        else:
            dih = 0.0

        fa = lfs[0] if n_lf >= 1 else -1
        fb = lfs[1] if n_lf >= 2 else fa
        comp = face_comp[fa] if fa >= 0 else -1
        pa = face_parts[fa] if fa >= 0 else ""
        pb = face_parts[fb] if fb >= 0 else pa
        ma = mesh_data["face_mat_idx"][fa] if fa >= 0 else -1
        mb = mesh_data["face_mat_idx"][fb] if fb >= 0 else ma
        fsa = mesh_data["face_sets"][fa] if fa >= 0 else 0
        fsb = mesh_data["face_sets"][fb] if fb >= 0 else fsa

        edge_lengths.append(elen)
        edge_normals.append(e_norm)
        edge_dihedrals.append(dih)

        edge_rows.append((
            ei, v0, v1, elen,
            float(mid.x), float(mid.y), float(mid.z),
            (float(mid.x) - bmin[0]) / spans[0],
            (float(mid.y) - bmin[1]) / spans[1],
            (float(mid.z) - bmin[2]) / spans[2],
            float(e_norm.x), float(e_norm.y), float(e_norm.z),
            dih,
            int(mesh_data["edge_seam"][ei]),
            int(n_lf == 1),
            int(n_lf > 2),
            int(mesh_data["edge_sharp"][ei]),
            int(n_lf >= 2 and ma != mb),
            int(n_lf >= 2 and pa != pb),
            int(n_lf >= 2 and fsa != fsb),
            int(_edge_is_uv_seam(mesh_data, ei)),
            n_lf,
            comp, pa, pb, ma, mb, fsa, fsb,
            int(mesh_data["edge_selected"][ei]),
        ))
        for fi in lfs:
            ef_rows.append((ei, fi))

    cur.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", edge_rows)
    cur.executemany("INSERT INTO edge_faces VALUES (?,?)", ef_rows)
    conn.commit()
    return conn, bmin, bmax, bbox_diag, edge_lengths, edge_normals, edge_dihedrals


# ---------------------------------------------------------------- baseline UV evaluation (in-process, read-only)

def _evaluate_existing_uv_baseline(mesh_data, cut_edge_set, max_pair_checks=200000):
    """Evaluate the snapshot's existing UV layer without spawning Blender or mutating anything."""
    if not mesh_data["uv_layer"]:
        return {"available": False, "reason": "no_uv_layer"}

    verts = mesh_data["verts_world_vec"]
    faces = mesh_data["faces"]
    face_edges = mesh_data["face_loops_edges"]
    face_uvs = mesh_data["face_loop_uvs"]

    from .mesh_query_unwrap_worker import _area2, _clip_tri2, _weighted_percentile

    # Also partition by UV discontinuity seams if cut_edge_set matches current seams, or use current seams
    all_stretch = []
    all_conf = []
    total_uv_area = 0.0
    total_world_area = 0.0
    pos_tris = 0
    neg_tris = 0
    bad2_area = 0.0
    tris_2d = []

    charts, face_to_chart = _compute_chart_topology(mesh_data, cut_edge_set)

    for chart in charts:
        ms = []
        for fi in chart["face_ids"]:
            fverts = faces[fi]
            uvs = face_uvs[fi]
            if len(fverts) < 3 or len(uvs) != len(fverts):
                continue
            p0 = verts[fverts[0]]
            u0 = uvs[0]
            for k in range(1, len(fverts) - 1):
                p1 = verts[fverts[k]]
                p2 = verts[fverts[k + 1]]
                e1 = p1 - p0
                e2 = p2 - p0
                cr = e1.cross(e2)
                a3 = cr.length * 0.5
                if a3 < 1e-12:
                    continue
                x = e1.normalized()
                n = cr.normalized()
                y = n.cross(x)
                q1x = e1.dot(x)
                q2x = e2.dot(x)
                q2y = e2.dot(y)
                du1x = uvs[k][0] - u0[0]
                du1y = uvs[k][1] - u0[1]
                du2x = uvs[k + 1][0] - u0[0]
                du2y = uvs[k + 1][1] - u0[1]
                au = (du1x * du2y - du1y * du2x) * 0.5
                det = q1x * q2y
                if abs(det) < 1e-14:
                    continue
                a = du1x / q1x if abs(q1x) > 1e-14 else 0.0
                b = (du2x - a * q2x) / q2y
                c = du1y / q1x if abs(q1x) > 1e-14 else 0.0
                d = (du2y - c * q2x) / q2y
                t1 = a * a + b * b + c * c + d * d
                dt = abs(a * d - b * c)
                r = math.sqrt(max(0.0, t1 * t1 - 4.0 * dt * dt))
                s1 = math.sqrt(max(0.0, (t1 + r) * 0.5))
                s2 = math.sqrt(max(1e-18, (t1 - r) * 0.5))
                conf = min(1e6, s1 / s2)
                ms.append((a3, au, conf))

                tri2 = (uvs[0], uvs[k], uvs[k + 1])
                if all(math.isfinite(val) for pt in tri2 for val in pt) and _area2(tri2) > 1e-12:
                    xs = (tri2[0][0], tri2[1][0], tri2[2][0])
                    ys = (tri2[0][1], tri2[1][1], tri2[2][1])
                    tris_2d.append({
                        "poly": fi,
                        "chart": chart["chart_id"],
                        "uv": tri2,
                        "bbox": (min(xs), min(ys), max(xs), max(ys)),
                    })

        a3_c = sum(m[0] for m in ms)
        au_c = sum(abs(m[1]) for m in ms)
        total_world_area += a3_c
        total_uv_area += au_c
        if a3_c <= 0.0 or au_c <= 1e-12:
            continue
        scale = au_c / a3_c
        c_pos = 0
        c_neg = 0
        for tri_a3, tri_au, conf in ms:
            r = abs(tri_au) / max(tri_a3, 1e-18) / max(scale, 1e-18)
            k = min(1e6, max(r, 1.0 / max(r, 1e-18)))
            all_stretch.append((k, tri_a3))
            all_conf.append((conf, tri_a3))
            if k > 2.0:
                bad2_area += tri_a3
            if tri_au > 1e-14:
                c_pos += 1
            elif tri_au < -1e-14:
                c_neg += 1
        pos_tris += min(c_pos, c_neg)  # count foldover
        neg_tris += (c_pos + c_neg)

    overlap_area = 0.0
    checks = 0
    truncated = False
    if tris_2d:
        for i in range(len(tris_2d)):
            ti = tris_2d[i]
            bi = ti["bbox"]
            for j in range(i + 1, len(tris_2d)):
                tj = tris_2d[j]
                if ti["poly"] == tj["poly"]:
                    continue
                bj = tj["bbox"]
                if bi[2] <= bj[0] + 1e-12 or bj[2] <= bi[0] + 1e-12:
                    continue
                if bi[3] <= bj[1] + 1e-12 or bj[3] <= bi[1] + 1e-12:
                    continue
                checks += 1
                if checks > max_pair_checks:
                    truncated = True
                    break
                area = _area2(_clip_tri2(ti["uv"], tj["uv"]))
                if area > 1e-10:
                    overlap_area += area
            if truncated:
                break

    return {
        "available": True,
        "uv_layer": mesh_data["uv_layer"],
        "chart_count": len(charts),
        "closed_charts": sum(1 for c in charts if c["borders"] == 0),
        "total_uv_area": round(total_uv_area, 6),
        "total_world_area": round(total_world_area, 6),
        "area_stretch_mean": round(sum(w * v for v, w in all_stretch) / total_world_area, 4) if all_stretch and total_world_area > 0 else 0.0,
        "area_stretch_p95": round(_weighted_percentile(all_stretch, 0.95), 4) if all_stretch else 0.0,
        "conformal_mean": round(sum(w * v for v, w in all_conf) / total_world_area, 4) if all_conf and total_world_area > 0 else 0.0,
        "conformal_p95": round(_weighted_percentile(all_conf, 0.95), 4) if all_conf else 0.0,
        "bad2_area_share": round(bad2_area / total_world_area, 4) if total_world_area > 0 else 1.0,
        "foldover_tris": pos_tris,
        "overlap_area": round(overlap_area, 8),
        "overlap_ratio": round(overlap_area / max(total_uv_area, 1e-12), 6) if total_uv_area > 0 else 0.0,
        "overlap_truncated": truncated,
    }


# ---------------------------------------------------------------- tool 1: mesh_snapshot

def mesh_snapshot(object_id, source="authored", uv_layer="", part_annotations=None):
    request_id = _request()
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found in active scene", {}, request_id)
    try:
        mesh_data = _read_mesh_data(obj, source=source, uv_layer=uv_layer)
    except ToolError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)

    current_seams = {ei for ei, s in enumerate(mesh_data["edge_seam"]) if s}
    face_comp, face_parts, face_origins, face_confidences, comp_count = _assign_components_and_parts(
        mesh_data, part_annotations
    )
    charts, face_to_chart = _compute_chart_topology(mesh_data, current_seams)
    conn, bmin, bmax, bbox_diag, edge_lengths, edge_normals, edge_dihedrals = _build_sqlite_index(
        mesh_data, face_comp, face_parts, face_origins, face_confidences, face_to_chart
    )

    part_groups = {}
    slot_materials = mesh_data["slot_materials"]
    for fi in range(len(mesh_data["faces"])):
        pl = face_parts[fi]
        entry = part_groups.get(pl)
        if entry is None:
            entry = {
                "part_label": pl,
                "origin": face_origins[fi],
                "confidence": face_confidences[fi],
                "face_count": 0,
                "world_area": 0.0,
                "component_ids": set(),
                "materials": set(),
            }
            part_groups[pl] = entry
        entry["face_count"] += 1
        entry["world_area"] += mesh_data["face_areas"][fi]
        entry["component_ids"].add(face_comp[fi])
        ms = mesh_data["face_mat_idx"][fi]
        if 0 <= ms < len(slot_materials) and slot_materials[ms]:
            entry["materials"].add(slot_materials[ms])

    parts_summary = [
        {
            "part_label": v["part_label"],
            "origin": v["origin"],
            "confidence": v["confidence"],
            "face_count": v["face_count"],
            "world_area": _r(v["world_area"], 6),
            "component_ids": sorted(v["component_ids"]),
            "materials": sorted(v["materials"]),
        }
        for v in sorted(part_groups.values(), key=lambda x: (-x["face_count"], x["part_label"]))
    ]

    snapshot_id = "mq_" + uuid.uuid4().hex[:12]
    snap_record = {
        "snapshot_id": snapshot_id,
        "created_at": time.time(),
        "object_name": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "source": source,
        "uv_layer": mesh_data["uv_layer"],
        "commit_eligible": mesh_data["commit_eligible"],
        "hashes": mesh_data["hashes"],
        "mesh_data": mesh_data,
        "face_comp": face_comp,
        "face_parts": face_parts,
        "face_origins": face_origins,
        "bmin": bmin,
        "bmax": bmax,
        "bbox_diag": bbox_diag,
        "edge_lengths": edge_lengths,
        "edge_normals": edge_normals,
        "edge_dihedrals": edge_dihedrals,
        "current_seams": current_seams,
        "charts": charts,
        "db": conn,
    }
    _SNAPSHOTS[snapshot_id] = snap_record
    _SNAPSHOTS.move_to_end(snapshot_id)
    while len(_SNAPSHOTS) > MAX_SNAPSHOTS:
        _, evicted = _SNAPSHOTS.popitem(last=False)
        try:
            evicted["db"].close()
        except Exception:
            pass

    faces = mesh_data["faces"]
    n_quads = sum(1 for f in faces if len(f) == 4)
    n_tris = sum(1 for f in faces if len(f) == 3)
    n_ngons = sum(1 for f in faces if len(f) > 4)
    seam_metric = _seam_metric(mesh_data, current_seams)

    data = {
        "snapshot_id": snapshot_id,
        "object": obj.name,
        "object_session_uid": getattr(obj, "session_uid", None),
        "source": source,
        "mode_at_read": mesh_data["mode_at_read"],
        "commit_eligible": mesh_data["commit_eligible"],
        "hashes": mesh_data["hashes"],
        "revision": _revision_hint(),
        "counts": {
            "verts": len(mesh_data["verts_world"]),
            "edges": len(mesh_data["edges"]),
            "faces": len(faces),
            "quads": n_quads,
            "tris": n_tris,
            "ngons": n_ngons,
            "quad_ratio": round(n_quads / len(faces), 4) if faces else 0.0,
            "components": comp_count,
            "current_seam_edges": len(current_seams),
            "charts": len(charts),
        },
        "bounds_world": {
            "min": [_r(c, 4) for c in bmin],
            "max": [_r(c, 4) for c in bmax],
            "diagonal": _r(bbox_diag, 5),
        },
        "uv_layer": mesh_data["uv_layer"],
        "uv_layers": mesh_data["uv_layers"],
        "seam_metric": seam_metric,
        "parts": parts_summary[:40],
        "charts": [{k: v for k, v in c.items() if k != "face_ids"} for c in charts[:24]],
        "tables": {
            "edges": "edges(id, world_length, rel_x/y/z, dihedral_deg, is_seam, is_boundary, is_sharp, is_part_boundary, is_material_boundary, is_faceset_boundary, is_uv_seam, component_id, part_label_a, part_label_b, selected)",
            "faces": "faces(id, vert_count, is_quad, is_tri, is_ngon, world_area, rel_x/y/z, nx/ny/nz, material_slot, material_name, face_set, component_id, part_label, chart_id, selected)",
        },
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- tool 2: mesh_query

_EDGE_ORDERS = {
    "id_asc": "id ASC",
    "id_desc": "id DESC",
    "length_asc": "world_length ASC, id ASC",
    "length_desc": "world_length DESC, id ASC",
    "dihedral_desc": "dihedral_deg DESC, id ASC",
    "rel_z_asc": "rel_z ASC, id ASC",
    "rel_z_desc": "rel_z DESC, id ASC",
}

_FACE_ORDERS = {
    "id_asc": "id ASC",
    "id_desc": "id DESC",
    "area_asc": "world_area ASC, id ASC",
    "area_desc": "world_area DESC, id ASC",
    "rel_z_asc": "rel_z ASC, id ASC",
    "rel_z_desc": "rel_z DESC, id ASC",
}


def _add_int_in(clauses, params, col, val):
    items = [int(v) for v in (val if isinstance(val, list) else [val])]
    if not items:
        clauses.append("1=0")
        return
    placeholders = ",".join("?" for _ in items)
    clauses.append(f"{col} IN ({placeholders})")
    params.extend(items)


def _add_not_int_in(clauses, params, col, val):
    items = [int(v) for v in (val if isinstance(val, list) else [val])]
    if not items:
        return
    placeholders = ",".join("?" for _ in items)
    clauses.append(f"{col} NOT IN ({placeholders})")
    params.extend(items)


def mesh_query(
    snapshot_id,
    target="edges",
    filters=None,
    order_by="id_asc",
    limit=200,
    include_rows=False,
    overlay=False,
    overlay_layer="mesh_query",
    overlay_color=None,
):
    request_id = _request()
    snap = _SNAPSHOTS.get(str(snapshot_id))
    if snap is None:
        return _error("SNAPSHOT_NOT_FOUND", f"Snapshot '{snapshot_id}' not found", {}, request_id)
    obj, err_code, err_msg, warnings = _verify_live_snapshot(snap, require_geometry=False)
    if err_code is not None:
        return _error(err_code, err_msg, {"snapshot_id": snapshot_id}, request_id)

    order_map = _EDGE_ORDERS if target == "edges" else _FACE_ORDERS
    if order_by not in order_map:
        return _error("INVALID_INPUT", f"order_by '{order_by}' is not supported for target '{target}'", {"allowed": sorted(order_map)}, request_id)
    order_sql = order_map[order_by]
    limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
    flt = filters if isinstance(filters, dict) else {}

    clauses = ["1=1"]
    params = []

    if "component_id" in flt:
        _add_int_in(clauses, params, "component_id", flt["component_id"])
    for axis in ("rel_x", "rel_y", "rel_z"):
        if axis in flt and isinstance(flt[axis], dict):
            rng = flt[axis]
            if "min" in rng:
                clauses.append(f"{axis} >= ?")
                params.append(float(rng["min"]))
            if "max" in rng:
                clauses.append(f"{axis} <= ?")
                params.append(float(rng["max"]))
    if "world_box" in flt and isinstance(flt["world_box"], dict):
        wb = flt["world_box"]
        cx_col, cy_col, cz_col = ("mid_x", "mid_y", "mid_z") if target == "edges" else ("cx", "cy", "cz")
        if "min" in wb and len(wb["min"]) == 3:
            clauses.append(f"{cx_col} >= ? AND {cy_col} >= ? AND {cz_col} >= ?")
            params.extend([float(wb["min"][0]), float(wb["min"][1]), float(wb["min"][2])])
        if "max" in wb and len(wb["max"]) == 3:
            clauses.append(f"{cx_col} <= ? AND {cy_col} <= ? AND {cz_col} <= ?")
            params.extend([float(wb["max"][0]), float(wb["max"][1]), float(wb["max"][2])])
    if "selected" in flt:
        clauses.append("selected = ?")
        params.append(int(bool(flt["selected"])))
    if "normal_dot" in flt and isinstance(flt["normal_dot"], dict):
        nd = flt["normal_dot"]
        dvec = Vector(tuple(float(v) for v in nd["dir"]))
        if dvec.length > 1e-12:
            dvec.normalize()
            dot_expr = "(nx * ? + ny * ? + nz * ?)"
            if "min" in nd:
                clauses.append(f"{dot_expr} >= ?")
                params.extend([dvec.x, dvec.y, dvec.z, float(nd["min"])])
            if "max" in nd:
                clauses.append(f"{dot_expr} <= ?")
                params.extend([dvec.x, dvec.y, dvec.z, float(nd["max"])])

    if target == "edges":
        if "material_slot" in flt:
            items = [int(v) for v in (flt["material_slot"] if isinstance(flt["material_slot"], list) else [flt["material_slot"]])]
            if not items:
                clauses.append("1=0")
            else:
                ph = ",".join("?" for _ in items)
                clauses.append(f"(material_slot_a IN ({ph}) OR material_slot_b IN ({ph}))")
                params.extend(items)
                params.extend(items)
        if "part_label" in flt:
            lbl = str(flt["part_label"])
            clauses.append("(part_label_a = ? OR part_label_b = ?)")
            params.extend([lbl, lbl])
        if "part_labels" in flt and isinstance(flt["part_labels"], list):
            lbls = [str(v) for v in flt["part_labels"]]
            if not lbls:
                clauses.append("1=0")
            else:
                ph = ",".join("?" for _ in lbls)
                clauses.append(f"(part_label_a IN ({ph}) AND part_label_b IN ({ph}))")
                params.extend(lbls)
                params.extend(lbls)
        if "include_part_pair" in flt and isinstance(flt["include_part_pair"], list) and len(flt["include_part_pair"]) == 2:
            pa, pb = str(flt["include_part_pair"][0]), str(flt["include_part_pair"][1])
            clauses.append("((part_label_a = ? AND part_label_b = ?) OR (part_label_a = ? AND part_label_b = ?))")
            params.extend([pa, pb, pb, pa])
        if "face_set" in flt:
            items = [int(v) for v in (flt["face_set"] if isinstance(flt["face_set"], list) else [flt["face_set"]])]
            if items:
                ph = ",".join("?" for _ in items)
                clauses.append(f"(face_set_a IN ({ph}) OR face_set_b IN ({ph}))")
                params.extend(items)
                params.extend(items)
        for flag in ("is_seam", "is_boundary", "is_non_manifold", "is_sharp",
                     "is_material_boundary", "is_part_boundary", "is_faceset_boundary", "is_uv_seam"):
            if flag in flt:
                clauses.append(f"{flag} = ?")
                params.append(int(bool(flt[flag])))
        if "min_dihedral_deg" in flt:
            clauses.append("dihedral_deg >= ?")
            params.append(float(flt["min_dihedral_deg"]))
        if "max_dihedral_deg" in flt:
            clauses.append("dihedral_deg <= ?")
            params.append(float(flt["max_dihedral_deg"]))
        if "min_length" in flt:
            clauses.append("world_length >= ?")
            params.append(float(flt["min_length"]))
        if "max_length" in flt:
            clauses.append("world_length <= ?")
            params.append(float(flt["max_length"]))
        if "exclude_edge_ids" in flt:
            _add_not_int_in(clauses, params, "id", flt["exclude_edge_ids"])
        if "exclude_face_ids" in flt and flt["exclude_face_ids"]:
            ex_f = [int(v) for v in flt["exclude_face_ids"]]
            ph = ",".join("?" for _ in ex_f)
            clauses.append(f"id NOT IN (SELECT edge_id FROM edge_faces WHERE face_id IN ({ph}))")
            params.extend(ex_f)
    else:
        if "material_slot" in flt:
            _add_int_in(clauses, params, "material_slot", flt["material_slot"])
        if "material_name" in flt:
            items = [str(v) for v in (flt["material_name"] if isinstance(flt["material_name"], list) else [flt["material_name"]])]
            if items:
                ph = ",".join("?" for _ in items)
                clauses.append(f"material_name IN ({ph})")
                params.extend(items)
        if "part_label" in flt:
            clauses.append("part_label = ?")
            params.append(str(flt["part_label"]))
        if "part_labels" in flt and isinstance(flt["part_labels"], list):
            lbls = [str(v) for v in flt["part_labels"]]
            if not lbls:
                clauses.append("1=0")
            else:
                ph = ",".join("?" for _ in lbls)
                clauses.append(f"part_label IN ({ph})")
                params.extend(lbls)
        if "face_set" in flt:
            _add_int_in(clauses, params, "face_set", flt["face_set"])
        if "chart_id" in flt:
            _add_int_in(clauses, params, "chart_id", flt["chart_id"])
        for flag in ("is_quad", "is_tri", "is_ngon"):
            if flag in flt:
                clauses.append(f"{flag} = ?")
                params.append(int(bool(flt[flag])))
        if "min_area" in flt:
            clauses.append("world_area >= ?")
            params.append(float(flt["min_area"]))
        if "max_area" in flt:
            clauses.append("world_area <= ?")
            params.append(float(flt["max_area"]))
        if "exclude_face_ids" in flt:
            _add_not_int_in(clauses, params, "id", flt["exclude_face_ids"])

    where_sql = " AND ".join(clauses)
    conn = snap["db"]
    cur = conn.cursor()

    if target == "edges":
        agg = cur.execute(
            f"SELECT COUNT(*) AS n, COALESCE(SUM(world_length), 0.0) AS total_len, "
            f"MIN(mid_x) AS min_x, MIN(mid_y) AS min_y, MIN(mid_z) AS min_z, "
            f"MAX(mid_x) AS max_x, MAX(mid_y) AS max_y, MAX(mid_z) AS max_z "
            f"FROM edges WHERE {where_sql}",
            params,
        ).fetchone()
        rows_raw = cur.execute(
            f"SELECT id, v0, v1, world_length, mid_x, mid_y, mid_z, rel_x, rel_y, rel_z, "
            f"dihedral_deg, is_seam, is_boundary, is_sharp, is_part_boundary, is_material_boundary, "
            f"component_id, part_label_a, part_label_b FROM edges WHERE {where_sql} "
            f"ORDER BY {order_sql} LIMIT ?",
            [*params, limit],
        ).fetchall()
        ids = [int(r["id"]) for r in rows_raw]
        row_cap = limit if include_rows else min(limit, MAX_SAMPLE_ROWS)
        rows = [
            {
                "id": int(r["id"]),
                "verts": [int(r["v0"]), int(r["v1"])],
                "world_length": _r(r["world_length"], 5),
                "mid_world": [_r(r["mid_x"], 4), _r(r["mid_y"], 4), _r(r["mid_z"], 4)],
                "rel": [_r(r["rel_x"], 3), _r(r["rel_y"], 3), _r(r["rel_z"], 3)],
                "dihedral_deg": _r(r["dihedral_deg"], 2),
                "is_seam": bool(r["is_seam"]),
                "is_boundary": bool(r["is_boundary"]),
                "is_sharp": bool(r["is_sharp"]),
                "is_part_boundary": bool(r["is_part_boundary"]),
                "is_material_boundary": bool(r["is_material_boundary"]),
                "component_id": int(r["component_id"]),
                "parts": [r["part_label_a"], r["part_label_b"]],
            }
            for r in rows_raw[:row_cap]
        ]
        agg_payload = {
            "total_world_length": _r(agg["total_len"], 5),
            "world_min": [_r(agg["min_x"], 4), _r(agg["min_y"], 4), _r(agg["min_z"], 4)] if agg["n"] else None,
            "world_max": [_r(agg["max_x"], 4), _r(agg["max_y"], 4), _r(agg["max_z"], 4)] if agg["n"] else None,
        }
    else:
        agg = cur.execute(
            f"SELECT COUNT(*) AS n, COALESCE(SUM(world_area), 0.0) AS total_area, "
            f"MIN(cx) AS min_x, MIN(cy) AS min_y, MIN(cz) AS min_z, "
            f"MAX(cx) AS max_x, MAX(cy) AS max_y, MAX(cz) AS max_z "
            f"FROM faces WHERE {where_sql}",
            params,
        ).fetchone()
        rows_raw = cur.execute(
            f"SELECT id, vert_count, world_area, cx, cy, cz, rel_x, rel_y, rel_z, "
            f"material_slot, material_name, face_set, component_id, part_label, chart_id "
            f"FROM faces WHERE {where_sql} ORDER BY {order_sql} LIMIT ?",
            [*params, limit],
        ).fetchall()
        ids = [int(r["id"]) for r in rows_raw]
        row_cap = limit if include_rows else min(limit, MAX_SAMPLE_ROWS)
        rows = [
            {
                "id": int(r["id"]),
                "vert_count": int(r["vert_count"]),
                "world_area": _r(r["world_area"], 6),
                "centroid_world": [_r(r["cx"], 4), _r(r["cy"], 4), _r(r["cz"], 4)],
                "rel": [_r(r["rel_x"], 3), _r(r["rel_y"], 3), _r(r["rel_z"], 3)],
                "material_slot": int(r["material_slot"]),
                "material_name": r["material_name"],
                "face_set": int(r["face_set"]),
                "component_id": int(r["component_id"]),
                "part_label": r["part_label"],
                "chart_id": int(r["chart_id"]),
            }
            for r in rows_raw[:row_cap]
        ]
        agg_payload = {
            "total_world_area": _r(agg["total_area"], 6),
            "world_min": [_r(agg["min_x"], 4), _r(agg["min_y"], 4), _r(agg["min_z"], 4)] if agg["n"] else None,
            "world_max": [_r(agg["max_x"], 4), _r(agg["max_y"], 4), _r(agg["max_z"], 4)] if agg["n"] else None,
        }

    total_matched = int(agg["n"])
    overlay_receipt = None
    if overlay and ids:
        kw = {"layer": str(overlay_layer or "mesh_query"), "object": obj.name}
        if overlay_color is not None:
            if target == "edges":
                kw["color"] = overlay_color
            else:
                kw["face_color"] = overlay_color
        if target == "edges":
            kw["edges"] = ids
        else:
            kw["faces"] = ids
        overlay_receipt = agent_desk.overlay_draw(**kw)

    data = {
        "snapshot_id": snapshot_id,
        "object": obj.name,
        "target": target,
        "warnings": warnings,
        "total_matched": total_matched,
        "returned_count": len(ids),
        "truncated": bool(total_matched > len(ids)),
        "ids": ids,
        "aggregates": agg_payload,
        "rows": rows,
        "rows_included": len(rows),
        "overlay": overlay_receipt,
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- tool 3: mesh_path_candidates

def _edge_unit_dir(verts_world_vec, v_from, v_to):
    d = verts_world_vec[v_to] - verts_world_vec[v_from]
    if d.length > 1e-12:
        d.normalize()
    return d


def _run_dijkstra_path(
    n_verts,
    edges,
    adj,
    allowed_edges,
    base_costs,
    edge_mult,
    verts_world_vec,
    start_v,
    end_v,
    turn_weight,
    use_turn_state,
):
    """Find shortest weighted path between start_v and end_v. Returns edge list or None."""
    if start_v == end_v:
        return []
    if use_turn_state and turn_weight > 0.0:
        dist = {(start_v, -1): 0.0}
        prev = {}
        pq = [(0.0, start_v, -1)]
        best_goal = None
        while pq:
            d, u, pe = heapq.heappop(pq)
            state = (u, pe)
            if d > dist.get(state, float("inf")):
                continue
            if u == end_v:
                best_goal = state
                break
            d_prev = None
            if pe != -1:
                pu = edges[pe][0] if edges[pe][1] == u else edges[pe][1]
                d_prev = _edge_unit_dir(verts_world_vec, pu, u)
            for ei, v in adj[u]:
                if ei not in allowed_edges:
                    continue
                step_cost = base_costs[ei] * edge_mult[ei]
                if d_prev is not None:
                    d_next = _edge_unit_dir(verts_world_vec, u, v)
                    turn = max(0.0, (1.0 - max(-1.0, min(1.0, d_prev.dot(d_next)))) * 0.5)
                    step_cost += turn_weight * turn
                nd = d + step_cost
                nxt_state = (v, ei)
                if nd < dist.get(nxt_state, float("inf")):
                    dist[nxt_state] = nd
                    prev[nxt_state] = (state, ei)
                    heapq.heappush(pq, (nd, v, ei))
        if best_goal is None:
            return None
        path_edges = []
        cur = best_goal
        while cur in prev:
            pstate, ei = prev[cur]
            path_edges.append(ei)
            cur = pstate
        path_edges.reverse()
        return path_edges

    dist = {start_v: 0.0}
    prev = {}
    pq = [(0.0, start_v)]
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, float("inf")):
            continue
        if u == end_v:
            break
        for ei, v in adj[u]:
            if ei not in allowed_edges:
                continue
            nd = d + base_costs[ei] * edge_mult[ei]
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                prev[v] = (u, ei)
                heapq.heappush(pq, (nd, v))
    if end_v not in prev:
        return None
    path_edges = []
    cur = end_v
    while cur != start_v:
        pu, ei = prev[cur]
        path_edges.append(ei)
        cur = pu
    path_edges.reverse()
    return path_edges


def mesh_path_candidates(
    snapshot_id,
    start_vertex=None,
    end_vertex=None,
    start_point=None,
    end_point=None,
    k=3,
    allowed_part_labels=None,
    allowed_component_id=None,
    forbidden_edge_ids=None,
    forbidden_face_ids=None,
    visibility_direction=None,
    cost_policy=None,
    check_mirror=False,
    mirror_axis="X",
    mirror_space="local",
    mirror_tolerance=0.002,
    overlay=False,
    overlay_layer="mesh_paths",
):
    request_id = _request()
    snap = _SNAPSHOTS.get(str(snapshot_id))
    if snap is None:
        return _error("SNAPSHOT_NOT_FOUND", f"Snapshot '{snapshot_id}' not found", {}, request_id)
    obj, err_code, err_msg, warnings = _verify_live_snapshot(snap, require_geometry=False)
    if err_code is not None:
        return _error(err_code, err_msg, {"snapshot_id": snapshot_id}, request_id)

    if start_vertex is None and start_point is None:
        return _error("INVALID_INPUT", "Provide start_vertex or start_point", {}, request_id)
    if end_vertex is None and end_point is None:
        return _error("INVALID_INPUT", "Provide end_vertex or end_point", {}, request_id)

    md = snap["mesh_data"]
    n_verts = len(md["verts_world"])
    edges = md["edges"]
    n_edges = len(edges)
    verts_world_vec = md["verts_world_vec"]

    kd = None
    if start_vertex is None or end_vertex is None:
        kd = KDTree(n_verts)
        for vi, c in enumerate(md["verts_world"]):
            kd.insert(c, vi)
        kd.balance()

    if start_vertex is not None:
        sv = int(start_vertex)
        if not (0 <= sv < n_verts):
            return _error("INVALID_INPUT", f"start_vertex {sv} out of range 0..{n_verts - 1}", {}, request_id)
        s_snap_dist = 0.0
    else:
        _, sv, s_snap_dist = kd.find(tuple(float(x) for x in start_point))

    if end_vertex is not None:
        ev = int(end_vertex)
        if not (0 <= ev < n_verts):
            return _error("INVALID_INPUT", f"end_vertex {ev} out of range 0..{n_verts - 1}", {}, request_id)
        e_snap_dist = 0.0
    else:
        _, ev, e_snap_dist = kd.find(tuple(float(x) for x in end_point))

    if sv == ev:
        return _error("INVALID_INPUT", "Start and end resolved to the same vertex", {"vertex": sv}, request_id)

    policy = cost_policy if isinstance(cost_policy, dict) else {}
    vis_weight = float(policy.get("visibility_weight", 2.0))
    sharp_bonus = float(policy.get("sharp_bonus", 0.25))
    part_bnd_bonus = float(policy.get("part_boundary_bonus", 0.30))
    seam_bonus = float(policy.get("existing_seam_bonus", 0.10))
    turn_weight = float(policy.get("turn_weight", 0.35))
    diversity_factor = float(policy.get("diversity_factor", 2.5))

    vis_dir = None
    if visibility_direction is not None:
        v_raw = Vector(tuple(float(x) for x in visibility_direction))
        if v_raw.length > 1e-12:
            vis_dir = v_raw.normalized()

    forbidden_edges = {int(e) for e in (forbidden_edge_ids or [])}
    forbidden_faces = {int(f) for f in (forbidden_face_ids or [])}
    allowed_parts = set(str(p) for p in allowed_part_labels) if allowed_part_labels else None
    comp_filter = int(allowed_component_id) if allowed_component_id is not None else None

    face_comp = snap["face_comp"]
    face_parts = snap["face_parts"]
    edge_link_faces = md["edge_link_faces"]
    edge_sharp = md["edge_sharp"]
    edge_seam = md["edge_seam"]
    edge_lengths = snap["edge_lengths"]
    edge_normals = snap["edge_normals"]
    bbox_diag = max(snap["bbox_diag"], 1e-9)

    adj = [[] for _ in range(n_verts)]
    allowed_edges = set()
    unconstrained_edges = set(range(n_edges))
    base_costs = [0.0] * n_edges

    for ei, (v0, v1) in enumerate(edges):
        adj[v0].append((ei, v1))
        adj[v1].append((ei, v0))

        lfs = edge_link_faces[ei]
        norm_len = edge_lengths[ei] / bbox_diag
        is_part_bnd = len({face_parts[fi] for fi in lfs}) >= 2
        bonus_mult = max(
            0.25,
            1.0
            - sharp_bonus * float(edge_sharp[ei])
            - part_bnd_bonus * float(is_part_bnd)
            - seam_bonus * float(edge_seam[ei]),
        )
        vis_exp = max(0.0, float(edge_normals[ei].dot(vis_dir))) if (vis_dir is not None and edge_normals[ei].length > 1e-12) else 0.0
        base_costs[ei] = max(1e-7, norm_len * (bonus_mult + vis_weight * vis_exp))

        if ei in forbidden_edges:
            continue
        if any(fi in forbidden_faces for fi in lfs):
            continue
        if comp_filter is not None and not all(face_comp[fi] == comp_filter for fi in lfs):
            continue
        if allowed_parts is not None and not (lfs and all(face_parts[fi] in allowed_parts for fi in lfs)):
            continue
        allowed_edges.add(ei)

    edge_mult = [1.0] * n_edges
    use_turn = n_edges <= MAX_PATH_EDGES_FOR_TURN
    candidates = []
    seen_sets = set()
    k = max(1, min(int(k), 8))

    for rank in range(k * 2):
        if len(candidates) >= k:
            break
        pedges = _run_dijkstra_path(
            n_verts, edges, adj, allowed_edges, base_costs, edge_mult,
            verts_world_vec, sv, ev, turn_weight, use_turn,
        )
        if not pedges:
            break
        key = frozenset(pedges)
        for ei in pedges:
            edge_mult[ei] = min(1e4, edge_mult[ei] * diversity_factor)
        if key in seen_sets:
            continue
        seen_sets.add(key)

        wlen = sum(edge_lengths[ei] for ei in pedges)
        norm_wlen = wlen / bbox_diag
        mean_vis = (
            sum(max(0.0, float(edge_normals[ei].dot(vis_dir))) * edge_lengths[ei] for ei in pedges) / max(wlen, 1e-12)
            if vis_dir is not None else 0.0
        )
        sharp_share = sum(edge_lengths[ei] for ei in pedges if edge_sharp[ei]) / max(wlen, 1e-12)
        true_cost = sum(base_costs[ei] for ei in pedges)
        row = {
            "rank": len(candidates) + 1,
            "edge_count": len(pedges),
            "edge_ids": pedges,
            "world_length": _r(wlen, 5),
            "normalized_length": _r(norm_wlen, 5),
            "policy_cost": _r(true_cost, 5),
            "mean_visibility_exposure": _r(mean_vis, 4) if vis_dir is not None else None,
            "sharp_length_share": _r(sharp_share, 4),
            "mirror": (
                _mirror_edges_info(md, pedges, axis=mirror_axis, space=mirror_space, mirror_tolerance=mirror_tolerance)
                if check_mirror else None
            ),
        }
        candidates.append(row)

    status = "ok" if candidates else "no_path"
    reason = None
    if not candidates:
        unfiltered = _run_dijkstra_path(
            n_verts, edges, adj, unconstrained_edges, base_costs, [1.0] * n_edges,
            verts_world_vec, sv, ev, 0.0, False,
        )
        reason = "blocked_by_constraints" if unfiltered else "disconnected_components"

    overlay_receipt = None
    if overlay and candidates:
        overlay_receipt = agent_desk.overlay_draw(
            layer=str(overlay_layer or "mesh_paths"),
            object=obj.name,
            edges=candidates[0]["edge_ids"],
            color=(0.15, 0.9, 0.35, 1.0),
        )

    data = {
        "snapshot_id": snapshot_id,
        "object": obj.name,
        "status": status,
        "reason": reason,
        "policy_version": "bab_path_cost_v1",
        "normalization": "length / world_bbox_diagonal",
        "start_vertex": sv,
        "end_vertex": ev,
        "start_snap_distance": _r(s_snap_dist, 6),
        "end_snap_distance": _r(e_snap_dist, 6),
        "warnings": warnings,
        "candidates": candidates,
        "overlay": overlay_receipt,
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- tool 4: mesh_loop_candidates

def _step_interior_opposite(vert_idx, edge_idx, md, forbidden_edges, forbidden_faces):
    """Step straight across a regular valence-4 all-quad interior vertex to its opposite edge."""
    edges = md["edges"]
    faces = md["faces"]
    face_edges = md["face_loops_edges"]
    edge_link_faces = md["edge_link_faces"]
    vert_edges = md["vert_edges"]

    inc_edges = vert_edges[vert_idx]
    for ei in inc_edges:
        if len(edge_link_faces[ei]) != 2:
            return None, "boundary_hit"

    # Walk the cyclic fan of faces/edges around vert_idx starting from edge_idx
    inc_faces = sorted({fi for ei in inc_edges for fi in edge_link_faces[ei]})
    for fi in inc_faces:
        if len(faces[fi]) != 4:
            return None, "non_quad_hit"

    if len(inc_edges) != 4:
        return None, "pole_hit"

    ordered_edges = [edge_idx]
    cur_e = edge_idx
    used_faces = set()
    for _ in range(len(inc_edges) - 1):
        cand_faces = [fi for fi in edge_link_faces[cur_e] if fi not in used_faces]
        if not cand_faces:
            return None, "ambiguous_junction"
        f_next = cand_faces[0]
        used_faces.add(f_next)
        # Find the other edge of f_next incident to vert_idx
        next_es = [ei for ei in face_edges[f_next] if ei != cur_e and vert_idx in edges[ei]]
        if len(next_es) != 1:
            return None, "ambiguous_junction"
        cur_e = next_es[0]
        if cur_e in ordered_edges:
            return None, "ambiguous_junction"
        ordered_edges.append(cur_e)

    # Opposite edge around the 4-fan is ordered_edges[2]
    opp_e = ordered_edges[2]
    if opp_e in forbidden_edges or any(fi in forbidden_faces for fi in edge_link_faces[opp_e]):
        return None, "constraint_hit"
    return opp_e, None


_LOOP_STOP_PRIORITY = {
    "constraint_hit": 0,
    "non_quad_hit": 1,
    "ambiguous_junction": 2,
    "pole_hit": 3,
    "boundary_hit": 4,
    "max_steps": 5,
}


def _combine_stop_reasons(stop_reasons):
    if "closed" in stop_reasons:
        return "closed"
    return min(stop_reasons, key=lambda r: _LOOP_STOP_PRIORITY.get(r, 99))


def _trace_single_loop(seed_e, md, max_steps, forbidden_edges, forbidden_faces, face_comp):
    edges = md["edges"]
    faces = md["faces"]
    edge_link_faces = md["edge_link_faces"]
    vert_edges = md["vert_edges"]
    verts_world_vec = md["verts_world_vec"]

    seed_lfs = edge_link_faces[seed_e]
    is_boundary_seed = (len(seed_lfs) == 1)

    if is_boundary_seed:
        # Walk boundary edges in both directions from seed_e
        visited = {seed_e}
        fwd = []
        bwd = []
        stop_reasons = []
        for endpoint, out_list in ((edges[seed_e][1], fwd), (edges[seed_e][0], bwd)):
            cur_e = seed_e
            cur_v = endpoint
            reason = None
            steps = 0
            while steps < max_steps:
                cands = [
                    ei for ei in vert_edges[cur_v]
                    if ei != cur_e and len(edge_link_faces[ei]) == 1
                ]
                if len(cands) == 0:
                    reason = "boundary_hit"
                    break
                if len(cands) > 1:
                    reason = "ambiguous_junction"
                    break
                nxt_e = cands[0]
                if nxt_e in forbidden_edges or any(fi in forbidden_faces for fi in edge_link_faces[nxt_e]):
                    reason = "constraint_hit"
                    break
                if nxt_e == seed_e:
                    reason = "closed"
                    break
                if nxt_e in visited:
                    reason = "ambiguous_junction"
                    break
                visited.add(nxt_e)
                out_list.append(nxt_e)
                steps += 1
                v0, v1 = edges[nxt_e]
                cur_v = v1 if v0 == cur_v else v0
                cur_e = nxt_e
            if reason is None:
                reason = "max_steps"
            stop_reasons.append(reason)
            if reason == "closed":
                break
        ordered = list(reversed(bwd)) + [seed_e] + fwd
        closure = "closed" if "closed" in stop_reasons else stop_reasons[0]
        all_quad = all(all(len(faces[fi]) == 4 for fi in edge_link_faces[ei]) for ei in ordered)
        wlen = sum((verts_world_vec[edges[ei][1]] - verts_world_vec[edges[ei][0]]).length for ei in ordered)
        comps = sorted({face_comp[fi] for ei in ordered for fi in edge_link_faces[ei]})
        return {
            "seed_edge_id": seed_e,
            "mode": "boundary_loop",
            "closure_status": closure,
            "start_stop_reason": stop_reasons[-1],
            "end_stop_reason": stop_reasons[0],
            "edge_count": len(ordered),
            "edge_ids": ordered,
            "world_length": _r(wlen, 5),
            "quad_ratio_along_loop": 1.0 if all_quad else 0.0,
            "is_quad_reliable": bool(ordered),
            "components": comps,
            "recommendation": None,
        }

    # Interior quad loop mode: check seed edge's own incident faces first
    if len(seed_lfs) != 2:
        return {
            "seed_edge_id": seed_e,
            "mode": "interior_quad_loop",
            "closure_status": "ambiguous_junction",
            "start_stop_reason": "ambiguous_junction",
            "end_stop_reason": "ambiguous_junction",
            "edge_count": 1,
            "edge_ids": [seed_e],
            "world_length": _r((verts_world_vec[edges[seed_e][1]] - verts_world_vec[edges[seed_e][0]]).length, 5),
            "quad_ratio_along_loop": 0.0,
            "is_quad_reliable": False,
            "components": sorted({face_comp[fi] for fi in seed_lfs}),
            "recommendation": "Non-manifold seed edge; use mesh_path_candidates or boundary query.",
        }

    if not all(len(faces[fi]) == 4 for fi in seed_lfs):
        wlen = (verts_world_vec[edges[seed_e][1]] - verts_world_vec[edges[seed_e][0]]).length
        return {
            "seed_edge_id": seed_e,
            "mode": "interior_quad_loop",
            "closure_status": "non_quad_hit",
            "start_stop_reason": "non_quad_hit",
            "end_stop_reason": "non_quad_hit",
            "edge_count": 1,
            "edge_ids": [seed_e],
            "world_length": _r(wlen, 5),
            "quad_ratio_along_loop": 0.0,
            "is_quad_reliable": False,
            "components": sorted({face_comp[fi] for fi in seed_lfs}),
            "recommendation": "Mesh around seed edge contains triangles/n-gons; use mesh_path_candidates or part_boundary query instead of inventing a quad loop.",
        }

    visited = {seed_e}
    fwd = []
    bwd = []
    stop_reasons = []
    for endpoint, out_list in ((edges[seed_e][1], fwd), (edges[seed_e][0], bwd)):
        cur_e = seed_e
        cur_v = endpoint
        reason = None
        steps = 0
        while steps < max_steps:
            nxt_e, step_err = _step_interior_opposite(cur_v, cur_e, md, forbidden_edges, forbidden_faces)
            if step_err is not None:
                reason = step_err
                break
            if nxt_e == seed_e:
                reason = "closed"
                break
            if nxt_e in visited:
                reason = "ambiguous_junction"
                break
            visited.add(nxt_e)
            out_list.append(nxt_e)
            steps += 1
            v0, v1 = edges[nxt_e]
            cur_v = v1 if v0 == cur_v else v0
            cur_e = nxt_e
        if reason is None:
            reason = "max_steps"
        stop_reasons.append(reason)
        if reason == "closed":
            break

    ordered = list(reversed(bwd)) + [seed_e] + fwd
    closure = _combine_stop_reasons(stop_reasons)
    quad_faces = sum(1 for ei in ordered for fi in edge_link_faces[ei] if len(faces[fi]) == 4)
    total_inc_faces = sum(len(edge_link_faces[ei]) for ei in ordered)
    q_ratio = quad_faces / max(total_inc_faces, 1)
    wlen = sum((verts_world_vec[edges[ei][1]] - verts_world_vec[edges[ei][0]]).length for ei in ordered)
    comps = sorted({face_comp[fi] for ei in ordered for fi in edge_link_faces[ei]})
    end_reason = stop_reasons[0]
    start_reason = stop_reasons[0] if closure == "closed" else stop_reasons[-1]
    both_clean = start_reason in {"closed", "boundary_hit"} and end_reason in {"closed", "boundary_hit"}
    return {
        "seed_edge_id": seed_e,
        "mode": "interior_quad_loop",
        "closure_status": closure,
        "start_stop_reason": start_reason,
        "end_stop_reason": end_reason,
        "edge_count": len(ordered),
        "edge_ids": ordered,
        "world_length": _r(wlen, 5),
        "quad_ratio_along_loop": round(q_ratio, 4),
        "is_quad_reliable": bool(q_ratio >= 0.99 and both_clean),
        "components": comps,
        "recommendation": (
            "Loop hit non-quad face, pole, constraint, or ambiguous junction; use mesh_path_candidates or part-boundary query."
            if closure in {"non_quad_hit", "pole_hit", "ambiguous_junction", "constraint_hit"} else None
        ),
    }


def mesh_loop_candidates(
    snapshot_id,
    seed_edge_ids=None,
    seed_point=None,
    max_steps=1000,
    forbidden_edge_ids=None,
    forbidden_face_ids=None,
    check_mirror=False,
    mirror_axis="X",
    mirror_space="local",
    mirror_tolerance=0.002,
    overlay=False,
    overlay_layer="mesh_loops",
):
    request_id = _request()
    snap = _SNAPSHOTS.get(str(snapshot_id))
    if snap is None:
        return _error("SNAPSHOT_NOT_FOUND", f"Snapshot '{snapshot_id}' not found", {}, request_id)
    obj, err_code, err_msg, warnings = _verify_live_snapshot(snap, require_geometry=False)
    if err_code is not None:
        return _error(err_code, err_msg, {"snapshot_id": snapshot_id}, request_id)

    md = snap["mesh_data"]
    n_edges = len(md["edges"])
    seeds = [int(e) for e in (seed_edge_ids or [])]
    if not seeds and seed_point is not None:
        verts = md["verts_world"]
        kd = KDTree(n_edges)
        for ei, (v0, v1) in enumerate(md["edges"]):
            c0 = verts[v0]
            c1 = verts[v1]
            kd.insert(((c0[0] + c1[0]) * 0.5, (c0[1] + c1[1]) * 0.5, (c0[2] + c1[2]) * 0.5), ei)
        kd.balance()
        _, nearest_e, _ = kd.find(tuple(float(x) for x in seed_point))
        seeds = [nearest_e]

    if not seeds:
        return _error("INVALID_INPUT", "Provide non-empty seed_edge_ids or seed_point", {}, request_id)
    bad = [e for e in seeds if not (0 <= e < n_edges)]
    if bad:
        return _error("INVALID_INPUT", f"Seed edge IDs out of range 0..{n_edges - 1}: {bad[:10]}", {}, request_id)

    forbidden_edges = {int(e) for e in (forbidden_edge_ids or [])}
    forbidden_faces = {int(f) for f in (forbidden_face_ids or [])}
    max_steps = max(1, min(int(max_steps), 20000))

    loops = []
    seen_loops = set()
    for se in seeds:
        if se in forbidden_edges or any(fi in forbidden_faces for fi in md["edge_link_faces"][se]):
            loops.append({
                "seed_edge_id": se,
                "mode": "blocked_seed",
                "closure_status": "constraint_hit",
                "start_stop_reason": "constraint_hit",
                "end_stop_reason": "constraint_hit",
                "edge_count": 0,
                "edge_ids": [],
                "world_length": 0.0,
                "quad_ratio_along_loop": 0.0,
                "is_quad_reliable": False,
                "components": [],
                "recommendation": "Seed edge itself is forbidden.",
                "mirror": None,
            })
            continue
        res = _trace_single_loop(se, md, max_steps, forbidden_edges, forbidden_faces, snap["face_comp"])
        key = (res["mode"], res["closure_status"], frozenset(res["edge_ids"]))
        if key in seen_loops:
            continue
        seen_loops.add(key)
        res["mirror"] = (
            _mirror_edges_info(md, res["edge_ids"], axis=mirror_axis, space=mirror_space, mirror_tolerance=mirror_tolerance)
            if (check_mirror and res["edge_ids"]) else None
        )
        loops.append(res)

    overlay_receipt = None
    all_edges = [ei for lp in loops for ei in lp["edge_ids"]]
    if overlay and all_edges:
        overlay_receipt = agent_desk.overlay_draw(
            layer=str(overlay_layer or "mesh_loops"),
            object=obj.name,
            edges=all_edges,
            color=(0.2, 0.7, 1.0, 1.0),
        )

    data = {
        "snapshot_id": snapshot_id,
        "object": obj.name,
        "warnings": warnings,
        "loop_count": len(loops),
        "loops": loops,
        "overlay": overlay_receipt,
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- tool 5: mesh_uv_trial

def mesh_uv_trial(
    snapshot_id,
    seam_edge_ids=None,
    seam_mode="replace",
    unwrap=True,
    method="AUTO",
    margin=0.02,
    pack_islands=True,
    compare_baseline=True,
    gates=None,
    timeout_seconds=45,
):
    request_id = _request()
    snap = _SNAPSHOTS.get(str(snapshot_id))
    if snap is None:
        return _error("SNAPSHOT_NOT_FOUND", f"Snapshot '{snapshot_id}' not found", {}, request_id)
    obj, err_code, err_msg, warnings = _verify_live_snapshot(snap, require_geometry=False)
    if err_code is not None:
        return _error(err_code, err_msg, {"snapshot_id": snapshot_id}, request_id)

    md = snap["mesh_data"]
    n_edges = len(md["edges"])
    given = [int(e) for e in (seam_edge_ids or [])]
    bad = [e for e in given if not (0 <= e < n_edges)]
    if bad:
        return _error("INVALID_INPUT", f"seam_edge_ids out of range 0..{n_edges - 1}: {bad[:10]}", {}, request_id)

    current = set(snap["current_seams"])
    if seam_edge_ids is None and seam_mode == "replace":
        candidate_seams = current
    elif seam_mode == "replace":
        candidate_seams = set(given)
    elif seam_mode == "add":
        candidate_seams = current | set(given)
    elif seam_mode == "remove":
        candidate_seams = current - set(given)
    else:
        return _error("INVALID_INPUT", f"Unknown seam_mode '{seam_mode}'", {}, request_id)

    charts, _ = _compute_chart_topology(md, candidate_seams)
    seam_metric = _seam_metric(md, candidate_seams)

    closed_charts = sum(1 for c in charts if c["borders"] == 0)
    non_disk_charts = sum(1 for c in charts if not c["is_disk"])
    non_manifold_charts = sum(1 for c in charts if not c["manifold"])
    non_orientable_charts = sum(1 for c in charts if not c["orientable"])

    gate_cfg = {
        "max_closed_charts": 0,
        "require_all_disks": False,
        "max_failed_charts": 0,
        "max_zero_uv_charts": 0,
        "max_foldover_tris": 0,
        "max_overlap_ratio": 0.001,
        "max_area_stretch_p95": 4.0,
        "max_conformal_p95": 4.0,
    }
    if isinstance(gates, dict):
        gate_cfg.update(gates)

    unwrap_summary = None
    unwrap_charts = []
    loop_uvs = None

    if unwrap:
        if not os.path.isfile(WORKER_SCRIPT):
            return _error("CAPABILITY_UNAVAILABLE", "mesh_query_unwrap_worker.py is missing", {}, request_id)
        tmp_dir = tempfile.mkdtemp(prefix="bab-mq-trial-")
        try:
            in_path = os.path.join(tmp_dir, "in.json")
            out_path = os.path.join(tmp_dir, "out.json")
            payload = {
                "verts_world": md["verts_world"],
                "polys": md["faces"],
                "cuts": [[md["edges"][ei][0], md["edges"][ei][1]] for ei in sorted(candidate_seams)],
                "method": str(method),
                "margin": float(margin),
                "pack_islands": bool(pack_islands),
                "max_pair_checks": 200000,
            }
            with open(in_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)

            child_env = os.environ.copy()
            child_env.pop("BLENDER_AI_BRIDGE_SLOT_ROOT", None)
            child_env.pop("BLENDER_AI_BRIDGE_SHARED_GPU_ROOT", None)

            cmd = [
                bpy.app.binary_path,
                "--background",
                "--factory-startup",
                "--disable-autoexec",
                "--python-exit-code", "1",
                "--python", WORKER_SCRIPT,
                "--", in_path, out_path,
            ]
            proc = subprocess.run(
                cmd,
                env=child_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=max(5, int(timeout_seconds)),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or not os.path.isfile(out_path):
                return _error(
                    "TOOL_FAILED",
                    "Background trial unwrap worker failed",
                    {"returncode": proc.returncode, "stderr": proc.stderr[-800:], "stdout": proc.stdout[-800:]},
                    request_id,
                )
            with open(out_path, encoding="utf-8") as handle:
                worker_out = json.load(handle)
            unwrap_summary = worker_out["summary"]
            unwrap_charts = worker_out["charts"]
            loop_uvs = worker_out["loop_uvs"]
        finally:
            try:
                for fn in os.listdir(tmp_dir):
                    os.unlink(os.path.join(tmp_dir, fn))
                os.rmdir(tmp_dir)
            except OSError:
                pass

    # Merge chart topology + worker UV metrics (chart ordering matches 1-to-1)
    merged_charts = []
    for idx, c in enumerate(charts):
        row = {k: v for k, v in c.items() if k != "face_ids"}
        if idx < len(unwrap_charts):
            uc = unwrap_charts[idx]
            for k in ("method_used", "uv_area", "zero_uv", "area_stretch_mean", "area_stretch_p95",
                      "area_stretch_max", "bad2_area_share", "conformal_mean", "conformal_p95",
                      "conformal_max", "signed_pos_tris", "signed_neg_tris", "foldover_tris",
                      "is_mirrored_chart", "texel_density_1k"):
                if k in uc:
                    row[k] = uc[k]
        merged_charts.append(row)

    # Evaluate hard validity gates
    gate_failures = []
    if closed_charts > int(gate_cfg["max_closed_charts"]):
        gate_failures.append(f"closed_charts={closed_charts} > {gate_cfg['max_closed_charts']}")
    if gate_cfg["require_all_disks"] and non_disk_charts > 0:
        gate_failures.append(f"non_disk_charts={non_disk_charts} > 0")
    if unwrap_summary is not None:
        if unwrap_summary["failed_charts"] > int(gate_cfg["max_failed_charts"]):
            gate_failures.append(f"failed_charts={unwrap_summary['failed_charts']} > {gate_cfg['max_failed_charts']}")
        if unwrap_summary["zero_uv_charts"] > int(gate_cfg["max_zero_uv_charts"]):
            gate_failures.append(f"zero_uv_charts={unwrap_summary['zero_uv_charts']} > {gate_cfg['max_zero_uv_charts']}")
        if unwrap_summary["foldover_tris"] > int(gate_cfg["max_foldover_tris"]):
            gate_failures.append(f"foldover_tris={unwrap_summary['foldover_tris']} > {gate_cfg['max_foldover_tris']}")
        if unwrap_summary["overlap_ratio"] > float(gate_cfg["max_overlap_ratio"]):
            gate_failures.append(f"overlap_ratio={unwrap_summary['overlap_ratio']} > {gate_cfg['max_overlap_ratio']}")
        if unwrap_summary["area_stretch_p95"] > float(gate_cfg["max_area_stretch_p95"]):
            gate_failures.append(f"area_stretch_p95={unwrap_summary['area_stretch_p95']} > {gate_cfg['max_area_stretch_p95']}")
        if unwrap_summary["conformal_p95"] > float(gate_cfg["max_conformal_p95"]):
            gate_failures.append(f"conformal_p95={unwrap_summary['conformal_p95']} > {gate_cfg['max_conformal_p95']}")

    gates_passed = (len(gate_failures) == 0)
    status = "passed" if gates_passed else "failed_candidate"

    baseline = None
    delta = None
    if compare_baseline:
        baseline = _evaluate_existing_uv_baseline(md, current)
        if baseline.get("available") and unwrap_summary is not None:
            delta = {
                "area_stretch_mean": round(unwrap_summary["area_stretch_mean"] - baseline["area_stretch_mean"], 4),
                "area_stretch_p95": round(unwrap_summary["area_stretch_p95"] - baseline["area_stretch_p95"], 4),
                "conformal_mean": round(unwrap_summary["conformal_mean"] - baseline["conformal_mean"], 4),
                "conformal_p95": round(unwrap_summary["conformal_p95"] - baseline["conformal_p95"], 4),
                "bad2_area_share": round(unwrap_summary["bad2_area_share"] - baseline["bad2_area_share"], 4),
                "foldover_tris": unwrap_summary["foldover_tris"] - baseline["foldover_tris"],
                "overlap_ratio": round(unwrap_summary["overlap_ratio"] - baseline["overlap_ratio"], 6),
                "closed_charts": closed_charts - baseline["closed_charts"],
            }

    trial_id = "mqt_" + uuid.uuid4().hex[:12]
    _TRIALS[trial_id] = {
        "trial_id": trial_id,
        "snapshot_id": snapshot_id,
        "object_name": snap["object_name"],
        "session_uid": snap["session_uid"],
        "source": snap["source"],
        "commit_eligible": snap["commit_eligible"],
        "expected_topology_hash": snap["hashes"]["topology_hash"],
        "expected_geometry_hash": snap["hashes"]["geometry_hash"],
        "seam_edge_ids": sorted(candidate_seams),
        "loop_uvs": loop_uvs,
        "gates_passed": gates_passed,
        "status": status,
        "unwrap": bool(unwrap),
    }
    _TRIALS.move_to_end(trial_id)
    while len(_TRIALS) > MAX_TRIALS:
        _TRIALS.popitem(last=False)

    data = {
        "trial_id": trial_id,
        "snapshot_id": snapshot_id,
        "object": snap["object_name"],
        "status": status,
        "gates_passed": gates_passed,
        "gate_failures": gate_failures,
        "gates": gate_cfg,
        "commit_eligible": snap["commit_eligible"],
        "expected_topology_hash": snap["hashes"]["topology_hash"],
        "expected_geometry_hash": snap["hashes"]["geometry_hash"],
        "warnings": warnings,
        "seam_count": len(candidate_seams),
        "seam_metric": seam_metric,
        "topology_summary": {
            "chart_count": len(charts),
            "disk_charts": sum(1 for c in charts if c["is_disk"]),
            "closed_charts": closed_charts,
            "annulus_charts": sum(1 for c in charts if c["topology_class"] == "annulus"),
            "non_disk_charts": non_disk_charts,
            "non_manifold_charts": non_manifold_charts,
            "non_orientable_charts": non_orientable_charts,
        },
        "unwrap_metrics": unwrap_summary,
        "charts": merged_charts[:24],
        "baseline": baseline,
        "delta_vs_baseline": delta,
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- tool 6: mesh_uv_commit

def _preservation_digests(obj, skip_uv_layer=""):
    me = obj.data
    nv = len(me.vertices)
    ne = len(me.edges)
    np_ = len(me.polygons)
    co = np.empty(nv * 3, dtype=np.float64)
    if nv:
        me.vertices.foreach_get("co", co)
    geo_digest = hashlib.sha256(np.round(co, 6).tobytes()).hexdigest()

    weights = []
    for v in me.vertices:
        weights.append(tuple(sorted((g.group, round(float(g.weight), 5)) for g in v.groups)))
    weight_digest = hashlib.sha256(repr(weights).encode("utf-8")).hexdigest()

    sk_digest = "none"
    if me.shape_keys and me.shape_keys.key_blocks:
        sk_parts = []
        for kb in me.shape_keys.key_blocks:
            kbuf = np.empty(len(kb.data) * 3, dtype=np.float64)
            kb.data.foreach_get("co", kbuf)
            sk_parts.append((kb.name, round(float(kb.value), 5), hashlib.sha256(kbuf.tobytes()).hexdigest()))
        sk_digest = hashlib.sha256(repr(sk_parts).encode("utf-8")).hexdigest()

    slots = tuple(s.material.name if s.material else None for s in obj.material_slots)

    other_uvs = {}
    for layer in me.uv_layers:
        if layer.name == skip_uv_layer:
            continue
        ubuf = np.empty(len(me.loops) * 2, dtype=np.float64)
        if len(me.loops):
            layer.data.foreach_get("uv", ubuf)
        other_uvs[layer.name] = hashlib.sha256(ubuf.tobytes()).hexdigest()

    return {
        "counts": (nv, ne, np_),
        "geometry": geo_digest,
        "weights": weight_digest,
        "shape_keys": sk_digest,
        "material_slots": slots,
        "other_uvs": other_uvs,
    }


def mesh_uv_commit(
    trial_id,
    expected_topology_hash,
    expected_geometry_hash,
    target_uv_layer="UV_MeshQuery_Candidate",
    overwrite_uv=False,
    apply_seams=True,
    apply_uvs=True,
    set_active_uv=False,
    require_gates_passed=True,
    dry_run=False,
    label="",
):
    request_id = _request()
    trial = _TRIALS.get(str(trial_id))
    if trial is None:
        return _error("TRIAL_NOT_FOUND", f"Trial '{trial_id}' not found", {}, request_id)
    if not trial["commit_eligible"]:
        return _error("INVALID_INPUT", "Evaluated-mesh trials cannot be committed back to authored mesh", {"source": trial["source"]}, request_id)
    if require_gates_passed and not trial["gates_passed"]:
        return _error("TRIAL_GATES_FAILED", "Trial did not pass validity gates; pass require_gates_passed=false only to override explicitly", {"status": trial["status"]}, request_id)
    if apply_uvs and trial["loop_uvs"] is None:
        return _error("INVALID_INPUT", "Trial was created with unwrap=False and has no loop UVs to commit", {"trial_id": trial_id}, request_id)

    uid = trial["session_uid"]
    obj = next((o for o in bpy.context.scene.objects if getattr(o, "session_uid", None) == uid), None)
    if obj is None or obj.type != "MESH":
        return _error("OBJECT_NOT_FOUND", f"Target object '{trial['object_name']}' not found", {}, request_id)
    if obj.mode == "EDIT" or obj.data.is_editmode:
        return _error("CAPABILITY_UNAVAILABLE", f"Object '{obj.name}' is in Edit Mode; exit Edit Mode before mesh_uv_commit", {"object": obj.name}, request_id)

    live = _live_hashes(obj, source="authored")
    if live is None or live["topology_hash"] != str(expected_topology_hash) or live["topology_hash"] != trial["expected_topology_hash"]:
        return _error("STALE_SNAPSHOT", "Live mesh topology does not match expected_topology_hash", {}, request_id)
    if live["geometry_hash"] != str(expected_geometry_hash) or live["geometry_hash"] != trial["expected_geometry_hash"]:
        return _error("STALE_SNAPSHOT", "Live mesh vertex geometry does not match expected_geometry_hash", {}, request_id)

    me = obj.data
    uv_name = str(target_uv_layer or "UV_MeshQuery_Candidate")
    existing_uv = me.uv_layers.get(uv_name)
    if apply_uvs and existing_uv is not None and not overwrite_uv:
        return _error("UV_LAYER_EXISTS", f"UV layer '{uv_name}' already exists and overwrite_uv is False", {"uv_layer": uv_name}, request_id)

    if apply_uvs and len(trial["loop_uvs"]) != len(me.loops):
        return _error("STALE_SNAPSHOT", "Loop count mismatch between trial UVs and live mesh", {}, request_id)

    previous_seams = [e.index for e in me.edges if e.use_seam]
    previous_active_uv = me.uv_layers.active.name if me.uv_layers.active else None

    if dry_run:
        return _result(envelope(request_id, "complete", {
            "trial_id": trial_id,
            "object": obj.name,
            "dry_run": True,
            "undo_pushed": False,
            "would_apply_seams": bool(apply_seams),
            "new_seam_count": len(trial["seam_edge_ids"]),
            "previous_seam_count": len(previous_seams),
            "would_apply_uvs": bool(apply_uvs),
            "target_uv_layer": uv_name if apply_uvs else None,
            "would_overwrite_uv": bool(apply_uvs and existing_uv is not None),
        }, []))

    before_digests = _preservation_digests(me_obj := obj, skip_uv_layer=(uv_name if overwrite_uv else ""))

    from .script import _push_undo
    undo_pushed = _push_undo(label or f"MeshQuery UV commit ({obj.name})")

    if apply_seams:
        seam_flags = [False] * len(me.edges)
        for ei in trial["seam_edge_ids"]:
            seam_flags[ei] = True
        me.edges.foreach_set("use_seam", seam_flags)

    if apply_uvs:
        layer = existing_uv if existing_uv is not None else me.uv_layers.new(name=uv_name)
        flat_uvs = np.asarray(trial["loop_uvs"], dtype=np.float32).ravel()
        layer.data.foreach_set("uv", flat_uvs)
        if set_active_uv:
            me.uv_layers.active = layer
        elif previous_active_uv and me.uv_layers.get(previous_active_uv) is not None:
            me.uv_layers.active = me.uv_layers[previous_active_uv]

    me.update()

    after_digests = _preservation_digests(me_obj, skip_uv_layer=uv_name)
    preserved = {
        "counts": before_digests["counts"] == after_digests["counts"],
        "geometry": before_digests["geometry"] == after_digests["geometry"],
        "weights": before_digests["weights"] == after_digests["weights"],
        "shape_keys": before_digests["shape_keys"] == after_digests["shape_keys"],
        "material_slots": before_digests["material_slots"] == after_digests["material_slots"],
        "other_uv_layers": all(
            after_digests["other_uvs"].get(k) == v
            for k, v in before_digests["other_uvs"].items()
        ),
    }

    post_hashes = _live_hashes(obj, source="authored", uv_layer=(uv_name if apply_uvs else ""))
    data = {
        "trial_id": trial_id,
        "object": obj.name,
        "dry_run": False,
        "undo_pushed": bool(undo_pushed),
        "applied_seams": bool(apply_seams),
        "seam_count": len(trial["seam_edge_ids"]) if apply_seams else len(previous_seams),
        "applied_uvs": bool(apply_uvs),
        "target_uv_layer": uv_name if apply_uvs else None,
        "active_uv_layer": me.uv_layers.active.name if me.uv_layers.active else None,
        "preserved": preserved,
        "all_preserved": all(preserved.values()),
        "post_hashes": post_hashes,
        "rollback": {
            "previous_seam_edge_ids": previous_seams,
            "previous_active_uv_layer": previous_active_uv,
            "created_new_uv_layer": bool(apply_uvs and existing_uv is None),
        },
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- registry & schemas

_VEC3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_RANGE01 = {
    "type": "object",
    "properties": {
        "min": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "max": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
    "additionalProperties": False,
}

TOOLS = {
    "mesh_snapshot": {
        "fn": mesh_snapshot,
        "description": (
            "Read-only MeshQuery snapshot for UV/seam planning (supports Object and Edit Mode): computes "
            "separate topology/geometry/UV/transform hashes, builds an in-memory SQLite edge/face index, "
            "extracts parts/components, current seam Euler topology per chart, and scale-invariant seam_ratio_v1."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "source": {"type": "string", "enum": ["authored", "evaluated"], "default": "authored"},
                "uv_layer": {"type": "string", "default": ""},
                "part_annotations": {"type": "object", "additionalProperties": True},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "mesh_query": {
        "fn": mesh_query,
        "description": (
            "Parameterized SQLite read query over a live-verified mesh_snapshot: filters edges or faces by "
            "part, component, material, face_set, rel_x/y/z, world_box, dihedral angle, seam/boundary/sharp "
            "flags, quad/tri, normal_dot, and exclusions. Optional viewport overlay requires writer lease."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string", "minLength": 1},
                "target": {"type": "string", "enum": ["edges", "faces"], "default": "edges"},
                "filters": {
                    "type": "object",
                    "properties": {
                        "component_id": {"type": ["integer", "array"]},
                        "material_slot": {"type": ["integer", "array"]},
                        "material_name": {"type": ["string", "array"]},
                        "part_label": {"type": "string"},
                        "part_labels": {"type": "array", "items": {"type": "string"}},
                        "include_part_pair": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
                        "face_set": {"type": ["integer", "array"]},
                        "chart_id": {"type": ["integer", "array"]},
                        "rel_x": _RANGE01,
                        "rel_y": _RANGE01,
                        "rel_z": _RANGE01,
                        "world_box": {
                            "type": "object",
                            "properties": {"min": _VEC3, "max": _VEC3},
                            "additionalProperties": False,
                        },
                        "normal_dot": {
                            "type": "object",
                            "properties": {
                                "dir": _VEC3,
                                "min": {"type": "number", "minimum": -1.0, "maximum": 1.0},
                                "max": {"type": "number", "minimum": -1.0, "maximum": 1.0},
                            },
                            "required": ["dir"],
                            "additionalProperties": False,
                        },
                        "is_seam": {"type": "boolean"},
                        "is_boundary": {"type": "boolean"},
                        "is_non_manifold": {"type": "boolean"},
                        "is_sharp": {"type": "boolean"},
                        "is_material_boundary": {"type": "boolean"},
                        "is_part_boundary": {"type": "boolean"},
                        "is_faceset_boundary": {"type": "boolean"},
                        "is_uv_seam": {"type": "boolean"},
                        "is_quad": {"type": "boolean"},
                        "is_tri": {"type": "boolean"},
                        "is_ngon": {"type": "boolean"},
                        "min_dihedral_deg": {"type": "number", "minimum": 0.0, "maximum": 180.0},
                        "max_dihedral_deg": {"type": "number", "minimum": 0.0, "maximum": 180.0},
                        "min_length": {"type": "number", "minimum": 0.0},
                        "max_length": {"type": "number", "minimum": 0.0},
                        "min_area": {"type": "number", "minimum": 0.0},
                        "max_area": {"type": "number", "minimum": 0.0},
                        "selected": {"type": "boolean"},
                        "exclude_edge_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                        "exclude_face_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                    },
                    "additionalProperties": False,
                },
                "order_by": {
                    "type": "string",
                    "enum": sorted(set(_EDGE_ORDERS) | set(_FACE_ORDERS)),
                    "default": "id_asc",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_QUERY_LIMIT, "default": 200},
                "include_rows": {"type": "boolean", "default": False},
                "overlay": {"type": "boolean", "default": False},
                "overlay_layer": {"type": "string", "default": "mesh_query"},
                "overlay_color": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4},
            },
            "required": ["snapshot_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "mesh_path_candidates": {
        "fn": mesh_path_candidates,
        "description": (
            "Compute K ranked diverse seam path candidates between two vertices/points on a mesh_snapshot "
            "using scale-invariant costs (length/bbox_diagonal, visibility exposure, sharpness, part boundaries, "
            "turn smoothness) while strictly avoiding forbidden edges/faces. Optional mirror check and overlay."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string", "minLength": 1},
                "start_vertex": {"type": "integer", "minimum": 0},
                "end_vertex": {"type": "integer", "minimum": 0},
                "start_point": _VEC3,
                "end_point": _VEC3,
                "k": {"type": "integer", "minimum": 1, "maximum": 8, "default": 3},
                "allowed_part_labels": {"type": "array", "items": {"type": "string"}},
                "allowed_component_id": {"type": "integer", "minimum": 0},
                "forbidden_edge_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "forbidden_face_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "visibility_direction": _VEC3,
                "cost_policy": {"type": "object", "additionalProperties": True},
                "check_mirror": {"type": "boolean", "default": False},
                "mirror_axis": {"type": "string", "enum": ["X", "Y", "Z"], "default": "X"},
                "mirror_space": {"type": "string", "enum": ["local", "world"], "default": "local"},
                "mirror_tolerance": {"type": "number", "minimum": 0.0, "default": 0.002},
                "overlay": {"type": "boolean", "default": False},
                "overlay_layer": {"type": "string", "default": "mesh_paths"},
            },
            "required": ["snapshot_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "mesh_loop_candidates": {
        "fn": mesh_loop_candidates,
        "description": (
            "Trace genuine boundary or quad opposite-edge loops from seed edge(s) or point without inventing "
            "fake loops on triangular/non-quad meshes. Returns exact closure status (closed, boundary_hit, "
            "pole_hit, non_quad_hit, ambiguous_junction, constraint_hit) and quad ratio."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string", "minLength": 1},
                "seed_edge_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": 32},
                "seed_point": _VEC3,
                "max_steps": {"type": "integer", "minimum": 1, "maximum": 20000, "default": 1000},
                "forbidden_edge_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "forbidden_face_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "check_mirror": {"type": "boolean", "default": False},
                "mirror_axis": {"type": "string", "enum": ["X", "Y", "Z"], "default": "X"},
                "mirror_space": {"type": "string", "enum": ["local", "world"], "default": "local"},
                "mirror_tolerance": {"type": "number", "minimum": 0.0, "default": 0.002},
                "overlay": {"type": "boolean", "default": False},
                "overlay_layer": {"type": "string", "default": "mesh_loops"},
            },
            "required": ["snapshot_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "mesh_uv_trial": {
        "fn": mesh_uv_trial,
        "description": (
            "Evaluate candidate seams on a mesh_snapshot without modifying the live scene: computes exact "
            "cut-chart Euler topology (V-E+F, borders, orientability, genus, disk/annulus/closed), runs "
            "disposable background Blender unwrap when unwrap=true, checks validity gates and baseline delta."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string", "minLength": 1},
                "seam_edge_ids": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "seam_mode": {"type": "string", "enum": ["replace", "add", "remove"], "default": "replace"},
                "unwrap": {"type": "boolean", "default": True},
                "method": {"type": "string", "enum": ["AUTO", "ANGLE_BASED", "CONFORMAL", "MINIMUM_STRETCH"], "default": "AUTO"},
                "margin": {"type": "number", "minimum": 0.0, "maximum": 0.25, "default": 0.02},
                "pack_islands": {"type": "boolean", "default": True},
                "compare_baseline": {"type": "boolean", "default": True},
                "gates": {
                    "type": "object",
                    "properties": {
                        "max_closed_charts": {"type": "integer", "minimum": 0},
                        "require_all_disks": {"type": "boolean"},
                        "max_failed_charts": {"type": "integer", "minimum": 0},
                        "max_zero_uv_charts": {"type": "integer", "minimum": 0},
                        "max_foldover_tris": {"type": "integer", "minimum": 0},
                        "max_overlap_ratio": {"type": "number", "minimum": 0.0},
                        "max_area_stretch_p95": {"type": "number", "minimum": 1.0},
                        "max_conformal_p95": {"type": "number", "minimum": 1.0},
                    },
                    "additionalProperties": False,
                },
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 45},
            },
            "required": ["snapshot_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "mesh_uv_commit": {
        "fn": mesh_uv_commit,
        "description": (
            "Guarded commit of a mesh_uv_trial onto the live mesh: requires matching expected_topology_hash and "
            "expected_geometry_hash, refuses Edit Mode and failed trials by default, writes into a new UV layer "
            "(UV_MeshQuery_Candidate) and preserves geometry, weights, shape keys, material slots and existing UVs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "trial_id": {"type": "string", "minLength": 1},
                "expected_topology_hash": {"type": "string", "minLength": 8},
                "expected_geometry_hash": {"type": "string", "minLength": 8},
                "target_uv_layer": {"type": "string", "minLength": 1, "default": "UV_MeshQuery_Candidate"},
                "overwrite_uv": {"type": "boolean", "default": False},
                "apply_seams": {"type": "boolean", "default": True},
                "apply_uvs": {"type": "boolean", "default": True},
                "set_active_uv": {"type": "boolean", "default": False},
                "require_gates_passed": {"type": "boolean", "default": True},
                "dry_run": {"type": "boolean", "default": False},
                "label": {"type": "string", "default": ""},
            },
            "required": ["trial_id", "expected_topology_hash", "expected_geometry_hash"],
            "additionalProperties": False,
        },
        "annotations": WRITE_GUARDED,
    },
}

# SPDX-License-Identifier: GPL-3.0-or-later
"""Garment tools: weight checks, garment-in-body penetration over poses, robust weight transfer.

``transfer_weights_robust`` follows Abdrashitov et al., "Robust Skin Weights Transfer via Weight
Inpainting" (SIGGRAPH Asia 2023): copy the body's weights only where the garment is close and faces
the same way, then inpaint the rest by a harmonic (graph Laplacian) solve. Pure numpy, no SciPy.
"""

from __future__ import annotations

import math
import re

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from .errors import ToolError

MAX_REPORT = 200
# ---------------------------------------------------------------- helpers

def _mesh(name):
    obj = bpy.data.objects.get(str(name or ""))
    if obj is None:
        raise ToolError(f"Object '{name}' not found")
    if obj.type != "MESH":
        raise ToolError(f"'{obj.name}' is {obj.type}, not a mesh")
    return obj


def _rig_of(obj):
    for mod in obj.modifiers:
        if mod.type == "ARMATURE" and mod.object is not None and mod.object.type == "ARMATURE":
            return mod.object
    parent = obj.parent
    return parent if parent is not None and parent.type == "ARMATURE" else None


def _deform_names(rig):
    return {b.name for b in rig.data.bones if b.use_deform} if rig is not None else None


_FLIP = {"L": "R", "l": "r", "R": "L", "r": "l"}


def _mirror_name(name):
    """(mirror name, 'L'|'R') for thigh.L / thigh_l / L_thigh / LeftHand style names, else (None, None)."""
    m = re.match(r"^(.*[._\-])([LlRr])$", name)
    if m:
        return m.group(1) + _FLIP[m.group(2)], m.group(2).upper()
    m = re.match(r"^([LlRr])([._\-].*)$", name)
    if m:
        return _FLIP[m.group(1)] + m.group(2), m.group(1).upper()
    if "Left" in name:
        return name.replace("Left", "Right", 1), "L"
    if "Right" in name:
        return name.replace("Right", "Left", 1), "R"
    return None, None


def _weights(obj, names=None):
    """Dense (V, G) weight matrix of the object's vertex groups, optionally only ``names``."""
    groups = [g for g in obj.vertex_groups if names is None or g.name in names]
    col = {g.index: k for k, g in enumerate(groups)}
    W = np.zeros((len(obj.data.vertices), len(groups)), dtype=np.float64)
    for v in obj.data.vertices:
        for ge in v.groups:
            k = col.get(ge.group)
            if k is not None:
                W[v.index, k] = ge.weight
    return W, [g.name for g in groups]


def _world_mesh(obj, depsgraph):
    """Evaluated world-space (verts, loop-triangle vertex indices, vertex normals)."""
    ev = obj.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        n = len(me.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        no = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("normal", no)
        me.calc_loop_triangles()
        tris = np.empty(len(me.loop_triangles) * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tris)
    finally:
        ev.to_mesh_clear()
    mw = np.array(ev.matrix_world, dtype=np.float64)
    co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    nm = np.linalg.inv(mw[:3, :3]).T
    no = no.reshape(-1, 3) @ nm.T
    no /= np.maximum(np.linalg.norm(no, axis=1, keepdims=True), 1e-12)
    return co, tris.reshape(-1, 3), no


def _bvh(co, tris):
    return BVHTree.FromPolygons([tuple(p) for p in co], [tuple(t) for t in tris], all_triangles=True)


class _RestPose:
    """Temporarily put rigs into REST; always restores."""

    def __init__(self, rigs, enabled=True):
        self.rigs = [r for r in dict.fromkeys(rigs) if r is not None] if enabled else []
        self.saved = []

    def __enter__(self):
        for rig in self.rigs:
            self.saved.append((rig, rig.data.pose_position))
            rig.data.pose_position = "REST"
        if self.rigs:
            bpy.context.view_layer.update()
        return self

    def __exit__(self, *exc):
        for rig, value in self.saved:
            rig.data.pose_position = value
        if self.saved:
            bpy.context.view_layer.update()
        return False


def _sample(indices, limit):
    return [int(i) for i in indices[:limit]]


# ---------------------------------------------------------------- check_weights

def _weight_topology(obj, W, names, steps, islands, step_threshold, island_min_weight, max_report):
    """Per-group hard steps along edges and detached weight islands of one mesh (skin_query helpers)."""
    from .skin_query import mesh_edges, mesh_parts, weight_islands, weight_steps
    me = obj.data
    edges = mesh_edges(me)
    flat = np.empty(len(me.vertices) * 3, dtype=np.float64)
    me.vertices.foreach_get("co", flat)
    mw = np.array(obj.matrix_world, dtype=np.float64)
    world = flat.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    parts = mesh_parts(len(world), edges) if islands else None
    step_rows, island_rows = [], []
    for k, name in enumerate(names):
        column = W[:, k]
        if not column.any():
            continue
        if steps:
            r = weight_steps(column, edges, world, step_threshold, 3)
            if r["edges"]:
                step_rows.append({"group": name, "edges": r["edges"], "hard_edges": r["hard_edges"],
                                  "max_step": r["max_step"], "top": r["top"]})
        if islands:
            r = weight_islands(column, edges, world, parts, island_min_weight, 3)
            if r["detached"]:
                island_rows.append({"group": name, "detached": r["detached"],
                                    "detached_vertices": r["detached_vertices"],
                                    "detached_weight_sum": r["detached_weight_sum"], "top": r["top"]})
    out = {}
    if steps:
        step_rows.sort(key=lambda r: (-r["hard_edges"], -r["edges"]))
        out["weight_steps"] = {"threshold": step_threshold, "groups_with_steps": len(step_rows),
                               "edges": sum(r["edges"] for r in step_rows),
                               "hard_edges": sum(r["hard_edges"] for r in step_rows),
                               "groups": step_rows[:max_report]}
    if islands:
        island_rows.sort(key=lambda r: -r["detached_weight_sum"])
        out["weight_islands"] = {"min_weight": island_min_weight, "groups_with_detached": len(island_rows),
                                 "detached_islands": sum(r["detached"] for r in island_rows),
                                 "groups": island_rows[:max_report]}
    return out


def check_weights(objects, armature="", max_influences=4, epsilon=0.0001, normalize_tolerance=0.01,
                  symmetry_tolerance=0.1, max_report=20, overlay=False, steps=False, islands=False,
                  step_threshold=0.5, island_min_weight=0.01):
    max_report = max(0, min(int(max_report), MAX_REPORT))
    report = []
    overlay_points = []
    for name in objects:
        obj = _mesh(name)
        rig = bpy.data.objects.get(armature) if armature else _rig_of(obj)
        if armature and (rig is None or rig.type != "ARMATURE"):
            raise ToolError(f"Armature '{armature}' not found")
        deform = _deform_names(rig)
        W, names = _weights(obj, deform)
        W[W <= epsilon] = 0.0
        count = (W > 0).sum(axis=1)
        total = W.sum(axis=1)
        unweighted = np.nonzero(count == 0)[0]
        unnormalized = np.nonzero((count > 0) & (np.abs(total - 1.0) > normalize_tolerance))[0]
        over = np.nonzero(count > int(max_influences))[0]
        group_names = {g.name for g in obj.vertex_groups}
        item = {
            "object": obj.name,
            "armature": rig.name if rig else None,
            "armature_modifier": any(m.type == "ARMATURE" for m in obj.modifiers),
            "vertices": int(W.shape[0]),
            "deform_groups": len(names),
            "unweighted": {"count": int(len(unweighted)), "sample": _sample(unweighted, max_report)},
            "unnormalized": {"count": int(len(unnormalized)), "sample": _sample(unnormalized, max_report),
                             "max_error": round(float(np.abs(total[unnormalized] - 1.0).max()), 4) if len(unnormalized) else 0.0},
            "over_influence_limit": {"limit": int(max_influences), "count": int(len(over)),
                                     "max_influences": int(count.max()) if len(count) else 0,
                                     "sample": _sample(over, max_report)},
            "empty_deform_groups": [n for k, n in enumerate(names) if not W[:, k].any()][:max_report],
            "unapplied_scale": [o.name for o in (obj, rig) if o is not None
                                and any(abs(s - 1.0) > 1e-4 for s in o.scale)],
        }
        if rig is not None:
            non_deform = [g for g in group_names if g in rig.data.bones and not rig.data.bones[g].use_deform]
            item["groups_of_non_deform_bones"] = sorted(non_deform)[:max_report]
            item["other_groups"] = sorted(g for g in group_names if g not in rig.data.bones)[:max_report]
            # weights that sit on groups the armature does not deform with (dropped or exported as junk)
            Wn, extra = _weights(obj, set(non_deform) | {g for g in group_names if g not in rig.data.bones})
            Wn[Wn <= epsilon] = 0.0
            carrying = [{"group": n, "kind": "non_deform_bone" if n in non_deform else "not_a_bone",
                         "vertices": int((Wn[:, k] > 0).sum()), "max_weight": round(float(Wn[:, k].max()), 4)}
                        for k, n in enumerate(extra) if Wn[:, k].any()]
            item["weighted_non_deform_groups"] = sorted(carrying, key=lambda r: -r["vertices"])[:max_report]
        else:
            item["note"] = "No armature: every vertex group counted as deform."
        # left/right symmetry by group totals
        sums = {n: (float(W[:, k].sum()), int((W[:, k] > 0).sum())) for k, n in enumerate(names)}
        asym = []
        for n, (s, c) in sums.items():
            other, side = _mirror_name(n)
            if side != "L" or other is None:
                continue
            if other not in sums:
                if s > 0:
                    asym.append({"group": n, "mirror": other, "issue": "mirror group missing or empty"})
                continue
            s2, c2 = sums[other]
            big = max(s, s2)
            if big > 0 and abs(s - s2) / big > symmetry_tolerance:
                asym.append({"group": n, "mirror": other, "weight_sum": [round(s, 2), round(s2, 2)],
                             "vertices": [c, c2]})
        item["asymmetric_pairs"] = asym[:max_report]
        item["ok"] = not (len(unweighted) or len(unnormalized) or len(over) or asym or item["unapplied_scale"])
        if steps or islands:
            item.update(_weight_topology(obj, W, names, steps, islands, float(step_threshold),
                                         float(island_min_weight), max_report))
        report.append(item)
        if overlay:
            mw = obj.matrix_world
            for idx in list(unweighted[:500]) + list(over[:500]):
                overlay_points.append(tuple(mw @ obj.data.vertices[int(idx)].co))
    result = {"objects": report, "ok": all(i["ok"] for i in report),
              "note": "Weights of deform bones only (groups named after bones with use_deform). Symmetry compares "
                      "per-group weight totals of L/R name pairs, not per-vertex mirrors."}
    if overlay:
        from . import agent_desk
        agent_desk.overlay_draw(layer="check_weights", points=overlay_points, point_color=[1.0, 0.1, 0.6, 1.0],
                                point_size=7.0, xray=True)
        result["overlay"] = {"layer": "check_weights", "points": len(overlay_points)}
    return result


# ---------------------------------------------------------------- garment_penetration

def _signed_depths(bvh, co, max_distance):
    depth = np.full(len(co), np.nan)
    for i, p in enumerate(co):
        hit = bvh.find_nearest(Vector(p), max_distance)
        if hit[0] is None:
            continue
        loc, normal = hit[0], hit[1]
        depth[i] = -((Vector(p) - loc).dot(normal))  # >0: inside the body surface
    return depth


def garment_penetration(garment, body, frames=None, include_rest=True, tolerance=0.001, max_distance=0.05,
                        max_report=20, overlay=False):
    g_obj, b_obj = _mesh(garment), _mesh(body)
    max_report = max(0, min(int(max_report), MAX_REPORT))
    scene = bpy.context.scene
    rigs = [r for r in (_rig_of(g_obj), _rig_of(b_obj)) if r is not None]
    original_frame = scene.frame_current
    states = [("rest", None)] if include_rest and rigs else []
    for f in (frames or []):
        states.append((f"frame {int(f)}", int(f)))
    states.append(("current", original_frame))
    results, depths, current = [], {}, None
    original_pose = [(r, r.data.pose_position) for r in dict.fromkeys(rigs)]
    try:
        for label, frame in states:
            if frame is not None:
                scene.frame_set(frame)
            for rig, value in original_pose:
                rig.data.pose_position = "REST" if label == "rest" else value
            bpy.context.view_layer.update()
            dg = bpy.context.evaluated_depsgraph_get()
            b_co, b_tris, _ = _world_mesh(b_obj, dg)
            g_co, _, _ = _world_mesh(g_obj, dg)
            d = _signed_depths(_bvh(b_co, b_tris), g_co, float(max_distance))
            depths[label] = d
            if label == "current":
                current = g_co
            hit = np.nan_to_num(d, nan=-1.0)
            inside = np.nonzero(hit > tolerance)[0]
            order = inside[np.argsort(-hit[inside])]
            entry = {"pose": label, "inside_count": int(len(inside)),
                     "max_depth_mm": round(float(hit.max()) * 1000, 2) if len(hit) else 0.0,
                     "worst": [{"vertex": int(i), "depth_mm": round(float(hit[i]) * 1000, 2),
                                "location": [round(float(c), 4) for c in g_co[i]]} for i in order[:max_report]]}
            if "rest" in depths and label != "rest" and len(depths["rest"]) == len(d):
                rest = np.nan_to_num(depths["rest"], nan=-1.0)
                newer = np.nonzero(hit - np.maximum(rest, 0.0) > tolerance)[0]
                entry["deeper_than_rest_count"] = int(len(newer))
                entry["deeper_than_rest_sample"] = _sample(newer[np.argsort(-(hit - rest)[newer])], max_report)
            results.append(entry)
    finally:
        for rig, value in original_pose:
            rig.data.pose_position = value
        if scene.frame_current != original_frame:
            scene.frame_set(original_frame)
        bpy.context.view_layer.update()
    topology = len(g_obj.data.vertices) == len(depths.get("current", []))
    data = {"garment": g_obj.name, "body": b_obj.name, "rigs": [r.name for r in rigs],
            "tolerance_mm": tolerance * 1000, "max_distance_m": max_distance, "poses": results,
            "vertex_indices": "authored" if topology else "evaluated (modifiers change topology)",
            "note": "Signed distance from every evaluated garment vertex to the nearest body surface within "
                    "max_distance; depth>0 means the vertex is behind the body's surface normal. 'rest' is the "
                    "rigs' REST position; frame and pose_position are restored."}
    if overlay and current is not None:
        d = np.nan_to_num(depths["current"], nan=-1.0)
        idx = np.nonzero(d > tolerance)[0]
        idx = idx[np.argsort(-d[idx])][:2000]
        from . import agent_desk
        agent_desk.overlay_draw(layer="penetration", points=[tuple(current[i]) for i in idx],
                                point_color=[1.0, 0.1, 0.1, 1.0], point_size=6.0, xray=True,
                                labels=[{"at": list(current[i]), "text": f"{d[i] * 1000:.1f} mm"} for i in idx[:10]])
        data["overlay"] = {"layer": "penetration", "points": int(len(idx))}
    return data


# ---------------------------------------------------------------- transfer_weights_robust

def _edges(obj):
    me = obj.data
    e = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", e)
    return e.reshape(-1, 2)


def _components(n, edges, mask):
    """Union-find labels for vertices where mask is True, over edges inside the mask."""
    parent = np.arange(n)

    def find(a):
        root = a
        while parent[root] != root:
            root = parent[root]
        while parent[a] != root:
            parent[a], a = root, parent[a]
        return root

    for a, b in edges[mask[edges[:, 0]] & mask[edges[:, 1]]]:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return np.array([find(i) for i in range(n)])


def _inpaint(n, edges, known, W, max_iter=3000, tol=1e-7):
    """Harmonic fill of rows ``~known`` of W (n, G) with the uniform graph Laplacian; CG on the unknowns."""
    unknown = np.nonzero(~known)[0]
    if not len(unknown):
        return W, 0
    pos = -np.ones(n, dtype=np.int64)
    pos[unknown] = np.arange(len(unknown))
    both = np.vstack([edges, edges[:, ::-1]])
    deg = np.bincount(both[:, 0], minlength=n).astype(np.float64)
    uu = both[(~known[both[:, 0]]) & (~known[both[:, 1]])]
    uk = both[(~known[both[:, 0]]) & known[both[:, 1]]]
    b = np.zeros((len(unknown), W.shape[1]))
    np.add.at(b, pos[uk[:, 0]], W[uk[:, 1]])
    order = np.argsort(pos[uu[:, 0]], kind="stable")
    rows, cols = pos[uu[order, 0]], pos[uu[order, 1]]
    starts = np.searchsorted(rows, np.arange(len(unknown)))
    has = np.bincount(rows, minlength=len(unknown)) > 0
    d = deg[unknown][:, None]

    def matvec(x):
        y = d * x
        if len(rows):
            s = np.add.reduceat(x[cols], starts[has], axis=0)
            y[has] -= s
        return y

    x = np.zeros_like(b)
    r = b - matvec(x)
    p = r.copy()
    rs = (r * r).sum(axis=0)
    norm_b = np.maximum(np.sqrt((b * b).sum(axis=0)), 1e-12)
    it = 0
    for it in range(1, max_iter + 1):
        ap = matvec(p)
        denom = (p * ap).sum(axis=0)
        alpha = np.where(denom > 0, rs / np.maximum(denom, 1e-30), 0.0)
        x += p * alpha
        r -= ap * alpha
        rs_new = (r * r).sum(axis=0)
        if np.all(np.sqrt(rs_new) <= tol * norm_b):
            break
        p = r + p * np.where(rs > 0, rs_new / np.maximum(rs, 1e-30), 0.0)
        rs = rs_new
    out = W.copy()
    out[unknown] = x
    return out, it


def _smooth(n, edges, W, movable, iterations):
    if iterations <= 0 or not movable.any():
        return W
    both = np.vstack([edges, edges[:, ::-1]])
    deg = np.maximum(np.bincount(both[:, 0], minlength=n), 1)[:, None].astype(np.float64)
    for _ in range(int(iterations)):
        acc = np.zeros_like(W)
        np.add.at(acc, both[:, 0], W[both[:, 1]])
        avg = acc / deg
        W = np.where(movable[:, None], 0.5 * W + 0.5 * avg, W)
    return W


def transfer_weights_robust(source, targets, max_distance=0.0, max_angle=35.0, allow_flipped_normals=True,
                            smooth_iterations=2, max_influences=4, rest_pose=True, add_armature_modifier=True,
                            dry_run=False, label=""):
    src = _mesh(source)
    rig = _rig_of(src)
    names = _deform_names(rig)
    Ws, gnames = _weights(src, names)
    if not gnames:
        raise ToolError(f"'{src.name}' has no deform vertex groups to transfer")
    tgts = [_mesh(t) for t in targets]
    if src in tgts:
        raise ToolError("source cannot be a target")
    cos_limit = math.cos(math.radians(float(max_angle)))
    reports, plans = [], []
    with _RestPose([rig] + [_rig_of(t) for t in tgts], enabled=bool(rest_pose)):
        dg = bpy.context.evaluated_depsgraph_get()
        s_co, s_tris, _ = _world_mesh(src, dg)
        if len(s_co) != len(src.data.vertices):
            raise ToolError(f"'{src.name}' modifiers change topology; weights cannot be read per evaluated vertex")
        bvh = _bvh(s_co, s_tris)
        for tgt in tgts:
            t_co, _, t_no = _world_mesh(tgt, dg)
            n = len(tgt.data.vertices)
            if len(t_co) != n:
                raise ToolError(f"'{tgt.name}' modifiers change topology; disable them for the transfer")
            # paper default: 5% of the garment's bounding-box diagonal
            limit = float(max_distance) if max_distance and max_distance > 0 else                 0.05 * float(np.linalg.norm(t_co.max(axis=0) - t_co.min(axis=0)))
            W = np.zeros((n, len(gnames)))
            known = np.zeros(n, dtype=bool)
            nearest = np.zeros((n, len(gnames)))
            for i in range(n):
                hit = bvh.find_nearest(Vector(t_co[i]))
                if hit[0] is None:
                    continue
                loc, normal, tri = hit[0], hit[1], hit[2]
                a, b, c = s_tris[tri]
                pa, pb, pc = (Vector(s_co[a]), Vector(s_co[b]), Vector(s_co[c]))
                v0, v1, v2 = pb - pa, pc - pa, loc - pa
                d00, d01, d11 = v0.dot(v0), v0.dot(v1), v1.dot(v1)
                d20, d21 = v2.dot(v0), v2.dot(v1)
                den = d00 * d11 - d01 * d01
                if abs(den) < 1e-20:
                    bary = (1.0, 0.0, 0.0)
                else:
                    wv = (d11 * d20 - d01 * d21) / den
                    ww = (d00 * d21 - d01 * d20) / den
                    bary = (1.0 - wv - ww, wv, ww)
                w = bary[0] * Ws[a] + bary[1] * Ws[b] + bary[2] * Ws[c]
                nearest[i] = w
                dist = hit[3]
                cos = float(np.dot(t_no[i], np.array(normal)))
                if allow_flipped_normals:
                    cos = abs(cos)
                if dist <= limit and cos >= cos_limit:
                    W[i] = w
                    known[i] = True
            edges = _edges(tgt)
            labels = _components(n, edges, np.ones(n, dtype=bool))
            fallback = np.zeros(n, dtype=bool)
            for comp in np.unique(labels):
                members = labels == comp
                if not known[members].any():  # a loose piece (button, strap) with no reliable match
                    W[members] = nearest[members]
                    known[members] = True
                    fallback[members] = True
            inpainted = ~known
            W, iterations = _inpaint(n, edges, known, W)
            ring = inpainted.copy()
            if inpainted.any():
                touch = inpainted[edges[:, 0]] | inpainted[edges[:, 1]]
                ring[edges[touch].ravel()] = True
            W = _smooth(n, edges, W, ring, smooth_iterations)
            W = np.clip(W, 0.0, None)
            if max_influences and W.shape[1] > max_influences:
                cut = np.argpartition(-W, int(max_influences), axis=1)[:, int(max_influences):]
                np.put_along_axis(W, cut, 0.0, axis=1)
            total = W.sum(axis=1, keepdims=True)
            empty = (total[:, 0] <= 1e-12)
            W = np.where(total > 1e-12, W / np.maximum(total, 1e-12), 0.0)
            used = [k for k in range(len(gnames)) if W[:, k].any()]
            reports.append({
                "target": tgt.name, "vertices": n, "max_distance_used": round(limit, 5),
                "matched": int(known.sum() - fallback.sum()),
                "inpainted": int(inpainted.sum()),
                "loose_pieces_nearest": int(fallback.sum()),
                "left_without_weights": int(empty.sum()),
                "groups_written": len(used),
                "cg_iterations": int(iterations),
                "max_influences": int((W > 0).sum(axis=1).max()) if n else 0,
            })
            plans.append((tgt, W, used))
    if dry_run:
        return {"dry_run": True, "source": src.name, "armature": rig.name if rig else None, "targets": reports,
                "settings": {"max_distance": max_distance, "max_angle": max_angle, "rest_pose": bool(rest_pose)}}
    from .script import _push_undo
    undo = _push_undo(label or f"Robust weights from {src.name}")
    for (tgt, W, used), rep in zip(plans, reports):
        all_idx = list(range(len(tgt.data.vertices)))
        for k, gname in enumerate(gnames):
            vg = tgt.vertex_groups.get(gname)
            if k not in used:
                if vg is not None:
                    vg.remove(all_idx)
                continue
            if vg is None:
                vg = tgt.vertex_groups.new(name=gname)
            vg.remove(all_idx)
            col = W[:, k]
            for i in np.nonzero(col > 0)[0]:
                vg.add([int(i)], float(col[i]), "REPLACE")
        if add_armature_modifier and rig is not None and not any(
                m.type == "ARMATURE" and m.object == rig for m in tgt.modifiers):
            mod = tgt.modifiers.new("Armature", "ARMATURE")
            mod.object = rig
            rep["armature_modifier_added"] = True
        tgt.data.update()
    return {"dry_run": False, "undo_pushed": undo, "source": src.name, "armature": rig.name if rig else None,
            "targets": reports,
            "note": "Deform groups of the source replaced on each target; other vertex groups untouched. Check "
                    "with check_weights and garment_penetration in poses."}


# ---------------------------------------------------------------- registry

READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_NAMES = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 64}

TOOLS = {
    "check_weights": {
        "fn": check_weights,
        "description": "Weight QA for skinned meshes: unweighted and unnormalised vertices, vertices over the influence "
                       "limit (Unity: 4), empty deform groups, groups of non-deform bones and which non-deform or "
                       "non-bone groups still carry weight (vertex count, max), unapplied scale, L/R pair imbalance by "
                       "group totals (per-vertex: inspect_weight_asymmetry). Deform bones only. overlay=true marks "
                       "bad vertices with overlay_draw points. steps=true adds per-group hard weight steps along "
                       "edges (|dw| >= step_threshold), islands=true per-group detached weight islands (stray paint); "
                       "neither changes ok. One bone in detail: inspect_bone_weight_zone.",
        "inputSchema": {"type": "object", "properties": {
            "objects": _NAMES,
            "armature": {"type": "string", "default": ""},
            "max_influences": {"type": "integer", "default": 4, "minimum": 1, "maximum": 32},
            "epsilon": {"type": "number", "default": 0.0001, "minimum": 0},
            "normalize_tolerance": {"type": "number", "default": 0.01, "minimum": 0},
            "symmetry_tolerance": {"type": "number", "default": 0.1, "minimum": 0},
            "max_report": {"type": "integer", "default": 20, "minimum": 0, "maximum": MAX_REPORT},
            "overlay": {"type": "boolean", "default": False},
            "steps": {"type": "boolean", "default": False},
            "islands": {"type": "boolean", "default": False},
            "step_threshold": {"type": "number", "default": 0.5, "minimum": 0, "maximum": 1},
            "island_min_weight": {"type": "number", "default": 0.01, "minimum": 0, "maximum": 1}},
            "required": ["objects"], "additionalProperties": False},
        "annotations": READ,
    },
    "garment_penetration": {
        "fn": garment_penetration,
        "description": "Where a garment goes inside the body: signed distance of every evaluated garment vertex to the "
                       "body surface (BVH, not bounding boxes; negative max_depth_mm = clearance) at REST, at the given frames and at the current pose; "
                       "worst vertices with depth in mm and 'deeper_than_rest' counts. Frame and pose are restored. "
                       "overlay=true marks the current pose's inside vertices.",
        "inputSchema": {"type": "object", "properties": {
            "garment": {"type": "string"}, "body": {"type": "string"},
            "frames": {"type": "array", "items": {"type": "integer"}, "maxItems": 32, "default": []},
            "include_rest": {"type": "boolean", "default": True},
            "tolerance": {"type": "number", "default": 0.001, "minimum": 0},
            "max_distance": {"type": "number", "default": 0.05, "minimum": 0.0001, "maximum": 1.0},
            "max_report": {"type": "integer", "default": 20, "minimum": 0, "maximum": MAX_REPORT},
            "overlay": {"type": "boolean", "default": False}},
            "required": ["garment", "body"], "additionalProperties": False},
        "annotations": {**READ, "idempotentHint": False},
    },
    "transfer_weights_robust": {
        "fn": transfer_weights_robust,
        "description": "Skin a garment from the body (Robust Skin Weights Transfer via Weight Inpainting): body weights "
                       "are copied only where the garment vertex is within max_distance (default 5% of its bounding-box diagonal) and its normal within "
                       "max_angle of the body surface; the rest is filled by a harmonic solve over the garment mesh, "
                       "lightly smoothed, limited to max_influences and normalised. Loose pieces with no match take "
                       "the nearest weights. Runs in REST pose. dry_run=true reports without writing. Undoable.",
        "inputSchema": {"type": "object", "properties": {
            "source": {"type": "string"}, "targets": _NAMES,
            "max_distance": {"type": "number", "default": 0.0, "minimum": 0.0, "maximum": 1.0,
                             "description": "metres; 0 = 5% of the garment's bounding-box diagonal (paper default)"},
            "max_angle": {"type": "number", "default": 35.0, "minimum": 1.0, "maximum": 180.0},
            "allow_flipped_normals": {"type": "boolean", "default": True},
            "smooth_iterations": {"type": "integer", "default": 2, "minimum": 0, "maximum": 50},
            "max_influences": {"type": "integer", "default": 4, "minimum": 1, "maximum": 32},
            "rest_pose": {"type": "boolean", "default": True},
            "add_armature_modifier": {"type": "boolean", "default": True},
            "dry_run": {"type": "boolean", "default": False},
            "label": {"type": "string", "default": ""}},
            "required": ["source", "targets"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

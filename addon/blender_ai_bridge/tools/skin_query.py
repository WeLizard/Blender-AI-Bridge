# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only skin-weight queries on the open scene: vertex weights with mirror pairs,
per-vertex L/R asymmetry, the zone a bone pulls, hard weight steps and detached weight islands.

Weight part of the MeshQuery idea (bounded, typed queries instead of one-off bpy scripts);
the UV-seam part lives in ``mesh_query.py``. Every answer is compact JSON with counts, bounds and a
top-N sample, never raw per-vertex arrays.

Weights are read RAW from the authored mesh (Object Mode) or from the edit mesh (Edit Mode),
so Edit Mode selections work and Blender's auto-normalisation does not hide defects.
Coordinates are the authored (rest, pre-modifier) vertex positions. Nothing in the scene is
written: no operators, no mode switch, no undo step.
"""

from __future__ import annotations

import time

import bmesh
import bpy
import numpy as np
from mathutils.kdtree import KDTree

from .errors import ToolError
from .garment import _deform_names, _mesh, _mirror_name, _rig_of

READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
AXES = {"X": 0, "Y": 1, "Z": 2}
MAX_VERTICES = 200
MAX_TOP = 100
MAX_GROUP_ROWS = 40
MAX_HEIGHT_BINS = 60


# ---------------------------------------------------------------- snapshot

class _Skin:
    """One read of a mesh: coordinates, raw weights by group name, selection."""

    def __init__(self, name, deform_only=True, epsilon=1e-4, armature=""):
        obj = _mesh(name)
        rig = bpy.data.objects.get(armature) if armature else _rig_of(obj)
        if armature and (rig is None or rig.type != "ARMATURE"):
            raise ToolError(f"Armature '{armature}' not found")
        self.obj, self.rig = obj, rig
        deform = _deform_names(rig) if deform_only else None
        group_names = {g.index: g.name for g in obj.vertex_groups}
        keep = {i: n for i, n in group_names.items() if deform is None or n in deform}
        self.deform_filter = ("deform bones of " + rig.name) if deform is not None else "all vertex groups"
        eps = float(epsilon)
        me = obj.data
        if obj.mode == "EDIT" and me.is_editmode:
            bm = bmesh.from_edit_mesh(me)
            layer = bm.verts.layers.deform.active
            co, sel, weights = [], [], []
            for v in bm.verts:
                co.append(tuple(v.co))
                sel.append(v.select)
                weights.append({keep[g]: w for g, w in v[layer].items() if g in keep and w > eps} if layer else {})
            self.local = np.array(co, dtype=np.float64).reshape(-1, 3)
            self.selected = np.array(sel, dtype=bool)
            self.weights = weights
            self.source = "edit_mesh"
        else:
            n = len(me.vertices)
            flat = np.empty(n * 3, dtype=np.float64)
            me.vertices.foreach_get("co", flat)
            self.local = flat.reshape(-1, 3)
            sel = np.zeros(n, dtype=bool)
            me.vertices.foreach_get("select", sel)
            self.selected = sel
            self.weights = [{keep[e.group]: e.weight for e in v.groups if e.group in keep and e.weight > eps}
                            for v in me.vertices]
            self.source = "mesh"
        mw = np.array(obj.matrix_world, dtype=np.float64)
        self.world = self.local @ mw[:3, :3].T + mw[:3, 3]
        self.count = len(self.weights)
        self._edges = None

    def space(self, space):
        return self.world if space == "world" else self.local

    def edges(self):
        """(E, 2) vertex-index pairs of the same mesh the weights were read from."""
        if self._edges is None:
            me = self.obj.data
            if self.source == "edit_mesh":
                bm = bmesh.from_edit_mesh(me)
                order = {v: k for k, v in enumerate(bm.verts)}
                self._edges = np.array([(order[e.verts[0]], order[e.verts[1]]) for e in bm.edges],
                                       dtype=np.int64).reshape(-1, 2)
            else:
                self._edges = mesh_edges(me)
        return self._edges

    def column(self, group):
        return np.array([w.get(group, 0.0) for w in self.weights], dtype=np.float64)


# ---------------------------------------------------------------- weight topology (steps, islands)

def mesh_edges(me):
    """(E, 2) vertex-index pairs of an object-mode or evaluated mesh."""
    flat = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", flat)
    return flat.reshape(-1, 2)


def _labels(n, edges):
    """Connected-component label per vertex (smallest-root union-find over ``edges``)."""
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in edges.tolist():
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb
    return np.array([find(a) for a in range(n)], dtype=np.int64)


def mesh_parts(n, edges):
    """Label of the connected mesh part (loose piece) of every vertex."""
    return _labels(n, edges)


def weight_steps(w, edges, world, threshold, top_n):
    """Edges across which one group's weight jumps by at least ``threshold``.

    A hard 0->1 step inside a deforming surface shows up as a crease or tear in pose; the
    smooth falloff a joint needs spreads the same change over several edge rings."""
    if not len(edges):
        return {"threshold": threshold, "edges": 0, "hard_edges": 0, "max_step": 0.0, "top": []}
    a, b = edges[:, 0], edges[:, 1]
    dw = np.abs(w[a] - w[b])
    hit = np.nonzero(dw >= threshold)[0]
    order = hit[np.argsort(-dw[hit], kind="stable")[:top_n]]
    lengths = np.linalg.norm(world[a[order]] - world[b[order]], axis=1) if len(order) else []
    top = []
    for k, length in zip(order.tolist(), lengths):
        i, j = int(a[k]), int(b[k])
        top.append({"vertices": [i, j], "weights": [_r(w[i], 3), _r(w[j], 3)], "step": _r(dw[k], 3),
                    "edge_length": _r(length, 5), "co": _co((world[i] + world[j]) / 2)})
    return {"threshold": threshold, "edges": int(len(hit)), "hard_edges": int((dw >= 0.9).sum()),
            "max_step": _r(dw.max(), 3), "top": top}


def weight_islands(w, edges, world, parts, min_weight, top_n):
    """Pieces of one group's weight that are cut off from its main zone on the same mesh part.

    Vertices with weight > ``min_weight`` are linked along mesh edges; inside every connected mesh
    part the island with the largest weight sum is the main zone, the rest are detached islands
    (stray paint). Islands on separate loose parts (eyes, teeth, buttons) are their own main zone."""
    member = w > min_weight
    idx = np.nonzero(member)[0]
    if not len(idx):
        return {"min_weight": min_weight, "islands": 0, "detached": 0, "detached_vertices": 0, "top": []}
    local = np.full(len(w), -1, dtype=np.int64)
    local[idx] = np.arange(len(idx))
    sub = edges[member[edges[:, 0]] & member[edges[:, 1]]]
    labels = _labels(len(idx), local[sub])
    islands = {}
    for v, label in zip(idx.tolist(), labels.tolist()):
        islands.setdefault(label, []).append(v)
    main = {}
    rows = []
    for label, verts in islands.items():
        verts = np.array(verts, dtype=np.int64)
        ws = w[verts]
        k = int(np.argmax(ws))
        row = {"part": int(parts[verts[0]]), "vertices": int(len(verts)), "weight_sum": float(ws.sum()),
               "max_weight": float(ws[k]), "vertex": int(verts[k]), "verts": verts}
        rows.append(row)
        best = main.get(row["part"])
        if best is None or row["weight_sum"] > best["weight_sum"]:
            main[row["part"]] = row
    detached = [r for r in rows if main[r["part"]] is not r]
    detached.sort(key=lambda r: -r["weight_sum"])
    top = []
    for r in detached[:top_n]:
        m = main[r["part"]]
        centroid = world[r["verts"]].mean(axis=0)
        main_centroid = world[m["verts"]].mean(axis=0)
        top.append({"vertices": r["vertices"], "weight_sum": _r(r["weight_sum"], 3), "max_weight": _r(r["max_weight"], 3),
                    "vertex": r["vertex"], "co": _co(centroid),
                    "distance_to_main": _r(np.linalg.norm(centroid - main_centroid)),
                    "main_zone_vertices": m["vertices"]})
    return {"min_weight": min_weight, "islands": len(rows), "parts_with_weight": len(main),
            "detached": len(detached), "detached_vertices": int(sum(r["vertices"] for r in detached)),
            "detached_weight_sum": _r(sum(r["weight_sum"] for r in detached), 3), "top": top}


def _r(value, digits=4):
    return round(float(value), digits)


def _co(values):
    return [_r(x) for x in values]


def _top_weights(weights, limit):
    return [[name, _r(w, 3)] for name, w in sorted(weights.items(), key=lambda kv: -kv[1])[:limit]]


def _swap(weights):
    """Weights of a mirror vertex renamed to this side: thigh.r -> thigh.l, .R <-> .L, etc."""
    out = {}
    for name, w in weights.items():
        other = _mirror_name(name)[0] or name
        out[other] = out.get(other, 0.0) + w
    return out


def _pair_delta(a, b_swapped):
    return {k: a.get(k, 0.0) - b_swapped.get(k, 0.0) for k in set(a) | set(b_swapped)}


def _mirror_tree(coords):
    kd = KDTree(len(coords))
    for i, c in enumerate(coords):
        kd.insert(c, i)
    kd.balance()
    return kd


def _reflect(point, axis):
    p = list(point)
    p[axis] = -p[axis]
    return p


def _revision():
    """Last lease revision of the scene without fingerprinting it (a full fingerprint costs
    seconds on a character file). A hint for tying answers together, not freshness evidence:
    ``changed_since`` is true when anything changed after that revision was computed."""
    from .. import revision_context
    if revision_context.TRACKER is None:
        return None
    try:
        revision, changed = revision_context.TRACKER.peek()
    except ValueError:
        return None
    return {"last_observed": revision, "changed_since": bool(changed)}


# ---------------------------------------------------------------- inspect_vertex_weights

def inspect_vertex_weights(object, vertices=None, selected=False, mirror=True, axis="X", space="local",
                           mirror_tolerance=0.002, deform_only=True, armature="", epsilon=1e-4, max_groups=8):
    started = time.perf_counter()
    skin = _Skin(object, deform_only, epsilon, armature)
    indices = [int(i) for i in (vertices or [])]
    bad = [i for i in indices if i < 0 or i >= skin.count]
    if bad:
        raise ToolError(f"Vertex indices out of range 0..{skin.count - 1}: {bad[:10]}")
    total_selected = int(skin.selected.sum())
    if selected:
        indices += [int(i) for i in np.nonzero(skin.selected)[0] if int(i) not in indices]
    if not indices:
        raise ToolError("NO_VERTICES: pass vertices=[...] or selected=true with vertices selected"
                        f" (selected now: {total_selected})")
    truncated = len(indices) > MAX_VERTICES
    indices = indices[:MAX_VERTICES]
    ax = AXES[axis]
    coords = skin.space(space)
    kd = _mirror_tree(coords) if mirror else None
    rows = []
    for i in indices:
        w = skin.weights[i]
        row = {"vertex": i, "co": _co(skin.world[i]), "groups": len(w), "sum": _r(sum(w.values())),
               "weights": _top_weights(w, max_groups)}
        if kd is not None:
            _, j, dist = kd.find(_reflect(coords[i], ax))
            if j is None or dist > mirror_tolerance:
                row["mirror"] = {"vertex": None, "nearest": j, "nearest_distance": _r(dist, 6) if j is not None else None}
            else:
                swapped = _swap(skin.weights[j])
                delta = _pair_delta(w, swapped)
                row["mirror"] = {
                    "vertex": j, "distance": _r(dist, 6), "self": j == i,
                    "weights": _top_weights(skin.weights[j], max_groups),
                    "diff": _r(sum(abs(d) for d in delta.values())),
                    "delta": [[k, _r(d, 3)] for k, d in sorted(delta.items(), key=lambda kv: -abs(kv[1]))
                              if abs(d) > epsilon][:max_groups],
                }
        rows.append(row)
    return {
        "object": skin.obj.name, "armature": skin.rig.name if skin.rig else None, "source": skin.source,
        "vertices_total": skin.count, "selected_total": total_selected, "returned": len(rows), "truncated": truncated,
        "mirror": {"axis": axis, "space": space, "tolerance": mirror_tolerance} if mirror else None,
        "weights_filter": skin.deform_filter, "rows": rows, "revision": _revision(),
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "note": "Raw weights of authored rest positions. delta = this vertex minus its mirror with group names "
                "swapped (.l<->.r, .L<->.R, Left<->Right); diff = sum of |delta|.",
    }


# ---------------------------------------------------------------- inspect_weight_asymmetry

def inspect_weight_asymmetry(object, threshold=0.2, axis="X", space="local", mirror_tolerance=0.002,
                             center_band=0.0005, groups=None, deform_only=True, armature="", epsilon=1e-4,
                             top_n=12, max_groups=6, height_axis="Z", height_step=0.1):
    started = time.perf_counter()
    skin = _Skin(object, deform_only, epsilon, armature)
    ax, hx = AXES[axis], AXES[height_axis]
    coords = skin.space(space)
    only = None
    if groups:
        only = set(groups) | {(_mirror_name(g)[0] or g) for g in groups}
    kd = _mirror_tree(coords)
    side = coords[:, ax] > center_band
    center = np.abs(coords[:, ax]) <= center_band
    matched_other = set()
    unpaired = []
    found = []  # (diff, i, j, delta)
    checked = 0

    def weights_of(k):
        w = skin.weights[k]
        return w if only is None else {n: v for n, v in w.items() if n in only}

    for i in np.nonzero(side | center)[0]:
        i = int(i)
        if center[i]:
            j = i
        else:
            _, j, dist = kd.find(_reflect(coords[i], ax))
            if j is None or dist > mirror_tolerance or side[j] or center[j]:
                unpaired.append(i)
                continue
            matched_other.add(j)
        checked += 1
        delta = _pair_delta(weights_of(i), _swap(weights_of(j)))
        diff = sum(abs(d) for d in delta.values())
        if diff > threshold:
            found.append((diff, i, j, delta))
    other_side = np.nonzero(coords[:, ax] < -center_band)[0]
    unmatched_other = [int(k) for k in other_side if int(k) not in matched_other]
    found.sort(key=lambda item: -item[0])

    by_group = {}
    for diff, i, j, delta in found:
        for name, d in delta.items():
            if abs(d) <= epsilon:
                continue
            row = by_group.setdefault(name, [0, 0.0, 0.0])
            row[0] += 1
            row[1] += abs(d)
            row[2] = max(row[2], abs(d))
    group_rows = [{"group": n, "vertices": c, "sum_abs_delta": _r(s, 3), "max_abs_delta": _r(m, 3)}
                  for n, (c, s, m) in sorted(by_group.items(), key=lambda kv: -kv[1][1])][:MAX_GROUP_ROWS]

    heights = {}
    step = float(height_step)
    for diff, i, j, delta in found:
        b = int(np.floor(skin.world[i][hx] / step))
        row = heights.setdefault(b, [0, 0.0])
        row[0] += 1
        row[1] = max(row[1], diff)
    height_rows = [{"from": _r(b * step, 3), "to": _r((b + 1) * step, 3), "vertices": c, "max_diff": _r(m, 3)}
                   for b, (c, m) in sorted(heights.items())]
    if len(height_rows) > MAX_HEIGHT_BINS:
        height_rows = sorted(height_rows, key=lambda r: -r["vertices"])[:MAX_HEIGHT_BINS]
        height_rows.sort(key=lambda r: r["from"])

    top = []
    for diff, i, j, delta in found[:top_n]:
        top.append({
            "vertex": i, "mirror": j, "diff": _r(diff, 3), "co": _co(skin.world[i]),
            "weights": _top_weights(weights_of(i), max_groups),
            "mirror_weights_swapped": _top_weights(_swap(weights_of(j)), max_groups),
            "delta": [[k, _r(d, 3)] for k, d in sorted(delta.items(), key=lambda kv: -abs(kv[1]))
                      if abs(d) > epsilon][:max_groups],
        })
    diffs = [item[0] for item in found]
    return {
        "object": skin.obj.name, "armature": skin.rig.name if skin.rig else None, "source": skin.source,
        "vertices_total": skin.count, "weights_filter": skin.deform_filter,
        "groups_filter": sorted(only) if only else None,
        "mirror": {"axis": axis, "space": space, "tolerance": mirror_tolerance, "center_band": center_band,
                   "checked_side": "+" + axis},
        "pairs_checked": checked, "center_vertices": int(center.sum()),
        "unpaired": {"count": len(unpaired), "sample": unpaired[:20]},
        "unmatched_other_side": {"count": len(unmatched_other), "sample": unmatched_other[:20]},
        "threshold": threshold, "asymmetric": len(found),
        "max_diff": _r(max(diffs), 3) if diffs else 0.0,
        "mean_diff": _r(sum(diffs) / len(diffs), 3) if diffs else 0.0,
        "by_group": group_rows,
        "by_height": {"axis": height_axis, "step": step, "bins": height_rows},
        "top": top, "revision": _revision(),
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "note": "Each +side vertex is paired with the nearest vertex at its mirrored position; center-band vertices "
                "are compared with themselves. diff = sum over groups of |w - w_mirror| after swapping L/R names. "
                "by_group names are from the +side vertex; by_height uses world coordinates.",
    }


# ---------------------------------------------------------------- inspect_bone_weight_zone

def _segment_distance(points, head, tail):
    seg = tail - head
    length2 = float(seg @ seg)
    if length2 <= 1e-18:
        return np.linalg.norm(points - head, axis=1)
    t = np.clip((points - head) @ seg / length2, 0.0, 1.0)
    return np.linalg.norm(points - (head + t[:, None] * seg), axis=1)


def _zone(skin, group, threshold):
    idx = np.array([i for i, w in enumerate(skin.weights) if w.get(group, 0.0) > threshold], dtype=np.int64)
    weights = np.array([skin.weights[i][group] for i in idx], dtype=np.float64)
    return idx, weights


def _zone_summary(skin, idx, weights):
    if not len(idx):
        return {"vertices": 0}
    pts = skin.world[idx]
    k = int(np.argmax(weights))
    centroid = (pts * weights[:, None]).sum(axis=0) / weights.sum()
    return {
        "vertices": int(len(idx)), "weight_sum": _r(weights.sum(), 3),
        "max": {"weight": _r(weights[k], 3), "vertex": int(idx[k])},
        "full_weight_vertices": int((weights >= 0.999).sum()),
        "centroid": _co(centroid), "bounds": {"min": _co(pts.min(axis=0)), "max": _co(pts.max(axis=0))},
    }


def inspect_bone_weight_zone(object, bone, threshold=0.01, sphere=None, box=None, armature="", top_n=10,
                             compare_mirror=True, mirror_space="local", axis="X", steps=True, islands=True,
                             step_threshold=0.5):
    started = time.perf_counter()
    skin = _Skin(object, False, 0.0, armature)
    if bone not in {g.name for g in skin.obj.vertex_groups}:
        raise ToolError(f"Vertex group '{bone}' not found on '{skin.obj.name}'")
    idx, weights = _zone(skin, bone, threshold)
    out = {"object": skin.obj.name, "armature": skin.rig.name if skin.rig else None, "source": skin.source,
           "bone": bone, "threshold": threshold, **_zone_summary(skin, idx, weights)}

    bone_data = skin.rig.data.bones.get(bone) if skin.rig is not None else None
    if bone_data is not None and len(idx):
        rm = skin.rig.matrix_world
        head = np.array(rm @ bone_data.head_local, dtype=np.float64)
        tail = np.array(rm @ bone_data.tail_local, dtype=np.float64)
        dist = _segment_distance(skin.world[idx], head, tail)
        order = np.argsort(-dist)[:top_n]
        out["bone_rest"] = {"head": _co(head), "tail": _co(tail), "length": _r(np.linalg.norm(tail - head)),
                            "use_deform": bool(bone_data.use_deform)}
        out["distance_to_bone"] = {
            "max": _r(dist.max()), "p50": _r(np.percentile(dist, 50)), "p90": _r(np.percentile(dist, 90)),
            "p99": _r(np.percentile(dist, 99)),
            "weighted_mean": _r((dist * weights).sum() / weights.sum()),
            "farthest": [{"vertex": int(idx[k]), "co": _co(skin.world[idx[k]]), "weight": _r(weights[k], 3),
                          "distance": _r(dist[k])} for k in order],
        }
    elif skin.rig is not None and bone_data is None:
        out["bone_rest"] = None
        out["note_bone"] = f"'{bone}' is a vertex group but not a bone of {skin.rig.name}"

    region = None
    if sphere is not None and len(idx):
        c = np.array(sphere["center"], dtype=np.float64)
        inside = np.linalg.norm(skin.world[idx] - c, axis=1) <= float(sphere["radius"])
        region = {"kind": "sphere", "center": _co(c), "radius": sphere["radius"]}
    elif box is not None and len(idx):
        lo, hi = np.array(box["min"], dtype=np.float64), np.array(box["max"], dtype=np.float64)
        pts = skin.world[idx]
        inside = np.all((pts >= lo) & (pts <= hi), axis=1)
        region = {"kind": "box", "min": _co(lo), "max": _co(hi)}
    if region is not None:
        outside = np.nonzero(~inside)[0]
        ow = weights[outside]
        order = outside[np.argsort(-ow)[:top_n]]
        region.update({
            "inside": int(inside.sum()), "outside": int(len(outside)),
            "outside_weight_sum": _r(ow.sum(), 3) if len(outside) else 0.0,
            "outside_max_weight": _r(ow.max(), 3) if len(outside) else 0.0,
            "outside_top": [{"vertex": int(idx[k]), "co": _co(skin.world[idx[k]]), "weight": _r(weights[k], 3)}
                            for k in order],
        })
        out["region"] = region

    if compare_mirror:
        other = _mirror_name(bone)[0]
        if other and other in {g.name for g in skin.obj.vertex_groups}:
            midx, mw = _zone(skin, other, threshold)
            summary = _zone_summary(skin, midx, mw)
            if len(midx) and len(idx):
                ax = AXES[axis]
                coords = skin.space(mirror_space)
                c1 = (coords[idx] * weights[:, None]).sum(axis=0) / weights.sum()
                c2 = (coords[midx] * mw[:, None]).sum(axis=0) / mw.sum()
                summary["centroid_mirror_offset"] = _r(np.linalg.norm(c1 - np.array(_reflect(c2, ax))))
            out["mirror"] = {"bone": other, **summary}
        else:
            out["mirror"] = {"bone": other, "vertices": None, "note": "no mirror name or no such vertex group"}
    if steps or islands:
        column = skin.column(bone)
        edges = skin.edges()
        if steps:
            out["steps"] = weight_steps(column, edges, skin.world, float(step_threshold), top_n)
        if islands:
            parts = mesh_parts(skin.count, edges)
            out["islands"] = weight_islands(column, edges, skin.world, parts, float(threshold), top_n)
    out["revision"] = _revision()
    out["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    out["note"] = ("Raw weights of authored rest positions in world space. distance_to_bone is to the rest bone "
                   "segment head-tail; large p99/max means the bone pulls weight far from its joint. steps: mesh "
                   "edges where this group's weight jumps by >= step_threshold (hard_edges: >= 0.9). islands: "
                   "pieces of the zone (weight > threshold) cut off from the main zone on the same mesh part.")
    return out


_VEC3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_COMMON = {
    "object": {"type": "string", "description": "mesh object name"},
    "armature": {"type": "string", "default": "", "description": "default: the Armature modifier's object or parent"},
    "axis": {"type": "string", "enum": ["X", "Y", "Z"], "default": "X", "description": "mirror axis"},
    "space": {"type": "string", "enum": ["local", "world"], "default": "local",
              "description": "space of the mirror plane (axis = 0) and of mirror_tolerance"},
    "mirror_tolerance": {"type": "number", "default": 0.002, "minimum": 0},
    "deform_only": {"type": "boolean", "default": True, "description": "only groups of deform bones"},
    "epsilon": {"type": "number", "default": 0.0001, "minimum": 0, "description": "weights at or below are ignored"},
}

TOOLS = {
    "inspect_vertex_weights": {
        "fn": inspect_vertex_weights,
        "description": "Raw skin weights of given vertices (or the current selection, Edit Mode included) and of "
                       "their mirror vertices found by a KD-tree at the reflected position; mirror weights are "
                       "compared with L/R group names swapped (.l/.r, .L/.R, Left/Right): per-group delta and diff. "
                       f"Up to {MAX_VERTICES} vertices. Read-only, compact JSON.",
        "inputSchema": {"type": "object", "properties": {
            **_COMMON,
            "vertices": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": MAX_VERTICES, "default": []},
            "selected": {"type": "boolean", "default": False, "description": "add the selected vertices"},
            "mirror": {"type": "boolean", "default": True},
            "max_groups": {"type": "integer", "default": 8, "minimum": 1, "maximum": 32}},
            "required": ["object"], "additionalProperties": False},
        "annotations": READ,
    },
    "inspect_weight_asymmetry": {
        "fn": inspect_weight_asymmetry,
        "description": "Per-vertex left/right weight asymmetry of a skinned mesh: every +side vertex is paired with "
                       "its mirror (KD-tree, tolerance), weights compared after swapping L/R names. Returns how many "
                       "pairs exceed threshold (sum of |dw|), the top-N with both weight sets, a breakdown by group "
                       "and by height band, and unpaired vertices. Optional groups filter. Read-only, compact JSON.",
        "inputSchema": {"type": "object", "properties": {
            **_COMMON,
            "threshold": {"type": "number", "default": 0.2, "minimum": 0},
            "center_band": {"type": "number", "default": 0.0005, "minimum": 0,
                            "description": "|coordinate| on the mirror axis at or below = center vertex, compared with itself"},
            "groups": {"type": "array", "items": {"type": "string"}, "maxItems": 64, "default": [],
                       "description": "only these groups and their mirrors"},
            "top_n": {"type": "integer", "default": 12, "minimum": 0, "maximum": MAX_TOP},
            "max_groups": {"type": "integer", "default": 6, "minimum": 1, "maximum": 32},
            "height_axis": {"type": "string", "enum": ["X", "Y", "Z"], "default": "Z"},
            "height_step": {"type": "number", "default": 0.1, "minimum": 0.001}},
            "required": ["object"], "additionalProperties": False},
        "annotations": READ,
    },
    "inspect_bone_weight_zone": {
        "fn": inspect_bone_weight_zone,
        "description": "Where one bone's vertex group pulls: vertices above threshold, weight sum, max and its vertex, "
                       "weighted centroid, world bounds, distance to the rest bone segment (percentiles and farthest "
                       "vertices: a bone taking weight far from its joint), optional sphere/box with the weighted "
                       "vertices outside it, the mirror bone's zone for comparison, hard weight steps along mesh "
                       "edges and detached weight islands (stray paint cut off from the main zone). Read-only, "
                       "compact JSON.",
        "inputSchema": {"type": "object", "properties": {
            "object": _COMMON["object"], "armature": _COMMON["armature"], "axis": _COMMON["axis"],
            "bone": {"type": "string", "description": "vertex group / bone name"},
            "threshold": {"type": "number", "default": 0.01, "minimum": 0},
            "sphere": {"type": "object", "properties": {"center": _VEC3, "radius": {"type": "number", "minimum": 0}},
                       "required": ["center", "radius"], "additionalProperties": False,
                       "description": "world space; reports weighted vertices outside it"},
            "box": {"type": "object", "properties": {"min": _VEC3, "max": _VEC3},
                    "required": ["min", "max"], "additionalProperties": False, "description": "world space AABB"},
            "top_n": {"type": "integer", "default": 10, "minimum": 0, "maximum": MAX_TOP},
            "compare_mirror": {"type": "boolean", "default": True},
            "mirror_space": {"type": "string", "enum": ["local", "world"], "default": "local"},
            "steps": {"type": "boolean", "default": True, "description": "report hard weight steps along edges"},
            "islands": {"type": "boolean", "default": True, "description": "report detached weight islands"},
            "step_threshold": {"type": "number", "default": 0.5, "minimum": 0, "maximum": 1,
                               "description": "weight jump across one edge counted as a step"}},
            "required": ["object", "bone"], "additionalProperties": False},
        "annotations": READ,
    },
}

# SPDX-License-Identifier: GPL-3.0-or-later
"""Disposable background Blender worker for MeshQuery trial UV unwrapping.

Run via:
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
        --python mesh_query_unwrap_worker.py -- in.json out.json

Pure-math helpers (_area2, _clip_tri2, _weighted_percentile) are shared with mesh_query.py;
main() runs only in the disposable background worker.
"""

from __future__ import annotations

import json
import math
import sys

import bmesh
import bpy
from mathutils import Vector

UV_LAYER_NAME = "UV_MQ_TRIAL"


def _fan_tri_metrics(face, uv_layer):
    """Return list of (world_area, signed_uv_area, conformal_s1_over_s2) per fan tri."""
    out = []
    loops = face.loops
    if len(loops) < 3:
        return out
    p0 = loops[0].vert.co
    u0 = loops[0][uv_layer].uv
    for i in range(1, len(loops) - 1):
        p1 = loops[i].vert.co
        p2 = loops[i + 1].vert.co
        u1v = loops[i][uv_layer].uv
        u2v = loops[i + 1][uv_layer].uv
        e1 = p1 - p0
        e2 = p2 - p0
        cross = e1.cross(e2)
        a3 = cross.length * 0.5
        if a3 < 1e-12:
            continue
        x = e1.normalized()
        n = cross.normalized()
        y = n.cross(x)
        q1x = e1.dot(x)
        q2x = e2.dot(x)
        q2y = e2.dot(y)
        du1x = float(u1v.x - u0.x)
        du1y = float(u1v.y - u0.y)
        du2x = float(u2v.x - u0.x)
        du2y = float(u2v.y - u0.y)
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
        out.append((a3, au, conf))
    return out


def _cross2(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _signed_area2(points):
    total = 0.0
    n = len(points)
    for i in range(n):
        a = points[i]
        b = points[(i + 1) % n]
        total += a[0] * b[1] - b[0] * a[1]
    return total * 0.5


def _area2(points):
    if len(points) < 3:
        return 0.0
    total = 0.0
    p0 = points[0]
    for i in range(1, len(points) - 1):
        total += _cross2(p0, points[i], points[i + 1])
    return abs(total) * 0.5


def _intersect2(a, b, p, q):
    a1 = b[1] - a[1]
    b1 = a[0] - b[0]
    c1 = a1 * a[0] + b1 * a[1]
    a2 = q[1] - p[1]
    b2 = p[0] - q[0]
    c2 = a2 * p[0] + b2 * p[1]
    det = a1 * b2 - a2 * b1
    if abs(det) < 1e-14:
        return b
    return ((b2 * c1 - b1 * c2) / det, (a1 * c2 - a2 * c1) / det)


def _clip_tri2(subject, clip):
    if _area2(clip) <= 1e-14:
        return []
    if _signed_area2(clip) < 0.0:
        clip = (clip[0], clip[2], clip[1])
    poly = list(subject)
    for idx in range(3):
        if not poly:
            break
        p = clip[idx]
        q = clip[(idx + 1) % 3]
        out = []
        n = len(poly)
        for cur in range(n):
            a = poly[cur]
            b = poly[(cur + 1) % n]
            ina = _cross2(p, q, a) >= -1e-12
            inb = _cross2(p, q, b) >= -1e-12
            if ina:
                out.append(a)
            if ina != inb:
                out.append(_intersect2(a, b, p, q))
        poly = out
    return poly


def _weighted_percentile(pairs, q):
    """Area-weighted quantile for (value, weight) pairs."""
    if not pairs:
        return 0.0
    items = sorted(pairs, key=lambda kv: kv[0])
    total = sum(w for _, w in items)
    if total <= 0.0:
        return items[-1][0]
    target = q * total
    acc = 0.0
    for val, w in items:
        acc += w
        if acc >= target:
            return val
    return items[-1][0]


def _flood_charts(bm):
    """Partition faces into charts bounded by seams or non-manifold edges."""
    seen = set()
    charts = []
    for f0 in bm.faces:
        if f0.index in seen:
            continue
        stack = [f0]
        seen.add(f0.index)
        group = []
        while stack:
            f = stack.pop()
            group.append(f)
            for e in f.edges:
                if e.seam or len(e.link_faces) != 2:
                    continue
                for g in e.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        stack.append(g)
        charts.append(group)
    charts.sort(key=lambda g: -len(g))
    return charts


def _compute_uv_overlap(bm, uv_layer, face_to_chart, max_pair_checks):
    tris = []
    for f in bm.faces:
        loops = f.loops
        if len(loops) < 3:
            continue
        uvs = [(float(lp[uv_layer].uv.x), float(lp[uv_layer].uv.y)) for lp in loops]
        cid = face_to_chart.get(f.index, -1)
        for i in range(1, len(uvs) - 1):
            tri = (uvs[0], uvs[i], uvs[i + 1])
            if not all(math.isfinite(c) for pt in tri for c in pt):
                continue
            area = _area2(tri)
            if area <= 1e-12:
                continue
            xs = (tri[0][0], tri[1][0], tri[2][0])
            ys = (tri[0][1], tri[1][1], tri[2][1])
            tris.append({
                "poly": f.index,
                "chart": cid,
                "uv": tri,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
            })

    if not tris:
        return {
            "overlap_area": 0.0,
            "self_chart_overlap_area": 0.0,
            "inter_chart_overlap_area": 0.0,
            "overlapping_face_pairs_count": 0,
            "truncated": False,
        }

    min_x = min(t["bbox"][0] for t in tris)
    min_y = min(t["bbox"][1] for t in tris)
    max_x = max(t["bbox"][2] for t in tris)
    max_y = max(t["bbox"][3] for t in tris)
    span_x = max(max_x - min_x, 1e-6)
    span_y = max(max_y - min_y, 1e-6)
    grid_n = 32
    cells = {}
    for idx, t in enumerate(tris):
        bx0, by0, bx1, by1 = t["bbox"]
        gx0 = max(0, min(grid_n - 1, int(((bx0 - min_x) / span_x) * grid_n)))
        gx1 = max(0, min(grid_n - 1, int(((bx1 - min_x) / span_x) * grid_n)))
        gy0 = max(0, min(grid_n - 1, int(((by0 - min_y) / span_y) * grid_n)))
        gy1 = max(0, min(grid_n - 1, int(((by1 - min_y) / span_y) * grid_n)))
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                cells.setdefault((gx, gy), []).append(idx)

    seen_tri_pairs = set()
    face_pairs = set()
    self_overlap = 0.0
    inter_overlap = 0.0
    checks = 0
    truncated = False

    for cell_tris in cells.values():
        m = len(cell_tris)
        if m < 2:
            continue
        for p_i in range(m):
            i = cell_tris[p_i]
            ti = tris[i]
            bi = ti["bbox"]
            for p_j in range(p_i + 1, m):
                j = cell_tris[p_j]
                if i == j:
                    continue
                pair_key = (i, j) if i < j else (j, i)
                if pair_key in seen_tri_pairs:
                    continue
                seen_tri_pairs.add(pair_key)
                tj = tris[j]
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
                clipped = _clip_tri2(ti["uv"], tj["uv"])
                area = _area2(clipped)
                if area <= 1e-10:
                    continue
                if ti["chart"] == tj["chart"]:
                    self_overlap += area
                else:
                    inter_overlap += area
                fp = (ti["poly"], tj["poly"]) if ti["poly"] < tj["poly"] else (tj["poly"], ti["poly"])
                face_pairs.add(fp)
            if truncated:
                break
        if truncated:
            break

    return {
        "overlap_area": round(self_overlap + inter_overlap, 8),
        "self_chart_overlap_area": round(self_overlap, 8),
        "inter_chart_overlap_area": round(inter_overlap, 8),
        "overlapping_face_pairs_count": len(face_pairs),
        "truncated": truncated,
    }


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) < 2:
        raise RuntimeError("Usage: mesh_query_unwrap_worker.py -- in.json out.json")
    in_path, out_path = args[0], args[1]
    with open(in_path, encoding="utf-8") as handle:
        data = json.load(handle)

    verts_world = [tuple(float(v) for v in co) for co in data["verts_world"]]
    polys = [tuple(int(i) for i in f) for f in data["polys"]]
    cuts = {tuple(sorted((int(a), int(b)))) for a, b in data.get("cuts") or []}
    req_method = str(data.get("method") or "AUTO")
    margin = float(data.get("margin", 0.02))
    pack_islands = bool(data.get("pack_islands", True))
    max_pair_checks = int(data.get("max_pair_checks", 200000))

    scene = bpy.context.scene
    for other in list(scene.collection.objects):
        scene.collection.objects.unlink(other)

    me = bpy.data.meshes.new("mq_trial")
    me.from_pydata(verts_world, [], polys)
    me.update()

    for e in me.edges:
        pair = (e.vertices[0], e.vertices[1]) if e.vertices[0] < e.vertices[1] else (e.vertices[1], e.vertices[0])
        e.use_seam = pair in cuts

    uv_layer = me.uv_layers.new(name=UV_LAYER_NAME)
    me.uv_layers.active = uv_layer

    obj = bpy.data.objects.new("mq_trial", me)
    scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    method_order = ("ANGLE_BASED", "CONFORMAL", "MINIMUM_STRETCH") if req_method == "AUTO" else (req_method,)

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bm = bmesh.from_edit_mesh(me)
    bm.faces.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm_uv = bm.loops.layers.uv.get(UV_LAYER_NAME) or bm.loops.layers.uv.active

    chart_groups = _flood_charts(bm)
    chart_face_ids = [[f.index for f in grp] for grp in chart_groups]
    face_to_chart = {}
    for cid, grp_ids in enumerate(chart_face_ids):
        for fi in grp_ids:
            face_to_chart[fi] = cid

    failed_charts = []
    chart_methods = {}
    for cid, grp_ids in enumerate(chart_face_ids):
        gset = set(grp_ids)
        for f in bm.faces:
            f.select_set(f.index in gset)
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        ok = False
        used = None
        for m in method_order:
            for f in bm.faces:
                if f.index in gset:
                    for lp in f.loops:
                        lp[bm_uv].uv = (0.0, 0.0)
            bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
            try:
                res = bpy.ops.uv.unwrap(method=m, margin=0.0 if pack_islands else margin)
            except (TypeError, RuntimeError):
                res = {"CANCELLED"}
            bm = bmesh.from_edit_mesh(me)
            bm.faces.ensure_lookup_table()
            bm_uv = bm.loops.layers.uv.get(UV_LAYER_NAME) or bm.loops.layers.uv.active
            if "FINISHED" not in res:
                continue
            us = []
            vs = []
            for fi in grp_ids:
                for lp in bm.faces[fi].loops:
                    uv = lp[bm_uv].uv
                    us.append(float(uv.x))
                    vs.append(float(uv.y))
            if us and all(math.isfinite(x) for x in us) and all(math.isfinite(y) for y in vs):
                if (max(us) - min(us) > 1e-6) or (max(vs) - min(vs) > 1e-6):
                    ok = True
                    used = m
                    break
        chart_methods[cid] = used
        if not ok:
            failed_charts.append(cid)

    if pack_islands and chart_face_ids and len(failed_charts) < len(chart_face_ids):
        for f in bm.faces:
            f.select_set(True)
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
        try:
            bpy.ops.uv.select_all(action="SELECT")
            bpy.ops.uv.pack_islands(margin=margin)
        except (TypeError, RuntimeError):
            pass

    bpy.ops.object.mode_set(mode="OBJECT")

    bm_eval = bmesh.new()
    bm_eval.from_mesh(me)
    bm_eval.faces.ensure_lookup_table()
    eval_uv = bm_eval.loops.layers.uv.get(UV_LAYER_NAME) or bm_eval.loops.layers.uv.active

    chart_metrics = []
    all_stretch_pairs = []
    all_conf_pairs = []
    total_uv_area = 0.0
    total_world_area = 0.0
    total_foldover = 0
    zero_uv_charts = 0
    bad2_world_area = 0.0

    for cid, grp_ids in enumerate(chart_face_ids):
        ms = []
        for fi in grp_ids:
            ms.extend(_fan_tri_metrics(bm_eval.faces[fi], eval_uv))
        a3 = sum(m[0] for m in ms)
        au = sum(abs(m[1]) for m in ms)
        total_world_area += a3
        total_uv_area += au
        row = {
            "chart_id": cid,
            "face_count": len(grp_ids),
            "method_used": chart_methods.get(cid),
            "world_area": round(a3, 6),
            "uv_area": round(au, 6),
            "zero_uv": bool(a3 <= 0.0 or au <= 1e-12),
        }
        if row["zero_uv"]:
            zero_uv_charts += 1
            row.update({
                "area_stretch_mean": 0.0,
                "area_stretch_p95": 0.0,
                "area_stretch_max": 0.0,
                "bad2_area_share": 1.0,
                "conformal_mean": 0.0,
                "conformal_p95": 0.0,
                "conformal_max": 0.0,
                "signed_pos_tris": 0,
                "signed_neg_tris": 0,
                "foldover_tris": 0,
                "is_mirrored_chart": False,
                "texel_density_1k": 0.0,
            })
            chart_metrics.append(row)
            continue

        scale = au / a3
        chart_stretch = []
        chart_conf = []
        pos_tris = 0
        neg_tris = 0
        bad2_area = 0.0
        for tri_a3, tri_au, conf in ms:
            r = abs(tri_au) / max(tri_a3, 1e-18) / max(scale, 1e-18)
            k = min(1e6, max(r, 1.0 / max(r, 1e-18)))
            chart_stretch.append((k, tri_a3))
            chart_conf.append((conf, tri_a3))
            all_stretch_pairs.append((k, tri_a3))
            all_conf_pairs.append((conf, tri_a3))
            if k > 2.0:
                bad2_area += tri_a3
                bad2_world_area += tri_a3
            if tri_au > 1e-14:
                pos_tris += 1
            elif tri_au < -1e-14:
                neg_tris += 1
        foldover = min(pos_tris, neg_tris)
        total_foldover += foldover
        row.update({
            "area_stretch_mean": round(sum(w * v for v, w in chart_stretch) / a3, 4),
            "area_stretch_p95": round(_weighted_percentile(chart_stretch, 0.95), 4),
            "area_stretch_max": round(max(v for v, _ in chart_stretch), 4),
            "bad2_area_share": round(bad2_area / a3, 4),
            "conformal_mean": round(sum(w * v for v, w in chart_conf) / a3, 4),
            "conformal_p95": round(_weighted_percentile(chart_conf, 0.95), 4),
            "conformal_max": round(max(v for v, _ in chart_conf), 4),
            "signed_pos_tris": pos_tris,
            "signed_neg_tris": neg_tris,
            "foldover_tris": foldover,
            "is_mirrored_chart": bool(neg_tris > pos_tris),
            "texel_density_1k": round(math.sqrt(au / a3) * 1024.0, 2),
        })
        chart_metrics.append(row)

    overlap = _compute_uv_overlap(bm_eval, eval_uv, face_to_chart, max_pair_checks)

    out_of_bounds_loops = 0
    loop_uvs = []
    uv_data = me.uv_layers[UV_LAYER_NAME].data
    for lp in me.loops:
        uv = uv_data[lp.index].uv
        u, v = float(uv.x), float(uv.y)
        if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
            out_of_bounds_loops += 1
        loop_uvs.append([round(u, 6), round(v, 6)])

    bm_eval.free()

    tiny_islands = sum(
        1 for c in chart_metrics
        if not c["zero_uv"] and total_uv_area > 0.0 and c["uv_area"] < 0.005 * total_uv_area
    )

    summary = {
        "chart_count": len(chart_metrics),
        "failed_charts": len(failed_charts),
        "failed_chart_ids": failed_charts,
        "zero_uv_charts": zero_uv_charts,
        "tiny_island_count": tiny_islands,
        "total_world_area": round(total_world_area, 6),
        "total_uv_area": round(total_uv_area, 6),
        "uv_occupancy": round(max(0.0, total_uv_area - overlap["overlap_area"]), 6),
        "out_of_bounds_loops": out_of_bounds_loops,
        "texel_density_1k": round(math.sqrt(total_uv_area / total_world_area) * 1024.0, 2) if total_world_area > 0.0 else 0.0,
        "area_stretch_mean": round(sum(w * v for v, w in all_stretch_pairs) / total_world_area, 4) if all_stretch_pairs and total_world_area > 0.0 else 0.0,
        "area_stretch_p95": round(_weighted_percentile(all_stretch_pairs, 0.95), 4) if all_stretch_pairs else 0.0,
        "area_stretch_max": round(max(v for v, _ in all_stretch_pairs), 4) if all_stretch_pairs else 0.0,
        "bad2_area_share": round(bad2_world_area / total_world_area, 4) if total_world_area > 0.0 else 1.0,
        "conformal_mean": round(sum(w * v for v, w in all_conf_pairs) / total_world_area, 4) if all_conf_pairs and total_world_area > 0.0 else 0.0,
        "conformal_p95": round(_weighted_percentile(all_conf_pairs, 0.95), 4) if all_conf_pairs else 0.0,
        "conformal_max": round(max(v for v, _ in all_conf_pairs), 4) if all_conf_pairs else 0.0,
        "foldover_tris": total_foldover,
        "mirrored_chart_count": sum(1 for c in chart_metrics if c.get("is_mirrored_chart")),
        **overlap,
        "overlap_ratio": round(overlap["overlap_area"] / max(total_uv_area, 1e-12), 6),
    }

    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "summary": summary,
                "charts": chart_metrics,
                "loop_uvs": loop_uvs,
            },
            handle,
        )


if __name__ == "__main__":
    main()

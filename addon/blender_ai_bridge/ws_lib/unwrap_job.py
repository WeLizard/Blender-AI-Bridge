# SPDX-License-Identifier: GPL-3.0-or-later
"""Background trial unwrap started by ``seams.trial`` — do not load into the live Blender.

    blender -b --disable-autoexec --python unwrap_job.py -- JOBDIR

in.json: verts [[x,y,z]], polys [[i,..]], cuts [[a,b]]  →  out.json: islands (faces, centre,
area stretch, conformal, bad2, flipped, worst face) and per-face area ratio / conformal factor.
Each island is unwrapped separately (ANGLE_BASED, then CONFORMAL, then MINIMUM_STRETCH when the
previous method collapses it); area ratios are normalized by the island's own UV scale.
"""
import json
import math
import os
import sys

import bmesh
import bpy
from mathutils import Vector

job = sys.argv[sys.argv.index("--") + 1]
with open(os.path.join(job, "in.json"), encoding="utf-8") as handle:
    data = json.load(handle)
me = bpy.data.meshes.new("trial")
me.from_pydata([tuple(v) for v in data["verts"]], [], [tuple(p) for p in data["polys"]])
me.update()
cuts = {tuple(sorted(c)) for c in data["cuts"]}
for e in me.edges:
    e.use_seam = tuple(sorted(e.vertices)) in cuts
obj = bpy.data.objects.new("trial", me)
scene = bpy.context.scene
for other in list(scene.collection.objects):
    scene.collection.objects.unlink(other)
scene.collection.objects.link(obj)
bpy.context.view_layer.objects.active = obj
obj.select_set(True)
UVN = "UV_TRIAL"
me.uv_layers.new(name=UVN)
me.uv_layers.active = me.uv_layers[UVN]


def flood(bm):
    seen, groups = set(), []
    for f0 in bm.faces:
        if f0 in seen:
            continue
        stack, cur = [f0], []
        seen.add(f0)
        while stack:
            f = stack.pop()
            cur.append(f)
            for e in f.edges:
                if e.seam:
                    continue
                for g in e.link_faces:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
        groups.append(cur)
    return groups


bm0 = bmesh.new()
bm0.from_mesh(me)
groups = [[f.index for f in g] for g in flood(bm0)]
bm0.free()
failed = []
for g in groups:
    ok = False
    for method in ("ANGLE_BASED", "CONFORMAL", "MINIMUM_STRETCH"):
        me.polygons.foreach_set("select", [False] * len(me.polygons))
        for i in g:
            me.polygons[i].select = True
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.uv.unwrap(method=method, margin=0.0)
        bpy.ops.object.mode_set(mode="OBJECT")
        uv = me.uv_layers[UVN].data
        vals = [c for i in g for li in me.polygons[i].loop_indices for c in uv[li].uv]
        if vals and all(math.isfinite(c) for c in vals) and max(vals) - min(vals) > 1e-6:
            ok = True
            break
    if not ok:
        failed.append(len(g))

bm = bmesh.new()
bm.from_mesh(me)
bm.faces.ensure_lookup_table()
ul = bm.loops.layers.uv[UVN]


def tri_metrics(f):
    """(3D area, signed UV area, conformal factor s1/s2) per fan triangle."""
    out = []
    loops = f.loops
    for i in range(1, len(loops) - 1):
        P = [loops[0].vert.co, loops[i].vert.co, loops[i + 1].vert.co]
        U = [loops[0][ul].uv, loops[i][ul].uv, loops[i + 1][ul].uv]
        e1, e2 = P[1] - P[0], P[2] - P[0]
        a3 = e1.cross(e2).length / 2
        if a3 < 1e-12:
            continue
        x = e1.normalized()
        n = e1.cross(e2).normalized()
        y = n.cross(x)
        p1 = (e1.dot(x), 0.0)
        p2 = (e2.dot(x), e2.dot(y))
        u1, u2 = U[1] - U[0], U[2] - U[0]
        au = (u1.x * u2.y - u1.y * u2.x) / 2
        det = p1[0] * p2[1] - p2[0] * p1[1]
        if abs(det) < 1e-14:
            continue
        a = (u1.x * p2[1] - u2.x * p1[1]) / det
        b = (u2.x * p1[0] - u1.x * p2[0]) / det
        c = (u1.y * p2[1] - u2.y * p1[1]) / det
        d = (u2.y * p1[0] - u1.y * p2[0]) / det
        t1 = a * a + b * b + c * c + d * d
        dt = abs(a * d - b * c)
        r = math.sqrt(max(0, t1 * t1 - 4 * dt * dt))
        s1 = math.sqrt((t1 + r) / 2)
        s2 = math.sqrt(max(1e-18, (t1 - r) / 2))
        out.append((a3, au, s1 / s2))
    return out


islands, face_ratio, face_conf = [], {}, {}
for fs in flood(bm):
    tm = {f.index: tri_metrics(f) for f in fs}
    allm = [m for v in tm.values() for m in v]
    A3 = sum(m[0] for m in allm)
    AU = sum(abs(m[1]) for m in allm)
    centre = sum((f.calc_center_median() for f in fs), Vector()) / len(fs)
    row = {"faces": len(fs), "at": [round(x, 4) for x in centre], "face_ids": [f.index for f in fs]}
    if A3 <= 0 or AU <= 1e-12:
        row["zero_uv"] = True
        islands.append(row)
        continue
    scale = AU / A3

    def factor(m):
        r = abs(m[1]) / m[0] / scale
        return max(r, 1 / max(r, 1e-18))
    row["area"] = round(sum(m[0] * factor(m) for m in allm) / A3, 3)
    row["conf"] = round(sum(m[0] * m[2] for m in allm) / A3, 3)
    row["bad2"] = round(sum(m[0] for m in allm if factor(m) > 2) / A3, 3)
    flips = sum(1 for m in allm if m[1] < 0)
    row["flipped"] = min(flips, len(allm) - flips)
    worst = None
    for fi, ms in tm.items():
        if not ms:
            continue
        r = sum(abs(m[1]) for m in ms) / sum(m[0] for m in ms) / scale
        face_ratio[fi] = round(r, 4)
        face_conf[fi] = round(sum(m[0] * m[2] for m in ms) / sum(m[0] for m in ms), 3)
        k = max(r, 1 / max(r, 1e-18))
        if worst is None or k > worst[0]:
            worst = (k, [round(x, 4) for x in bm.faces[fi].calc_center_median()])
    if worst:
        row["worst"] = {"factor": round(worst[0], 2), "at": worst[1]}
    islands.append(row)
islands.sort(key=lambda r: -r["faces"])
with open(os.path.join(job, "out.json"), "w", encoding="utf-8") as handle:
    json.dump({"islands": islands, "failed": failed, "face_ratio": face_ratio, "face_conf": face_conf}, handle)
print("TRIAL_DONE", len(islands))

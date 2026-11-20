# SPDX-License-Identifier: GPL-3.0-or-later
"""Seam and UV helpers for agents working in the owner's live Blender (``ws.load("seams")``).

Reads live data (Edit Mode bmesh included), never changes the scene except in the explicitly
named ``mark_*`` functions. Every function takes ``obj`` (name or object; default: active).

    s = ws.load("seams")
    s.islands("Suit")                  # islands by current seams; disk=False means "cut more"
    s.asymmetric("Suit")               # seams present on one side of the mirror plane only
    s.show(s.edges("Suit", "seam"))    # draw edges over the viewport (overlay, UI only)
    job = s.trial("Suit")["job"]       # unwrap a copy in a background Blender, non-blocking
    s.trial_result(job)                # {"running": True} until done; then per-island metrics
    s.heatmap(job, "Suit")             # per-face UV area stretch: red stretched, blue squashed
    s.mark_mirror("Suit")              # writes: copy one-sided seams to the other side
"""
import math
import os
import subprocess
import time

import bmesh
import bpy
from mathutils import Vector
from mathutils.kdtree import KDTree

JOBS = "jobs"
MIRROR_EPS = 1e-4


def _obj(obj=None):
    if obj is None:
        obj = bpy.context.view_layer.objects.active
    elif isinstance(obj, str):
        obj = bpy.data.objects[obj]
    if obj is None or obj.type != "MESH":
        raise ValueError("seams: need a mesh object (name or active)")
    return obj


def _bm(obj):
    """Live bmesh: the edit-bmesh in Edit Mode (do not free), otherwise a copy."""
    if obj.mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
    else:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def edges(obj=None, kind="seam"):
    """Edge indices: kind = "seam" (marked seams) or "sel" (selected edges)."""
    bm = _bm(_obj(obj))
    return {e.index for e in bm.edges if (e.select if kind == "sel" else e.seam)}


def islands(obj=None, cut=None):
    """Islands when cutting along ``cut`` (default: current seams). Each row: faces, borders
    (number of boundary loops: 1 = disk, unwraps cleanly; 0 = closed; >1 = tube/ring, needs a
    further cut), disk flag and world-space centre. Sorted by size."""
    o = _obj(obj)
    bm = _bm(o)
    cut = set(cut) if cut is not None else {e.index for e in bm.edges if e.seam}
    seen, out = set(), []
    for f0 in bm.faces:
        if f0.index in seen:
            continue
        stack, fs = [f0], []
        seen.add(f0.index)
        while stack:
            f = stack.pop()
            fs.append(f)
            for e in f.edges:
                if e.index in cut:
                    continue
                for g in e.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        stack.append(g)
        fset = {f.index for f in fs}
        border = set()
        for f in fs:
            for e in f.edges:
                inside = [g for g in e.link_faces if g.index in fset]
                if e.index in cut or len(inside) < 2 or len(e.link_faces) != len(inside):
                    border.add(e)
        loops, left = 0, set(border)
        while left:
            loops += 1
            stack = [left.pop()]
            while stack:
                e = stack.pop()
                for v in e.verts:
                    for e2 in v.link_edges:
                        if e2 in left:
                            left.discard(e2)
                            stack.append(e2)
        c = sum((f.calc_center_median() for f in fs), Vector()) / len(fs)
        out.append({"faces": len(fs), "borders": loops, "disk": loops == 1,
                    "at": [round(x, 4) for x in (o.matrix_world @ c)]})
    out.sort(key=lambda r: -r["faces"])
    return out


def _mirror_map(bm, axis):
    kd = KDTree(len(bm.verts))
    for v in bm.verts:
        kd.insert(v.co, v.index)
    kd.balance()

    def partner(e):
        vs = []
        for v in e.verts:
            p = v.co.copy()
            p[axis] = -p[axis]
            _, j, d = kd.find(p)
            vs.append(bm.verts[j] if d < MIRROR_EPS else None)
        return bm.edges.get(vs) if all(vs) else None
    return partner


def asymmetric(obj=None, axis=1):
    """Seams whose mirror edge (local coords, ``axis`` 0/1/2 = X/Y/Z) is not a seam.
    Returns {"minus": [...], "plus": [...], "no_partner": n, "where": {...}} — ``no_partner``
    counts seams whose mirror edge does not exist (asymmetric topology)."""
    o = _obj(obj)
    bm = _bm(o)
    partner = _mirror_map(bm, axis)
    out = {"minus": [], "plus": [], "no_partner": 0}
    for e in bm.edges:
        if not e.seam:
            continue
        mid = (e.verts[0].co + e.verts[1].co) / 2
        if abs(mid[axis]) < MIRROR_EPS:
            continue
        m = partner(e)
        if m is None:
            out["no_partner"] += 1
        elif not m.seam:
            out["minus" if mid[axis] < 0 else "plus"].append(e.index)
    mw = o.matrix_world
    where = {}
    for side in ("minus", "plus"):
        if out[side]:
            ps = [mw @ ((bm.edges[i].verts[0].co + bm.edges[i].verts[1].co) / 2) for i in out[side]]
            where[side] = {"n": len(ps), "min": [round(min(p[k] for p in ps), 3) for k in range(3)],
                           "max": [round(max(p[k] for p in ps), 3) for k in range(3)]}
    out["where"] = where
    return out


def mark_mirror(obj=None, axis=1, src=None):
    """WRITES: marks as seams the mirror partners of one-sided seams (``src`` "minus"/"plus",
    default both). Pushes an undo step in Edit Mode. Only on the owner's word."""
    o = _obj(obj)
    found = asymmetric(o, axis)
    bm = _bm(o)
    partner = _mirror_map(bm, axis)
    done = []
    for side in ([src] if src else ["minus", "plus"]):
        for i in found[side]:
            m = partner(bm.edges[i])
            if m is not None and not m.seam:
                m.seam = True
                done.append(m.index)
    if o.mode == "EDIT":
        bmesh.update_edit_mesh(o.data, loop_triangles=False, destructive=False)
        bpy.ops.ed.undo_push(message="Agent: mirrored seams")
    else:
        bm.to_mesh(o.data)
        bm.free()
        o.data.update()
    return {"marked": done, "count": len(done)}


def show(ids, obj=None, layer="seams", color=(1, 0.45, 0.1, 1), width=3.0, xray=False):
    """Draw edges by index over the viewport (UI only)."""
    return ws.overlay(layer, object=_obj(obj).name, edges=sorted(ids), color=color, width=width, xray=xray)


def show_islands(rows, layer="islands", only_bad=True):
    """Label islands: not a disk, area stretch > 1.25, flips or zero UV."""
    pts, labels = [], []
    for k, r in enumerate(rows):
        bad = (not r.get("disk", True) or r.get("area", 1) > 1.25 or r.get("flipped") or r.get("zero_uv"))
        if only_bad and not bad:
            continue
        text = f"#{k} {r['faces']}f"
        if not r.get("disk", True):
            text += f" loops {r.get('borders')}"
        if r.get("area"):
            text += f" stretch {r['area']}"
        if r.get("flipped"):
            text += f" flipped {r['flipped']}"
        at = r.get("worst", {}).get("at", r["at"])
        pts.append(at)
        labels.append({"at": at, "text": text})
    return ws.overlay(layer, points=pts, labels=labels, point_size=9, xray=True,
                      color=(1, 1, 0.2, 1), point_color=(1, 1, 0.2, 1))


# ---------------------------------------------------------------- trial unwrap

def trial(obj=None, cut=None):
    """Export the live mesh (world coords) and cut edges (default: seams) to
    ws jobs/<time>/in.json and start a background Blender running ``unwrap_job``.
    Returns at once; the owner's Blender is not blocked and the scene is not touched."""
    o = _obj(obj)
    bm = _bm(o)
    cut = set(cut) if cut is not None else {e.index for e in bm.edges if e.seam}
    mw = o.matrix_world
    data = {"object": o.name,
            "verts": [list(mw @ v.co) for v in bm.verts],
            "polys": [[v.index for v in f.verts] for f in bm.faces],
            "cuts": [[bm.edges[i].verts[0].index, bm.edges[i].verts[1].index] for i in cut]}
    job = time.strftime("%Y%m%d_%H%M%S")
    path = ws.path(f"{JOBS}/{job}")
    os.makedirs(path, exist_ok=True)
    ws.write_json(f"{JOBS}/{job}/in.json", data)
    log = open(os.path.join(path, "log.txt"), "w", encoding="utf-8")
    proc = subprocess.Popen([bpy.app.binary_path, "-b", "--disable-autoexec", "--python",
                             ws.module_file("unwrap_job"), "--", path],
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    ws.state.setdefault("seams_jobs", {})[job] = proc
    return {"job": job, "faces": len(data["polys"]), "cuts": len(cut), "dir": path}


def trial_result(job=None):
    """{"running": True} while the background Blender works; then island rows (faces, area
    stretch, conformal, bad2 share >2x, flipped, worst face) without per-face lists."""
    jobs = ws.state.get("seams_jobs", {})
    job = job or (sorted(jobs)[-1] if jobs else None)
    if job is None:
        return {"error": "no trial jobs in this session"}
    proc = jobs.get(job)
    if proc is not None and proc.poll() is None:
        return {"job": job, "running": True}
    try:
        out = ws.read_json(f"{JOBS}/{job}/out.json")
    except FileNotFoundError:
        return {"job": job, "error": "no out.json", "log": ws.read_text(f"{JOBS}/{job}/log.txt")[-1500:]}
    ws.state["seams_last"] = (job, out)
    rows = [{k: v for k, v in r.items() if k != "face_ids"} for r in out["islands"]]
    return {"job": job, "islands": len(rows), "failed": out["failed"], "rows": rows}


def heatmap(job=None, obj=None, layer="stretch", alpha=0.55):
    """Per-face UV area ratio over the viewport: white = island average, red = up to 2x
    stretched, blue = up to 2x squashed (log2 scale). Face indices must still match the mesh."""
    last = ws.state.get("seams_last")
    out = last[1] if job is None and last else ws.read_json(f"{JOBS}/{job}/out.json")
    faces, colors = [], []
    for fi, r in out["face_ratio"].items():
        t = max(-1.0, min(1.0, math.log2(max(r, 1e-6))))
        col = (1, 1 - t, 1 - t, alpha) if t > 0 else (1 + t, 1 + t, 1, alpha)
        faces.append(int(fi))
        colors.append(col)
    return ws.overlay(layer, object=_obj(obj).name, faces=faces, face_colors=colors)

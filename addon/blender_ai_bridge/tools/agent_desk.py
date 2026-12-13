# SPDX-License-Identifier: GPL-3.0-or-later
"""Agent desk: owner-trusted workspace modules, viewport overlay, edit-mode journal.

Workspace — the owner points the add-on at one folder (preference
``agent_workspace_dir``). ``execute_bpy_script`` then receives ``ws``:
``ws.load(name)`` imports ``<dir>/<name>.py`` with full Python (cached until the
file changes), ``ws.read_json/write_json/read_text/write_text`` stay inside the
folder, and ``ws.state`` persists between calls until the add-on reloads. Workspace
modules are NOT sandboxed: enabling the folder is the owner's trust decision.
Modules shipped in the add-on's ``ws_lib`` folder (``seams``: islands, symmetry, trial
unwrap, stretch heatmap) load the same way when the workspace has no file of that name.

Overlay — agent proposals drawn over the 3D viewport (lines, points, labels).
Drawing does not touch scene data, selection, undo or the saved file.

Journal — while a mesh is in Edit Mode, a 1 s timer diffs edge selection and
seams and keeps a bounded ring of changes, so an agent can read what the owner
did instead of dumping and comparing the whole selection.
"""

from __future__ import annotations

import importlib.util
import json
import os
import time

import bpy

from .errors import ToolError
from .. import prefs

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
UI_ONLY = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
MAX_SEGMENTS = 60000
MAX_POINTS = 20000
MAX_LABELS = 400
MAX_FACES = 200000
MAX_TEXT_BYTES = 8 * 1024 * 1024
JOURNAL_SIZE = 400
JOURNAL_IDS = 4000
JOURNAL_MAX_EDGES = 300000
LIB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ws_lib")


# ---------------------------------------------------------------- workspace

def workspace_dir():
    raw = str(prefs.get("agent_workspace_dir", "") or "").strip()
    if not raw:
        return None
    path = os.path.realpath(bpy.path.abspath(raw))
    return path if os.path.isdir(path) else None


class Workspace:
    """Exposed to agent scripts as ``ws``. Plain attributes only (the sandbox blocks dunders)."""

    def __init__(self):
        self.state = {}
        self._modules = {}

    def root(self):
        root = workspace_dir()
        if root is None:
            raise RuntimeError("AGENT_WORKSPACE_DISABLED: set Preferences > Add-ons > Blender AI Bridge > Agent workspace folder")
        return root

    def path(self, rel):
        root = self.root()
        rel = str(rel)
        if os.path.isabs(rel) or rel.startswith(("\\\\", "//")):
            raise ValueError("AGENT_WORKSPACE_PATH: relative paths only")
        full = os.path.realpath(os.path.join(root, rel))
        if os.path.commonpath([full, root]) != root:
            raise ValueError("AGENT_WORKSPACE_PATH: path escapes the workspace")
        return full

    def module_file(self, name):
        """<workspace>/<name>.py, else the add-on's built-in ws_lib/<name>.py."""
        name = str(name)
        if not name.replace("_", "").isalnum():
            raise ValueError("AGENT_WORKSPACE_MODULE: module name must be [A-Za-z0-9_]")
        file = self.path(name + ".py")
        if os.path.isfile(file):
            return file
        builtin = os.path.join(LIB_DIR, name + ".py")
        if os.path.isfile(builtin):
            return builtin
        raise FileNotFoundError("AGENT_WORKSPACE_MODULE: no " + name + ".py in the workspace or ws_lib")

    def modules(self):
        """Loadable module names: workspace files first, then built-in ws_lib."""
        own = sorted(f[:-3] for f in os.listdir(self.root()) if f.endswith(".py"))
        lib = sorted(f[:-3] for f in os.listdir(LIB_DIR) if f.endswith(".py")) if os.path.isdir(LIB_DIR) else []
        return {"workspace": own, "builtin": [n for n in lib if n not in own]}

    def load(self, name):
        name = str(name)
        file = self.module_file(name)
        mtime = os.path.getmtime(file)
        cached = self._modules.get(name)
        if cached and cached[0] == (file, mtime):
            return cached[1]
        spec = importlib.util.spec_from_file_location("bab_ws_" + name, file)
        module = importlib.util.module_from_spec(spec)
        module.ws = self
        spec.loader.exec_module(module)
        self._modules[name] = ((file, mtime), module)
        return module

    def read_text(self, rel):
        file = self.path(rel)
        if os.path.getsize(file) > MAX_TEXT_BYTES:
            raise ValueError("AGENT_WORKSPACE_SIZE: file is larger than 8 MB")
        with open(file, encoding="utf-8") as handle:
            return handle.read()

    def write_text(self, rel, text):
        text = str(text)
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ValueError("AGENT_WORKSPACE_SIZE: text is larger than 8 MB")
        file = self.path(rel)
        os.makedirs(os.path.dirname(file), exist_ok=True)
        tmp = file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, file)
        return file

    def read_json(self, rel):
        return json.loads(self.read_text(rel))

    def write_json(self, rel, data):
        return self.write_text(rel, json.dumps(data, ensure_ascii=False))

    def overlay(self, layer, **kwargs):
        return overlay_draw(layer=layer, **kwargs)

    def overlay_clear(self, layer=""):
        return overlay_clear(layer=layer)

    def journal(self, since=0, max_ids=JOURNAL_IDS):
        return edit_journal(since=since, max_ids=max_ids)


WORKSPACE = Workspace()


def script_globals():
    """Extra names for execute_bpy_script; empty when the owner has not enabled a folder."""
    return {"ws": WORKSPACE} if workspace_dir() else {}


# ---------------------------------------------------------------- overlay

_LAYERS = {}
_HANDLES = []


def _mesh_geometry(obj):
    """(world coords, vertex normals, edge vertex pairs, face vertex lists) — live Edit Mode data when editing."""
    mw = obj.matrix_world
    nm = mw.to_3x3().inverted_safe().transposed()
    if obj.mode == "EDIT":
        import bmesh
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        co = [mw @ v.co for v in bm.verts]
        no = [(nm @ v.normal).normalized() for v in bm.verts]
        ev = [(e.verts[0].index, e.verts[1].index) for e in bm.edges]
        fv = [[v.index for v in f.verts] for f in bm.faces]
    else:
        me = obj.data
        co = [mw @ v.co for v in me.vertices]
        no = [(nm @ v.normal).normalized() for v in me.vertices]
        ev = [tuple(e.vertices) for e in me.edges]
        fv = [list(p.vertices) for p in me.polygons]
    return co, no, ev, fv


def _color(value, default):
    value = list(value) if value is not None else list(default)
    if len(value) == 3:
        value.append(1.0)
    if len(value) != 4:
        raise ToolError("color must have 3 or 4 components")
    return tuple(float(c) for c in value)


def _tag_redraw():
    wm = getattr(bpy.context, "window_manager", None)
    for window in getattr(wm, "windows", []) or []:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def overlay_draw(layer="agent", object="", edges=None, segments=None, points=None, labels=None,
                 color=None, point_color=None, width=3.0, point_size=8.0, lift=0.0004, xray=False, replace=True,
                 faces=None, face_colors=None, face_color=None):
    layer = str(layer or "agent")
    seg, pts, lab, tri, tcol = [], [], [], [], []
    if face_colors is not None and len(face_colors) != len(faces or []):
        raise ToolError("face_colors must have one color per face")
    if edges or faces:
        obj = bpy.data.objects.get(object)
        if obj is None or obj.type != "MESH":
            raise ToolError("edges and faces need an existing mesh object")
        co, no, ev, fv = _mesh_geometry(obj)
        if len(faces or []) > MAX_FACES:
            raise ToolError(f"overlay limit: {MAX_FACES} faces")
        base = _color(face_color, (1.0, 0.2, 0.2, 0.45))
        for k, i in enumerate(faces or []):
            i = int(i)
            if not 0 <= i < len(fv):
                raise ToolError(f"face index {i} out of range 0..{len(fv) - 1}")
            c = _color(face_colors[k], base) if face_colors is not None else base
            vs = [tuple(co[j] + no[j] * lift) for j in fv[i]]
            for t in range(1, len(vs) - 1):
                tri.extend((vs[0], vs[t], vs[t + 1]))
                tcol.extend((c, c, c))
        for i in edges or []:
            i = int(i)
            if not 0 <= i < len(ev):
                raise ToolError(f"edge index {i} out of range 0..{len(ev) - 1}")
            a, b = ev[i]
            seg.append(tuple(co[a] + no[a] * lift))
            seg.append(tuple(co[b] + no[b] * lift))
    for pair in segments or []:
        if len(pair) != 2:
            raise ToolError("segments are [[x,y,z],[x,y,z]] pairs")
        seg.extend((tuple(map(float, pair[0])), tuple(map(float, pair[1]))))
    for p in points or []:
        pts.append(tuple(map(float, p)))
    for item in labels or []:
        lab.append((tuple(map(float, item["at"])), str(item["text"])[:80]))
    if len(seg) // 2 > MAX_SEGMENTS or len(pts) > MAX_POINTS or len(lab) > MAX_LABELS:
        raise ToolError(f"overlay limits: {MAX_SEGMENTS} segments, {MAX_POINTS} points, {MAX_LABELS} labels")
    entry = _LAYERS.get(layer) if not replace else None
    if entry is None:
        entry = {"segments": [], "points": [], "labels": [], "tris": [], "tri_colors": [], "batch": None}
    entry["tris"] += tri
    entry["tri_colors"] += tcol
    entry["segments"] += seg
    entry["points"] += pts
    entry["labels"] += lab
    entry.update(color=_color(color, (1.0, 0.35, 0.1, 1.0)), point_color=_color(point_color, (1.0, 0.9, 0.1, 1.0)),
                 width=float(width), point_size=float(point_size), xray=bool(xray), batch=None)
    _LAYERS[layer] = entry
    _ensure_handlers()
    _tag_redraw()
    return {"layer": layer, "segments": len(entry["segments"]) // 2, "points": len(entry["points"]),
            "labels": len(entry["labels"]), "triangles": len(entry["tris"]) // 3, "layers": sorted(_LAYERS)}


def overlay_clear(layer=""):
    if layer:
        removed = [layer] if _LAYERS.pop(str(layer), None) is not None else []
    else:
        removed = sorted(_LAYERS)
        _LAYERS.clear()
    if not _LAYERS:
        _remove_handlers()
    _tag_redraw()
    return {"removed": removed, "layers": sorted(_LAYERS)}


def overlay_list():
    return {"layers": [{"layer": k, "segments": len(v["segments"]) // 2, "points": len(v["points"]),
                        "labels": len(v["labels"]), "triangles": len(v["tris"]) // 3, "xray": v["xray"]}
                       for k, v in sorted(_LAYERS.items())]}


def _draw_view():
    region = bpy.context.region
    _draw_layers((region.width, region.height))


def _draw_layers(viewport_size):
    """Draw every layer with the current GPU matrices: live viewport handler and snapshot offscreen."""
    import gpu
    from gpu_extras.batch import batch_for_shader
    line = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    dot = gpu.shader.from_builtin("POINT_UNIFORM_COLOR")
    fill = gpu.shader.from_builtin("SMOOTH_COLOR")
    gpu.state.blend_set("ALPHA")
    for entry in _LAYERS.values():
        gpu.state.depth_test_set("NONE" if entry["xray"] else "LESS_EQUAL")
        if entry["batch"] is None:
            entry["batch"] = (
                batch_for_shader(line, "LINES", {"pos": entry["segments"]}) if entry["segments"] else None,
                batch_for_shader(dot, "POINTS", {"pos": entry["points"]}) if entry["points"] else None,
                batch_for_shader(fill, "TRIS", {"pos": entry["tris"], "color": entry["tri_colors"]})
                if entry["tris"] else None,
            )
        lines, dots, tris = entry["batch"]
        if tris:
            gpu.state.depth_mask_set(False)
            tris.draw(fill)
            gpu.state.depth_mask_set(True)
        if lines:
            line.uniform_float("viewportSize", tuple(float(v) for v in viewport_size))
            line.uniform_float("lineWidth", entry["width"])
            line.uniform_float("color", entry["color"])
            lines.draw(line)
        if dots:
            gpu.state.point_size_set(entry["point_size"])
            dot.uniform_float("color", entry["point_color"])
            dots.draw(dot)
    gpu.state.depth_test_set("NONE")
    gpu.state.blend_set("NONE")


def _draw_pixel():
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    region, rv3d = bpy.context.region, bpy.context.region_data
    if rv3d is None:
        return
    _draw_labels(lambda at: location_3d_to_region_2d(region, rv3d, at))


def _draw_labels(project, scale=1.0):
    import blf
    blf.size(0, 14 * scale)
    for entry in _LAYERS.values():
        blf.color(0, *entry["color"])
        for at, text in entry["labels"]:
            p = project(at)
            if p is not None:
                blf.position(0, p[0] + 6 * scale, p[1] + 6 * scale, 0)
                blf.draw(0, text)


def snapshot_layers(view_matrix, projection_matrix, width, height, space=None, region=None):
    """Render all layers offscreen with a snapshot's matrices.

    Returns (rgba uint8 array, bottom-up, premultiplied alpha; info) or None without layers/GPU.
    Scene depth comes from ``draw_view3d`` with the same matrices (needs a VIEW_3D space and region),
    so faces and lines stay hidden behind geometry exactly as in the viewport; ``xray`` layers ignore it.
    """
    if not _LAYERS or bpy.app.background:
        return None
    import gpu
    import numpy as np
    from mathutils import Matrix, Vector
    width, height = int(width), int(height)
    info = {"layers": sorted(_LAYERS), "depth": False}
    offscreen = gpu.types.GPUOffScreen(width, height)
    try:
        if space is not None and region is not None:
            # Blender's own overlays (outline, edit-mode wire) write depth slightly in front of the surface
            # and would cut thin gaps along every edge; draw the depth pass with them off, restore at once.
            overlay = getattr(space, "overlay", None)
            shown = getattr(overlay, "show_overlays", None)
            try:
                if shown:
                    overlay.show_overlays = False
                ctx = bpy.context
                offscreen.draw_view3d(ctx.scene, ctx.view_layer, space, region, view_matrix, projection_matrix,
                                      do_color_management=False, draw_background=True)
                info["depth"] = True
            except Exception as exc:  # depth is a quality step, the layers still draw
                info["depth_error"] = f"{type(exc).__name__}: {exc}"[:200]
            finally:
                if shown:
                    overlay.show_overlays = True
        full = projection_matrix @ view_matrix
        scale = max(1.0, min(width, height) / 600.0)

        def project(at):
            p = full @ Vector((at[0], at[1], at[2], 1.0))
            if p.w <= 1e-9:
                return None
            return ((p.x / p.w + 1.0) * 0.5 * width, (p.y / p.w + 1.0) * 0.5 * height)

        with offscreen.bind():
            fb = gpu.state.active_framebuffer_get()
            if info["depth"]:
                fb.clear(color=(0.0, 0.0, 0.0, 0.0))  # keep the scene depth, drop its colour
            else:
                fb.clear(color=(0.0, 0.0, 0.0, 0.0), depth=1.0)
            gpu.state.viewport_set(0, 0, width, height)
            with gpu.matrix.push_pop(), gpu.matrix.push_pop_projection():
                gpu.matrix.load_matrix(view_matrix)
                gpu.matrix.load_projection_matrix(projection_matrix)
                _draw_layers((width, height))
                gpu.state.depth_test_set("NONE")
                gpu.matrix.load_matrix(Matrix.Identity(4))
                ortho = Matrix.Identity(4)
                ortho[0][0], ortho[1][1] = 2.0 / width, 2.0 / height
                ortho[0][3], ortho[1][3] = -1.0, -1.0
                gpu.matrix.load_projection_matrix(ortho)
                gpu.state.blend_set("ALPHA")
                _draw_labels(project, scale)
                gpu.state.blend_set("NONE")
            buffer = fb.read_color(0, 0, width, height, 4, 0, "UBYTE")
        buffer.dimensions = width * height * 4
        rgba = np.asarray(buffer, dtype=np.uint8).reshape(height, width, 4).copy()
    finally:
        offscreen.free()
    return rgba, info


def _ensure_handlers():
    if _HANDLES or bpy.app.background:
        return
    space = bpy.types.SpaceView3D
    _HANDLES.append(space.draw_handler_add(_draw_view, (), "WINDOW", "POST_VIEW"))
    _HANDLES.append(space.draw_handler_add(_draw_pixel, (), "WINDOW", "POST_PIXEL"))


def _remove_handlers():
    while _HANDLES:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_HANDLES.pop(), "WINDOW")
        except Exception:
            pass


# ---------------------------------------------------------------- journal

_JOURNAL = {"seq": 0, "entries": [], "base": None}


def _edit_snapshot():
    view_layer = getattr(bpy.context, "view_layer", None)
    obj = view_layer.objects.active if view_layer else None
    if obj is None or obj.type != "MESH" or obj.mode != "EDIT":
        return None
    import bmesh
    bm = bmesh.from_edit_mesh(obj.data)
    if len(bm.edges) > JOURNAL_MAX_EDGES:  # keep the 1 s poll cheap on dense sculpts
        return None
    return {
        "object": obj.name,
        "topology": (len(bm.verts), len(bm.edges), len(bm.faces)),
        "sel": frozenset(e.index for e in bm.edges if e.select),
        "seam": frozenset(e.index for e in bm.edges if e.seam),
        "matrix": obj.matrix_world.copy(),
        "bm": bm,
    }


def _bbox(bm, ids, matrix):
    if not ids:
        return None
    bm.edges.ensure_lookup_table()
    pts = [matrix @ ((bm.edges[i].verts[0].co + bm.edges[i].verts[1].co) / 2) for i in ids]
    lo = [round(min(p[k] for p in pts), 4) for k in range(3)]
    hi = [round(max(p[k] for p in pts), 4) for k in range(3)]
    return {"min": lo, "max": hi}


def journal_tick():
    try:
        snap = _edit_snapshot()
        base = _JOURNAL["base"]
        if snap is None:
            _JOURNAL["base"] = None
            return 1.0
        key = (snap["object"], snap["topology"])
        if base is None or base["key"] != key:
            if base is not None:
                _append({"kind": "baseline", "object": snap["object"], "topology": list(snap["topology"]),
                         "reason": "object or topology changed"})
            _JOURNAL["base"] = {"key": key, "sel": snap["sel"], "seam": snap["seam"]}
            return 1.0
        changes = {}
        for name in ("sel", "seam"):
            added, removed = snap[name] - base[name], base[name] - snap[name]
            if added or removed:
                changes[name] = (added, removed)
        if changes:
            entry = {"kind": "edit", "object": snap["object"]}
            for name, (added, removed) in changes.items():
                entry[name] = {"added": sorted(added), "removed": sorted(removed),
                               "added_bbox": _bbox(snap["bm"], added, snap["matrix"]),
                               "removed_bbox": _bbox(snap["bm"], removed, snap["matrix"]),
                               "total": len(snap[name])}
            _append(entry)
            base["sel"], base["seam"] = snap["sel"], snap["seam"]
    except Exception as exc:  # a timer must never die silently mid-session
        _append({"kind": "error", "error": f"{type(exc).__name__}: {exc}"})
    return 1.0


def _append(entry):
    _JOURNAL["seq"] += 1
    entry["seq"] = _JOURNAL["seq"]
    entry["time"] = round(time.time(), 2)
    _JOURNAL["entries"].append(entry)
    del _JOURNAL["entries"][:-JOURNAL_SIZE]


def edit_journal(since=0, max_ids=JOURNAL_IDS, live_faces=False):
    if live_faces:
        # Do not serialize up to 400 historical edge sets for a point-in-time handoff.
        from .edit_material import inspect_selection
        return {"last_seq": _JOURNAL["seq"], "live_faces": inspect_selection(int(max_ids))}
    since, max_ids = int(since), int(max_ids)
    out = []
    for entry in _JOURNAL["entries"]:
        if entry["seq"] <= since:
            continue
        item = dict(entry)
        for name in ("sel", "seam"):
            if name in item:
                part = dict(item[name])
                for side in ("added", "removed"):
                    ids = part[side]
                    part[side + "_count"] = len(ids)
                    part[side] = ids[:max_ids]
                    part[side + "_truncated"] = len(ids) > max_ids
                item[name] = part
        out.append(item)
    base = _JOURNAL["base"]
    return {"last_seq": _JOURNAL["seq"], "entries": out,
            "watching": None if base is None else {"object": base["key"][0], "topology": list(base["key"][1]),
                                                   "selected_edges": len(base["sel"]), "seam_edges": len(base["seam"])},
            "note": "Polled once per second in Edit Mode; changes inside one second merge into one entry."}


def register():
    if not bpy.app.timers.is_registered(journal_tick):
        bpy.app.timers.register(journal_tick, persistent=True, first_interval=1.0)


def unregister():
    if bpy.app.timers.is_registered(journal_tick):
        bpy.app.timers.unregister(journal_tick)
    _remove_handlers()
    _LAYERS.clear()


_VEC = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_RGBA = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4}

TOOLS = {
    "overlay_draw": {
        "fn": overlay_draw,
        "description": (
            "Draw an agent proposal over the 3D viewport: mesh edges by index (live Edit Mode data, lifted along "
            "normals), mesh faces filled with per-face RGBA colors (heatmaps such as UV stretch), world-space "
            "segments, points and text labels, grouped in named layers. UI only: scene data, "
            "selection, undo and the file are untouched; layers vanish when the add-on reloads. Use it to show "
            "suggested seams or problem spots next to the owner's own selection instead of overwriting it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "layer": {"type": "string"},
                "object": {"type": "string"},
                "edges": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": MAX_SEGMENTS},
                "faces": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": MAX_FACES},
                "face_colors": {"type": "array", "items": _RGBA, "maxItems": MAX_FACES},
                "face_color": _RGBA,
                "segments": {"type": "array", "items": {"type": "array", "items": _VEC, "minItems": 2, "maxItems": 2},
                             "maxItems": MAX_SEGMENTS},
                "points": {"type": "array", "items": _VEC, "maxItems": MAX_POINTS},
                "labels": {"type": "array", "maxItems": MAX_LABELS, "items": {
                    "type": "object", "properties": {"at": _VEC, "text": {"type": "string"}},
                    "required": ["at", "text"], "additionalProperties": False}},
                "color": _RGBA,
                "point_color": _RGBA,
                "width": {"type": "number", "minimum": 0.5, "maximum": 20},
                "point_size": {"type": "number", "minimum": 1, "maximum": 40},
                "lift": {"type": "number", "minimum": 0, "maximum": 0.1},
                "xray": {"type": "boolean"},
                "replace": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "annotations": UI_ONLY,
    },
    "overlay_clear": {
        "fn": overlay_clear,
        "description": "Remove one overlay layer, or all layers when layer is empty. UI only.",
        "inputSchema": {"type": "object", "properties": {"layer": {"type": "string"}}, "additionalProperties": False},
        "annotations": UI_ONLY,
    },
    "overlay_list": {
        "fn": overlay_list,
        "description": "List overlay layers with segment, point and label counts. Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": READ_ONLY,
    },
    "edit_journal": {
        "fn": edit_journal,
        "description": (
            "What the owner changed in Edit Mode: entries after `since` with edge-selection and seam "
            "added/removed indices, their world bounding boxes and totals. Polled once per second; a new "
            "baseline entry is written when the edited object or its topology changes. "
            "With live_faces=true, return only last_seq and the current face IDs, slot counts, bounds "
            "and a token for assign_edit_material. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"live_faces": {"type": "boolean", "default": False}, "since": {"type": "integer", "minimum": 0},
                           "max_ids": {"type": "integer", "minimum": 0, "maximum": 20000}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

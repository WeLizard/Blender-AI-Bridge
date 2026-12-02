# SPDX-License-Identifier: GPL-3.0-or-later
"""Native diagnostic vision passes: clay, matcap, wireframe, uv_checker, material_id,
normal, ao, depth, and the skinning heatmaps weight, stretch and shape_key.

Extension tool (outside the frozen Agent Eyes contract). Renders bounded PNGs through
Workbench/EEVEE/Cycles with exact scene-state restore; no permanent mutation.

The depth pass is the native Cycles Z pass remapped to [0, 1] over the framed objects'
view-axis bounds; the metric bounds in metres are returned in the pass detail, so the
image is a visualization and the numbers stay metric. BAB-30's earlier "compositor
bypass under admission" was a misdiagnosis: a marker-group bisect showed plain and
admitted renders identical; the flat outputs came from pass-flag/socket ordering and
an unnormalized Z pass.

Heatmaps (BAB-35/36) colour the framed meshes through a temporary point colour attribute that is
removed afterwards: ``weight`` is one vertex group on the weight-paint ramp, ``stretch`` is the
signed edge-length change between the armature's rest position and the current pose (blue
compressed, white unchanged, red stretched), ``shape_key`` pins one key alone (Blender's shape-key
lock, its vertex-group mask respected) in the current pose and colours its delta. Heatmaps render
only the framed objects so clothing does not hide a body.
"""

from __future__ import annotations

import base64
import colorsys
import json
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

from .errors import ToolError
from . import render as R

HEAT_KINDS = ("weight", "stretch", "shape_key")
PASS_KINDS = ("clay", "matcap", "wireframe", "uv_checker", "material_id", "normal", "ao", "depth", *HEAT_KINDS)
HEAT_ATTRIBUTE = "__BridgeDiagHeat"
# Blender's weight-paint ramp: 0 blue, 0.25 cyan, 0.5 green, 0.75 yellow, 1 red (sRGB).
RAMP = np.array([[0, 0, 1], [0, 1, 1], [0, 1, 0], [1, 1, 0], [1, 0, 0]], dtype=np.float64)
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
MAX_WIRE_EDGES = 20000
MAX_MATERIALS = 64


class _StateGuard:
    """Snapshot every property the passes touch; restore exactly on exit."""

    def __init__(self):
        self.scene = bpy.context.scene
        self.vl = bpy.context.view_layer
        self.saved = []
        self.temp_objects = []
        self.temp_materials = []
        self.hide_render = {}
        self.temp_node_groups = []

    def keep(self, owner, attr):
        self.saved.append((owner, attr, getattr(owner, attr)))

    def __enter__(self):
        sc, vl = self.scene, self.vl
        rd = sc.render
        for attr in ("engine", "resolution_x", "resolution_y", "resolution_percentage",
                     "filepath", "film_transparent"):
            self.keep(rd, attr)
        self.keep(rd.image_settings, "file_format")
        self.keep(rd.image_settings, "compression")
        self.keep(sc.view_settings, "view_transform")
        self.keep(sc.view_settings, "look")
        sh = sc.display.shading
        for attr in ("light", "color_type", "render_pass", "studio_light"):
            self.keep(sh, attr)
        self.saved.append((sh, "single_color", tuple(sh.single_color)))
        self.keep(vl, "material_override")
        self.keep(sc, "camera")
        for attr in ("use_pass_normal", "use_pass_z", "use_pass_ambient_occlusion"):
            if hasattr(vl, attr):
                self.keep(vl, attr)
        self.keep(rd, "use_compositing")
        self.keep(rd, "use_sequencer")
        self.keep(sc, "compositing_node_group")
        if hasattr(sc, "cycles"):
            self.keep(sc.cycles, "samples")
        if hasattr(sc, "eevee") and hasattr(sc.eevee, "taa_render_samples"):
            self.keep(sc.eevee, "taa_render_samples")
        return self

    def __exit__(self, exc_type, exc, tb):
        for owner, attr, value in reversed(self.saved):
            try:
                setattr(owner, attr, value)
            except Exception:
                pass
        for obj in self.temp_objects:
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if data is not None and getattr(data, "users", 0) == 0 and data.name in bpy.data.curves:
                bpy.data.curves.remove(data)
        for mat in self.temp_materials:
            if mat.name in bpy.data.materials:
                bpy.data.materials.remove(mat)
        for ng in self.temp_node_groups:
            if ng.name in bpy.data.node_groups:
                bpy.data.node_groups.remove(ng)
        for obj, value in self.hide_render.items():
            if obj.name in bpy.data.objects:
                obj.hide_render = value
        return False


def _setup_render(guard, width, height):
    rd = guard.scene.render
    rd.resolution_x = int(width)
    rd.resolution_y = int(height)
    rd.resolution_percentage = 100
    rd.image_settings.file_format = "PNG"
    rd.image_settings.compression = 100
    # A scene compositor (even an empty node tree) or sequencer strips replace the rendered frame and an
    # empty compositor writes no file at all; only the compositor passes switch compositing back on.
    rd.use_compositing = False
    rd.use_sequencer = False
    guard.scene.view_settings.view_transform = "Standard"
    guard.scene.view_settings.look = "None"


def _render_to(guard, path, engine):
    rd = guard.scene.render
    rd.engine = engine
    rd.filepath = str(path)
    if Path(path).exists() or Path(path).is_symlink():
        raise ToolError("OUTPUT_EXISTS: refusing to overwrite existing diagnostic output")
    result = bpy.ops.render.render(write_still=True)
    if "FINISHED" not in result:
        raise ToolError(f"Diagnostic render did not finish (operator result: {sorted(result)!r})")


def _workbench_pass(guard, path, kind):
    sh = guard.scene.display.shading
    sh.render_pass = "COMBINED"
    sh.color_type = "SINGLE"
    sh.single_color = (0.6, 0.6, 0.6)
    sh.light = "MATCAP" if kind == "matcap" else "STUDIO"
    _render_to(guard, path, "BLENDER_WORKBENCH")


def _wireframe_pass(guard, path, objects):
    # Blender 5.3's Wireframe modifier evaluates to a cage but renders solid; build
    # bevelled curves from the authored edges instead (deterministic, engine-agnostic).
    edges = []
    for obj in objects:
        if obj.type != "MESH" or not obj.data:
            continue
        mw = obj.matrix_world
        for edge in obj.data.edges:
            a, b = edge.vertices
            edges.append((mw @ obj.data.vertices[a].co, mw @ obj.data.vertices[b].co))
            if len(edges) > MAX_WIRE_EDGES:
                raise ToolError(f"wireframe pass exceeds {MAX_WIRE_EDGES} edge budget")
    if not edges:
        raise ToolError("wireframe pass found no mesh edges")
    center, size = R._combined_bounds(objects)
    curve = bpy.data.curves.new("__BridgeDiagWire", "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = max(1e-4, size * 0.004)
    curve.bevel_resolution = 2
    curve.use_fill_caps = True
    for a, b in edges:
        spline = curve.splines.new("POLY")
        spline.points.add(1)
        spline.points[0].co = (a.x, a.y, a.z, 1.0)
        spline.points[1].co = (b.x, b.y, b.z, 1.0)
    wire = bpy.data.objects.new("__BridgeDiagWire", curve)
    guard.scene.collection.objects.link(wire)
    guard.temp_objects.append(wire)
    for obj in objects:
        guard.hide_render[obj] = obj.hide_render
        obj.hide_render = True
    sh = guard.scene.display.shading
    sh.render_pass = "COMBINED"
    sh.color_type = "SINGLE"
    sh.single_color = (0.85, 0.85, 0.85)
    sh.light = "STUDIO"
    try:
        _render_to(guard, path, "BLENDER_WORKBENCH")
    finally:
        for obj, value in guard.hide_render.items():
            obj.hide_render = value
        guard.hide_render.clear()
        bpy.data.objects.remove(wire, do_unlink=True)
        guard.temp_objects.remove(wire)
        if curve.users == 0:
            bpy.data.curves.remove(curve)


def _uv_checker_pass(guard, path):
    vl = guard.vl
    if hasattr(guard.scene, "eevee") and hasattr(guard.scene.eevee, "taa_render_samples"):
        guard.scene.eevee.taa_render_samples = 16
    mat = bpy.data.materials.new("__BridgeDiagChecker")
    guard.temp_materials.append(mat)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    tex = nt.nodes.new("ShaderNodeTexChecker")
    tex.inputs["Scale"].default_value = 8.0
    coord = nt.nodes.new("ShaderNodeTexCoord")
    nt.links.new(coord.outputs["UV"], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    vl.material_override = mat
    _render_to(guard, path, "BLENDER_EEVEE")


def _material_id_pass(guard, path, objects):
    if hasattr(guard.scene, "eevee") and hasattr(guard.scene.eevee, "taa_render_samples"):
        guard.scene.eevee.taa_render_samples = 16
    mats = []
    for obj in objects:
        for slot in getattr(obj, "material_slots", []):
            if slot.material is not None and slot.material not in mats:
                mats.append(slot.material)
    if not mats:
        raise ToolError("material_id pass found no materials on the framed objects")
    if len(mats) > MAX_MATERIALS:
        raise ToolError(f"material_id pass exceeds {MAX_MATERIALS} material budget")
    for index, mat in enumerate(mats):
        guard.keep(mat, "use_nodes")
        if not mat.use_nodes:
            mat.use_nodes = True
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is None:
            raise ToolError(f"material_id pass: material '{mat.name}' has no Principled BSDF to override")
        hue = (index * 0.61803398875) % 1.0
        rgb = colorsys.hsv_to_rgb(hue, 0.85, 0.95)
        for sock_name in ("Base Color", "Emission Color", "Emission Strength"):
            if sock_name in bsdf.inputs:
                guard.keep(bsdf.inputs[sock_name], "default_value")
        bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
        if "Emission Color" in bsdf.inputs:
            bsdf.inputs["Emission Color"].default_value = (*rgb, 1.0)
        if "Emission Strength" in bsdf.inputs:
            bsdf.inputs["Emission Strength"].default_value = 1.0
    _render_to(guard, path, "BLENDER_EEVEE")


def _ramp(values):
    x = np.clip(np.asarray(values, dtype=np.float64), 0.0, 1.0) * (len(RAMP) - 1)
    low = np.minimum(x.astype(np.int64), len(RAMP) - 2)
    f = (x - low)[:, None]
    return RAMP[low] * (1.0 - f) + RAMP[low + 1] * f


def _diverging(values):
    """-1 blue, 0 white, +1 red (sRGB)."""
    s = np.clip(np.asarray(values, dtype=np.float64), -1.0, 1.0)[:, None]
    white = np.ones(3)
    return np.where(s >= 0, white + s * (np.array([1.0, 0, 0]) - white), white - s * (np.array([0, 0, 1.0]) - white))


def _linear(srgb):
    return np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)


def _group_weights(obj, name):
    group = obj.vertex_groups.get(name)
    weights = np.zeros(len(obj.data.vertices), dtype=np.float64)
    if group is None:
        return None
    index = group.index
    for vertex in obj.data.vertices:
        for element in vertex.groups:
            if element.group == index:
                weights[vertex.index] = element.weight
                break
    return weights


def _armatures(obj):
    return [m.object for m in obj.modifiers
            if m.type == "ARMATURE" and m.show_viewport and getattr(m.object, "type", "") == "ARMATURE"]


def _vertex_strain(obj):
    """Signed per-vertex log edge-length change, rest -> current pose; the strongest incident edge wins."""
    from . import deformation
    rigs = list(dict.fromkeys(_armatures(obj)))
    if not rigs:
        return None, {"skipped": "no armature modifier"}
    positions = {rig: rig.data.pose_position for rig in rigs}
    masks = [m for m in obj.modifiers if m.type == "MASK" and m.show_viewport]
    try:
        for modifier in masks:
            modifier.show_viewport = False
        for rig in rigs:
            rig.data.pose_position = "REST"
        bpy.context.view_layer.update()
        rest, topology = deformation._evaluated(obj, bpy.context.evaluated_depsgraph_get(), True)
        for rig in rigs:
            rig.data.pose_position = "POSE"
        bpy.context.view_layer.update()
        posed, _ = deformation._evaluated(obj, bpy.context.evaluated_depsgraph_get())
    finally:
        for modifier in masks:
            modifier.show_viewport = True
        for rig, value in positions.items():
            rig.data.pose_position = value
        bpy.context.view_layer.update()
    count = len(obj.data.vertices)
    if len(rest) != count or len(posed) != count:
        return None, {"skipped": "modifiers change the vertex count"}
    edges = topology["edges"]
    rest_len = np.linalg.norm(rest[edges[:, 0]] - rest[edges[:, 1]], axis=1)
    posed_len = np.linalg.norm(posed[edges[:, 0]] - posed[edges[:, 1]], axis=1)
    valid = rest_len > 1e-9
    strain = np.zeros(len(edges))
    strain[valid] = np.log(posed_len[valid] / rest_len[valid])
    stretched, compressed = np.zeros(count), np.zeros(count)
    for column in (0, 1):
        np.maximum.at(stretched, edges[:, column], strain)
        np.minimum.at(compressed, edges[:, column], strain)
    per_vertex = np.where(stretched >= -compressed, stretched, compressed)
    ratios = np.exp(strain[valid]) if valid.any() else np.ones(1)
    return per_vertex, {
        "rigs": [rig.name for rig in rigs],
        "pose_position": {rig.name: value for rig, value in positions.items()},
        "max_ratio": round(float(ratios.max()), 4),
        "min_ratio": round(float(ratios.min()), 4),
    }


def _shape_key_delta(obj, name):
    keys = obj.data.shape_keys
    block = keys.key_blocks.get(name) if keys else None
    if block is None:
        return None, None, {"skipped": "no such shape key"}
    count = len(obj.data.vertices)
    co = np.empty(count * 3)
    block.data.foreach_get("co", co)
    base = np.empty(count * 3)
    relative = block.relative_key if block.relative_key is not None else keys.reference_key
    relative.data.foreach_get("co", base)
    delta = (co - base).reshape(-1, 3) @ np.array(obj.matrix_world, dtype=np.float64)[:3, :3].T
    distance = np.linalg.norm(delta, axis=1)
    if block.vertex_group:
        mask = _group_weights(obj, block.vertex_group)
        if mask is not None:
            distance = distance * mask
    index = list(keys.key_blocks).index(block)
    return distance, index, {
        "shape_key": block.name, "relative_key": relative.name, "value": round(float(block.value), 4),
        "mute": bool(block.mute), "vertex_group": block.vertex_group,
        "moved_vertices": int((distance > 1e-6).sum()), "max_delta_m": round(float(distance.max()), 6),
    }


def _heat_pass(guard, path, kind, objects, vertex_group, shape_key, stretch_limit):
    """Colour the framed meshes with a temporary point colour attribute and render them alone in Workbench."""
    meshes = [obj for obj in objects if obj.type == "MESH" and obj.data is not None]
    editing = [obj.name for obj in meshes if obj.mode == "EDIT"]
    if editing:
        raise ToolError(f"{kind} heatmap needs Object Mode; in Edit Mode: {editing}")
    if kind == "weight" and not vertex_group:
        raise ToolError("weight heatmap needs vertex_group")
    if kind == "shape_key" and not shape_key:
        raise ToolError("shape_key heatmap needs shape_key")
    colored, skipped, added, pinned, muted = [], [], [], [], []
    framed = set(objects)
    try:
        for obj in guard.scene.objects:
            if obj in framed or obj.hide_render or obj.type in {"LIGHT", "CAMERA"}:
                continue
            # outfit switches drive hide_render; a live driver would show the object again on evaluation
            drivers = obj.animation_data.drivers if obj.animation_data else []
            for fcurve in drivers:
                if fcurve.data_path == "hide_render" and not fcurve.mute:
                    fcurve.mute = True
                    muted.append(fcurve)
            guard.hide_render[obj] = obj.hide_render
            obj.hide_render = True
        for obj in meshes:
            me = obj.data
            if me.library is not None or HEAT_ATTRIBUTE in me.attributes:
                skipped.append({"object": obj.name, "skipped": "linked or already coloured mesh data"})
                continue
            if kind == "weight":
                values = _group_weights(obj, vertex_group)
                info = {"vertex_group": vertex_group}
                if values is None:
                    skipped.append({"object": obj.name, "skipped": "no such vertex group"})
                    continue
                info.update({"weighted_vertices": int((values > 0).sum()), "max_weight": round(float(values.max()), 4)})
                colors = _ramp(values)
            elif kind == "stretch":
                values, info = _vertex_strain(obj)
                if values is None:
                    skipped.append({"object": obj.name, **info})
                    continue
                limit = np.log(max(1.01, float(stretch_limit)))
                colors = _diverging(values / limit)
            else:
                values, index, info = _shape_key_delta(obj, shape_key)
                if values is None:
                    skipped.append({"object": obj.name, **info})
                    continue
                peak = float(values.max())
                colors = _ramp(values / peak if peak > 0 else values)
                pinned.append((obj, obj.show_only_shape_key, obj.active_shape_key_index))
                obj.active_shape_key_index = index
                obj.show_only_shape_key = True
            attrs = me.color_attributes
            saved = (attrs.active_color_name, attrs.default_color_name)
            attribute = attrs.new(HEAT_ATTRIBUTE, "FLOAT_COLOR", "POINT")
            added.append((me, saved))
            rgba = np.ones((len(me.vertices), 4))
            rgba[:, :3] = _linear(colors)
            attribute.data.foreach_set("color", rgba.ravel())
            attrs.active_color_name = HEAT_ATTRIBUTE
            attrs.default_color_name = HEAT_ATTRIBUTE
            me.update()
            colored.append({"object": obj.name, **info})
        if not colored:
            raise ToolError(f"{kind} heatmap coloured nothing: {skipped}")
        sh = guard.scene.display.shading
        sh.render_pass = "COMBINED"
        sh.color_type = "VERTEX"
        sh.light = "STUDIO"
        _render_to(guard, path, "BLENDER_WORKBENCH")
    finally:
        for me, (active, default) in added:
            attribute = me.color_attributes.get(HEAT_ATTRIBUTE)
            if attribute is not None:
                me.color_attributes.remove(attribute)
            # removing an attribute leaves the active/default names pointing at it; '' clears them
            for attr, value in (("active_color_name", active), ("default_color_name", default)):
                setattr(me.color_attributes, attr, value or "")
            me.update()
        for obj, show_only, index in pinned:
            obj.show_only_shape_key = show_only
            obj.active_shape_key_index = index
        for obj, value in guard.hide_render.items():
            obj.hide_render = value
        guard.hide_render.clear()
        for fcurve in muted:
            fcurve.mute = False
    legend = {
        "weight": "weight-paint ramp: 0 blue, 0.25 cyan, 0.5 green, 0.75 yellow, 1 red",
        "stretch": f"edge length change rest->pose: blue compressed to 1/{stretch_limit:g}, white unchanged, "
                   f"red stretched to x{stretch_limit:g}; per vertex the strongest incident edge",
        "shape_key": "key pinned alone in the current pose; delta on the weight ramp, red = max_delta_m",
    }[kind]
    return {"legend": legend, "objects": colored, "skipped": skipped}


def _depth_bounds(camera, objects):
    forward = camera.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    origin = camera.matrix_world.translation
    depths = []
    for obj in objects:
        for corner in obj.bound_box:
            depths.append((obj.matrix_world @ Vector(corner) - origin).dot(forward))
    near = min(depths)
    far = max(depths)
    if far - near < 1e-3:
        far = near + 1.0
    return max(0.0, near), far


def _compositor_pass(guard, path, kind, objects, camera):
    vl = guard.vl
    vl.use_pass_normal = True
    vl.use_pass_z = True
    vl.use_pass_ambient_occlusion = True
    guard.scene.cycles.samples = 16
    guard.scene.render.film_transparent = True
    ng = bpy.data.node_groups.new("__BridgeDiagComp", "CompositorNodeTree")
    guard.temp_node_groups.append(ng)
    ng.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    rl = ng.nodes.new("CompositorNodeRLayers")
    out = ng.nodes.new("NodeGroupOutput")
    detail = {}
    if kind == "normal":
        # Cycles emits signed normals; PNG clamps negatives to black and loses half the
        # orientations. Remap to [0,1] and mask the background with the render alpha.
        scale = ng.nodes.new("ShaderNodeVectorMath")
        scale.operation = "SCALE"
        scale.inputs["Scale"].default_value = 0.5
        bias = ng.nodes.new("ShaderNodeVectorMath")
        bias.operation = "ADD"
        bias.inputs[1].default_value = (0.5, 0.5, 0.5)
        mix = ng.nodes.new("ShaderNodeMixRGB")
        mix.inputs["Color1"].default_value = (0, 0, 0, 1)
        ng.links.new(rl.outputs["Normal"], scale.inputs[0])
        ng.links.new(scale.outputs["Vector"], bias.inputs[0])
        ng.links.new(bias.outputs["Vector"], mix.inputs["Color2"])
        ng.links.new(rl.outputs["Alpha"], mix.inputs["Factor"])
        source = mix.outputs["Color"]
    elif kind == "ao":
        source = rl.outputs["AO"] if "AO" in rl.outputs else rl.outputs["Ambient Occlusion"]
    else:
        near, far = _depth_bounds(camera, objects)
        remap = ng.nodes.new("ShaderNodeMapRange")
        remap.inputs["From Min"].default_value = near
        remap.inputs["From Max"].default_value = far
        remap.inputs["To Min"].default_value = 0.0
        remap.inputs["To Max"].default_value = 1.0
        remap.clamp = True
        ng.links.new(rl.outputs["Depth"], remap.inputs["Value"])
        mask = ng.nodes.new("ShaderNodeMixRGB")
        mask.inputs["Color1"].default_value = (0, 0, 0, 1)
        ng.links.new(remap.outputs["Result"], mask.inputs["Color2"])
        ng.links.new(rl.outputs["Alpha"], mask.inputs["Factor"])
        source = mask.outputs["Color"]
        detail = {"depth_min_m": near, "depth_max_m": far}
    ng.links.new(source, out.inputs[0])
    guard.scene.compositing_node_group = ng
    guard.scene.render.use_compositing = True
    _render_to(guard, path, "CYCLES")
    return detail


def render_diagnostic_pass(passes=None, width=512, height=512, view="three_quarter", frame_objects=None,
                           vertex_group="", shape_key="", stretch_limit=2.0):
    passes = list(passes or ["clay"])
    unknown = [p for p in passes if p not in PASS_KINDS]
    if unknown:
        raise ToolError(f"Unknown diagnostic passes {unknown}; available: {list(PASS_KINDS)}")
    if not passes:
        raise ToolError("passes must not be empty")
    width = max(64, min(int(width), 2048))
    height = max(64, min(int(height), 2048))
    if view not in {"camera", *R.VIEW_DIRECTIONS}:
        raise ToolError("Unknown view preset")
    scene = bpy.context.scene
    if view == "camera" and scene.camera is None:
        raise ToolError("No active camera. Create one with place_camera first.")
    objects = R._frame_objects(frame_objects or [])
    entries = []
    content = []
    with _StateGuard() as guard:
        if view == "camera":
            camera, created, saved = scene.camera, False, None
        else:
            camera, created, saved, _names = R._place_preview_camera(view, objects)
        try:
            _setup_render(guard, width, height)
            for kind in passes:
                path = R._unique_path(f"diag-{kind}")
                detail = {}
                guard.scene.render.use_compositing = False  # a compositor pass before must not filter this one
                if kind in ("clay", "matcap"):
                    _workbench_pass(guard, path, kind)
                    engine = "BLENDER_WORKBENCH"
                elif kind == "wireframe":
                    _wireframe_pass(guard, path, objects)
                    engine = "BLENDER_WORKBENCH"
                elif kind in HEAT_KINDS:
                    detail = _heat_pass(guard, path, kind, objects, vertex_group, shape_key, stretch_limit)
                    engine = "BLENDER_WORKBENCH"
                elif kind == "uv_checker":
                    _uv_checker_pass(guard, path)
                    engine = "BLENDER_EEVEE"
                elif kind in ("normal", "ao", "depth"):
                    detail = _compositor_pass(guard, path, kind, objects, camera)
                    engine = "CYCLES"
                else:
                    _material_id_pass(guard, path, objects)
                    engine = "BLENDER_EEVEE"
                w, h = R._png_size(path)
                size = Path(path).stat().st_size
                if size > R.MAX_IMAGE_BYTES:
                    raise ToolError(f"Diagnostic image too large ({size} bytes); lower resolution")
                entries.append({
                    "pass": kind,
                    "path": str(path),
                    "width": w,
                    "height": h,
                    "size_bytes": size,
                    "engine": engine,
                    "detail": detail,
                    "provenance": "native_diagnostic",
                })
                content.append({"type": "image", "data": base64.b64encode(Path(path).read_bytes()).decode("ascii"), "mimeType": "image/png"})
        finally:
            R._drop_preview_camera(camera, created, saved)
    payload = {"passes": entries, "view": view, "scene_revision": R._scene_revision()}
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}] + content,
        "structuredContent": payload,
        "isError": False,
    }


TOOLS = {
    "render_diagnostic_pass": {
        "fn": render_diagnostic_pass,
        "description": (
            "Render native diagnostic vision passes as bounded PNGs: clay, matcap, wireframe (edge cage), "
            "uv_checker (UV layout), material_id (per-material hue), normal (world normals encoded as "
            "n*0.5+0.5, black background), ao, depth (native Cycles Z remapped over the framed bounds, "
            "black background; metric min/max in metres returned in detail), and skinning heatmaps of the "
            "framed meshes rendered alone: weight (vertex_group on the weight-paint ramp), stretch (edge "
            "length change from the armature rest position to the current pose, blue compressed, white "
            "unchanged, red stretched up to stretch_limit) and shape_key (that key pinned alone in the "
            "current pose, vertex-group mask respected, its delta on the ramp); pose the rig or set the "
            "frame first and render two copies the same way for before/after views. "
            "Workbench/EEVEE/Cycles with exact scene-state restore; no permanent mutation. Use to judge "
            "form, topology, UVs, material boundaries, orientation and metric depth instead of guessing "
            "from a beauty render."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "passes": {"type": "array", "items": {"type": "string", "enum": list(PASS_KINDS)}, "default": ["clay"]},
                "width": {"type": "integer", "default": 512, "minimum": 64, "maximum": 2048},
                "height": {"type": "integer", "default": 512, "minimum": 64, "maximum": 2048},
                "view": {"type": "string", "enum": ["camera", *R.VIEW_DIRECTIONS], "default": "three_quarter"},
                "frame_objects": {"type": "array", "items": {"type": "string"}, "default": []},
                "vertex_group": {"type": "string", "default": "", "description": "Group for the weight pass."},
                "shape_key": {"type": "string", "default": "", "description": "Key for the shape_key pass."},
                "stretch_limit": {"type": "number", "default": 2.0, "minimum": 1.01, "maximum": 10.0,
                                  "description": "Edge length ratio at which the stretch colours saturate."},
            },
        },
        "annotations": READ_ONLY,
    },
}
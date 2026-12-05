# SPDX-License-Identifier: GPL-3.0-or-later
"""Disposable background Blender worker for typed Cycles baking (T1 bake_mesh_maps).

Run inside a temp snapshot by render_jobs:
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
        <scene.blend> --python bake_maps_worker.py -- <config.json>
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sys
import traceback

import bmesh
import bpy
from mathutils import Vector
import numpy as np


def _write_json_atomic(path: Path, payload: dict):
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _write_progress(progress_path: Path, done: int, total: int, current_map: str | None):
    _write_json_atomic(progress_path, {
        "maps_done": int(done),
        "maps_total": int(total),
        "percent": round(100.0 * done / total, 2) if total else 0.0,
        "current_map": current_map,
    })


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _ensure_node_tree(mat):
    if mat.node_tree is None:
        mat.use_nodes = True
    return mat.node_tree


def _select_device(scene, requested_device: str) -> str:
    req = str(requested_device or "CPU").upper()
    if req == "CPU":
        scene.cycles.device = "CPU"
        return "CPU"
    try:
        prefs = bpy.context.preferences.addons.get("cycles")
        cprefs = prefs.preferences if prefs else None
        if cprefs is not None:
            for ctype in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
                try:
                    cprefs.compute_device_type = ctype
                    cprefs.get_devices()
                    devs = [d for d in cprefs.devices if d.type == ctype]
                    if devs:
                        for d in devs:
                            d.use = True
                        scene.cycles.device = "GPU"
                        return f"GPU:{ctype}"
                except Exception:
                    continue
    except Exception:
        pass
    scene.cycles.device = "CPU"
    return "CPU_FALLBACK" if req == "GPU" else "CPU"


def _set_image_colorspace(img, is_color: bool):
    if not is_color:
        for candidate in ("Non-Color", "Generic Data", "Raw"):
            try:
                img.colorspace_settings.name = candidate
                return
            except Exception:
                continue
        return
    for candidate in ("sRGB", "sRGB IETF", "sRGB (Rec. 709)"):
        try:
            img.colorspace_settings.name = candidate
            return
        except Exception:
            continue


def _save_baked_image(scene, img, out_path: Path, file_format: str, is_color: bool) -> dict:
    fmt = str(file_format or "PNG16").upper()
    s = scene.render.image_settings
    if fmt == "EXR":
        s.file_format = "OPEN_EXR"
        s.color_mode = "RGBA"
        s.color_depth = "32"
        if hasattr(s, "exr_codec"):
            s.exr_codec = "ZIP"
        s.color_management = "OVERRIDE"
        s.view_settings.view_transform = "Raw"
        bit_depth = 32
    elif fmt == "PNG8":
        s.file_format = "PNG"
        s.color_mode = "RGBA"
        s.color_depth = "8"
        s.color_management = "OVERRIDE"
        s.view_settings.view_transform = "Standard" if is_color else "Raw"
        bit_depth = 8
    else:
        s.file_format = "PNG"
        s.color_mode = "RGBA"
        s.color_depth = "16"
        s.color_management = "OVERRIDE"
        s.view_settings.view_transform = "Standard" if is_color else "Raw"
        bit_depth = 16

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save_render(str(out_path), scene=scene)
    return {"file_format": s.file_format, "bit_depth": bit_depth}


def _pixel_stats(img, check_unit_normal: bool = False) -> dict:
    w, h = int(img.size[0]), int(img.size[1])
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    arr = buf.reshape(h, w, 4)

    nan_count = int(np.isnan(arr).sum())
    inf_count = int(np.isinf(arr).sum())
    finite_mask = np.isfinite(arr).all(axis=2)
    alpha_mask = (arr[:, :, 3] > 0.5) & finite_mask
    if not np.any(alpha_mask):
        alpha_mask = finite_mask

    rgb = arr[:, :, :3][alpha_mask]
    if len(rgb) == 0:
        return {
            "covered_fraction": 0.0,
            "nan_count": nan_count,
            "inf_count": inf_count,
            "min": 0.0,
            "max": 0.0,
            "mean": 0.0,
            "std": 0.0,
        }

    lum = 0.2126 * rgb[:, 0] + 0.7152 * rgb[:, 1] + 0.0722 * rgb[:, 2]
    stats = {
        "covered_fraction": round(float(alpha_mask.mean()), 4),
        "nan_count": nan_count,
        "inf_count": inf_count,
        "min": round(float(rgb.min()), 6),
        "max": round(float(rgb.max()), 6),
        "mean": round(float(lum.mean()), 6),
        "std": round(float(lum.std()), 6),
        "channel_mean": [round(float(rgb[:, c].mean()), 6) for c in range(3)],
    }
    if check_unit_normal:
        nvec = rgb * 2.0 - 1.0
        nlen = np.linalg.norm(nvec, axis=1)
        stats["normal_unit_len_mean"] = round(float(nlen.mean()), 5)
        stats["normal_unit_len_min"] = round(float(nlen.min()), 5)
        stats["normal_unit_len_max"] = round(float(nlen.max()), 5)
    return stats


def _compute_mean_curvature_attribute(obj) -> dict:
    """Compute world-space mean-curvature approximation onto POINT FLOAT attribute 'bab_bake_curvature'."""
    me = obj.data
    mw = obj.matrix_world
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    nv = len(bm.verts)
    verts_w = [mw @ v.co for v in bm.verts]
    accum_n = [Vector((0.0, 0.0, 0.0)) for _ in range(nv)]
    for f in bm.faces:
        vs = f.verts
        if len(vs) < 3:
            continue
        p0 = verts_w[vs[0].index]
        for k in range(1, len(vs) - 1):
            cr = (verts_w[vs[k].index] - p0).cross(verts_w[vs[k + 1].index] - p0)
            for vi in (vs[0].index, vs[k].index, vs[k + 1].index):
                accum_n[vi] += cr

    norms_w = []
    for v_n in accum_n:
        if v_n.length > 1e-12:
            norms_w.append(v_n.normalized())
        else:
            norms_w.append(Vector((0.0, 0.0, 1.0)))

    curv = np.zeros(nv, dtype=np.float64)
    for vi, v in enumerate(bm.verts):
        nv_w = norms_w[vi]
        pv_w = verts_w[vi]
        samples = []
        for e in v.link_edges:
            other = e.other_vert(v).index
            d = verts_w[other] - pv_w
            dist2 = d.dot(d)
            if dist2 > 1e-12:
                samples.append(-2.0 * nv_w.dot(d) / dist2)
        if samples:
            curv[vi] = sum(samples) / len(samples)

    bm.free()

    raw_min = float(curv.min()) if nv else 0.0
    raw_max = float(curv.max()) if nv else 0.0
    # Smooth everywhere-convex surfaces like a torus have positive minor curvature everywhere;
    # centering by median separates convex ridges from inner concave/saddle valleys around 0.5.
    center = float(np.median(curv)) if (nv and raw_min >= -1e-4 and (raw_max - raw_min) > 1e-4) else 0.0
    dev = curv - center
    p98_scale = max(float(np.percentile(np.abs(dev), 98)) if nv else 1.0, 1e-6)
    encoded = np.clip(0.5 + 0.5 * np.tanh(1.5 * dev / p98_scale), 0.0, 1.0).astype(np.float32)

    attr = me.attributes.get("bab_bake_curvature")
    if attr is None:
        attr = me.attributes.new(name="bab_bake_curvature", type="FLOAT", domain="POINT")
    attr.data.foreach_set("value", encoded)
    return {
        "encoding": "0.5_neutral_gt0.5_convex_lt0.5_concave",
        "center_offset": round(center, 6),
        "p98_scale": round(p98_scale, 6),
        "raw_min": round(raw_min, 6),
        "raw_max": round(raw_max, 6),
    }


def _assign_single_material(obj, mat):
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    for p in obj.data.polygons:
        p.material_index = 0


def _restore_original_materials(obj, orig_mats, orig_poly_mats):
    obj.data.materials.clear()
    for mat in orig_mats:
        obj.data.materials.append(mat)
    for p, idx in zip(obj.data.polygons, orig_poly_mats):
        p.material_index = idx


def _build_helper_material(name, img, builder_fn):
    mat = bpy.data.materials.new(name=name)
    nt = _ensure_node_tree(mat)
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    nt.nodes.active = tex
    tex.select = True
    builder_fn(nt, out)
    return mat


def _bake_single_map(scene, obj, map_name, img, params, world_bmin, world_extent, orig_mats, orig_poly_mats):
    is_color = map_name == "pbr_base_color"
    _set_image_colorspace(img, is_color=is_color)

    samples = int(params["samples"])
    margin = int(params["margin"])
    ray_distance = float(params["ray_distance"])
    only_local_ao = bool(params["only_local_ao"])

    scene.render.bake.margin = margin
    scene.render.bake.use_clear = True
    scene.render.bake.use_pass_direct = False
    scene.render.bake.use_pass_indirect = False
    scene.render.bake.use_selected_to_active = False

    meta = {}
    approx = False
    method = ""
    tmp_mats = []

    try:
        if map_name == "curvature":
            approx = True
            method = "bmesh_mean_curvature_tanh_v1"
            meta = _compute_mean_curvature_attribute(obj)

            def build_curv(nt, out):
                em = nt.nodes.new("ShaderNodeEmission")
                at = nt.nodes.new("ShaderNodeAttribute")
                at.attribute_name = "bab_bake_curvature"
                nt.links.new(at.outputs["Fac"], em.inputs["Color"])
                nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

            mat = _build_helper_material("__BAB_Bake_Curvature", img, build_curv)
            tmp_mats.append(mat)
            _assign_single_material(obj, mat)
            scene.cycles.samples = max(1, min(samples, 4))
            bpy.ops.object.bake(type="EMIT", margin=margin, use_clear=True)

        elif map_name == "ao":
            approx = False
            method = "cycles_ao_shader_emit_v1"
            cyc_s = max(1, min(samples, 8))
            ao_s = max(4, min(32, math.ceil(samples / cyc_s)))

            def build_ao(nt, out):
                em = nt.nodes.new("ShaderNodeEmission")
                ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
                ao.samples = ao_s
                ao.inside = False
                ao.only_local = only_local_ao
                ao.inputs["Distance"].default_value = ray_distance
                nt.links.new(ao.outputs["AO"], em.inputs["Color"])
                nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

            mat = _build_helper_material("__BAB_Bake_AO", img, build_ao)
            tmp_mats.append(mat)
            _assign_single_material(obj, mat)
            scene.cycles.samples = cyc_s
            bpy.ops.object.bake(type="EMIT", margin=margin, use_clear=True)
            meta = {"ray_distance": ray_distance, "only_local": only_local_ao, "cycles_samples": cyc_s, "ao_samples": ao_s}

        elif map_name == "thickness":
            approx = True
            method = "cycles_ao_inside_raycast_v1"
            cyc_s = max(1, min(samples, 8))
            ao_s = max(4, min(32, math.ceil(samples / cyc_s)))

            def build_thick(nt, out):
                em = nt.nodes.new("ShaderNodeEmission")
                ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
                ao.samples = ao_s
                ao.inside = True
                ao.only_local = True
                ao.inputs["Distance"].default_value = ray_distance
                nt.links.new(ao.outputs["AO"], em.inputs["Color"])
                nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

            mat = _build_helper_material("__BAB_Bake_Thickness", img, build_thick)
            tmp_mats.append(mat)
            _assign_single_material(obj, mat)
            scene.cycles.samples = cyc_s
            bpy.ops.object.bake(type="EMIT", margin=margin, use_clear=True)
            meta = {"encoding": "0_thin_to_1_thick", "ray_distance": ray_distance, "cycles_samples": cyc_s, "ao_samples": ao_s}

        elif map_name == "ws_normal":
            approx = False
            method = "cycles_world_normal_emit_v1"

            def build_wn(nt, out):
                em = nt.nodes.new("ShaderNodeEmission")
                g = nt.nodes.new("ShaderNodeNewGeometry")
                vn = nt.nodes.new("ShaderNodeVectorMath")
                vn.operation = "NORMALIZE"
                vm = nt.nodes.new("ShaderNodeVectorMath")
                vm.operation = "MULTIPLY_ADD"
                vm.inputs[1].default_value = (0.5, 0.5, 0.5)
                vm.inputs[2].default_value = (0.5, 0.5, 0.5)
                nt.links.new(g.outputs["Normal"], vn.inputs[0])
                nt.links.new(vn.outputs["Vector"], vm.inputs[0])
                nt.links.new(vm.outputs["Vector"], em.inputs["Color"])
                nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

            mat = _build_helper_material("__BAB_Bake_WSNormal", img, build_wn)
            tmp_mats.append(mat)
            _assign_single_material(obj, mat)
            scene.cycles.samples = max(1, min(samples, 4))
            bpy.ops.object.bake(type="EMIT", margin=margin, use_clear=True)
            meta = {"normal_space": "WORLD", "encoding": "n*0.5+0.5"}

        elif map_name == "position":
            approx = False
            method = "cycles_position_bbox_normalized_v1"

            def build_pos(nt, out):
                em = nt.nodes.new("ShaderNodeEmission")
                g = nt.nodes.new("ShaderNodeNewGeometry")
                sub = nt.nodes.new("ShaderNodeVectorMath")
                sub.operation = "SUBTRACT"
                sub.inputs[1].default_value = tuple(world_bmin)
                div = nt.nodes.new("ShaderNodeVectorMath")
                div.operation = "DIVIDE"
                div.inputs[1].default_value = tuple(world_extent)
                nt.links.new(g.outputs["Position"], sub.inputs[0])
                nt.links.new(sub.outputs["Vector"], div.inputs[0])
                nt.links.new(div.outputs["Vector"], em.inputs["Color"])
                nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

            mat = _build_helper_material("__BAB_Bake_Position", img, build_pos)
            tmp_mats.append(mat)
            _assign_single_material(obj, mat)
            scene.cycles.samples = max(1, min(samples, 4))
            bpy.ops.object.bake(type="EMIT", margin=margin, use_clear=True)
            # Clamp out-of-range precision noise cleanly into [0, 1]
            buf = np.empty(len(img.pixels), dtype=np.float32)
            img.pixels.foreach_get(buf)
            arr = buf.reshape(-1, 4)
            arr[:, :3] = np.clip(arr[:, :3], 0.0, 1.0)
            img.pixels.foreach_set(arr.ravel())
            meta = {"space": "WORLD", "bbox_min": world_bmin, "bbox_max": [round(world_bmin[i] + world_extent[i], 6) for i in range(3)], "bbox_extent": world_extent}

        elif map_name == "ts_normal":
            approx = False
            method = "cycles_tangent_normal_bake_v1"
            _restore_original_materials(obj, orig_mats, orig_poly_mats)
            saved_tex = []
            fallback_mat = None
            has_any_mat = any(m is not None for m in orig_mats)
            if not has_any_mat:
                def build_neutral(nt, out):
                    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
                    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
                fallback_mat = _build_helper_material("__BAB_Bake_TSNormal", img, build_neutral)
                tmp_mats.append(fallback_mat)
                _assign_single_material(obj, fallback_mat)
            else:
                for slot in obj.material_slots:
                    m = slot.material
                    if m is None:
                        continue
                    nt = _ensure_node_tree(m)
                    prev_active = nt.nodes.active
                    tex = nt.nodes.new("ShaderNodeTexImage")
                    tex.image = img
                    nt.nodes.active = tex
                    tex.select = True
                    saved_tex.append((nt, tex, prev_active))
            try:
                scene.cycles.samples = max(1, min(samples, 4))
                bpy.ops.object.bake(type="NORMAL", normal_space="TANGENT", margin=margin, use_clear=True)
            finally:
                for nt, tex, prev_active in saved_tex:
                    nt.nodes.remove(tex)
                    if prev_active is not None:
                        nt.nodes.active = prev_active
            meta = {"normal_space": "TANGENT", "encoding": "n*0.5+0.5"}

        elif map_name in {"pbr_base_color", "pbr_roughness", "pbr_metallic"}:
            approx = False
            method = "cycles_principled_socket_emit_v1"
            socket_map = {
                "pbr_base_color": "Base Color",
                "pbr_roughness": "Roughness",
                "pbr_metallic": "Metallic",
            }
            socket_name = socket_map[map_name]
            _restore_original_materials(obj, orig_mats, orig_poly_mats)
            if not any(m is not None for m in orig_mats):
                raise RuntimeError(f"Cannot bake '{map_name}': object '{obj.name}' has no materials")

            saved_states = []
            prev_filter = scene.cycles.pixel_filter_type
            if map_name == "pbr_metallic":
                scene.cycles.pixel_filter_type = "BOX"
            try:
                seen_mats = set()
                for slot in obj.material_slots:
                    m = slot.material
                    if m is None or m.name in seen_mats:
                        continue
                    seen_mats.add(m.name)
                    nt = _ensure_node_tree(m)
                    prev_active = nt.nodes.active
                    tex = nt.nodes.new("ShaderNodeTexImage")
                    tex.image = img
                    nt.nodes.active = tex
                    tex.select = True

                    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
                    if out is None:
                        out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
                    if out is None:
                        out = nt.nodes.new("ShaderNodeOutputMaterial")
                    orig_surf_from = out.inputs["Surface"].links[0].from_socket if out.inputs["Surface"].links else None
                    em = nt.nodes.new("ShaderNodeEmission")
                    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
                    sock = bsdf.inputs.get(socket_name) if bsdf is not None else None
                    if sock is not None and sock.links:
                        nt.links.new(sock.links[0].from_socket, em.inputs["Color"])
                    elif sock is not None:
                        val = sock.default_value
                        if socket_name == "Base Color":
                            em.inputs["Color"].default_value = tuple(val)
                        else:
                            f = float(val)
                            em.inputs["Color"].default_value = (f, f, f, 1.0)
                    else:
                        default_f = 0.5 if socket_name == "Roughness" else 0.0
                        em.inputs["Color"].default_value = (default_f, default_f, default_f, 1.0)

                    for l in list(out.inputs["Surface"].links):
                        nt.links.remove(l)
                    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
                    saved_states.append((nt, tex, em, out, orig_surf_from, prev_active))

                scene.cycles.samples = 1 if map_name == "pbr_metallic" else max(1, min(samples, 4))
                eff_margin = 0 if map_name == "pbr_metallic" else margin
                bpy.ops.object.bake(type="EMIT", margin=eff_margin, use_clear=True)
            finally:
                scene.cycles.pixel_filter_type = prev_filter
                for nt, tex, em, out, orig_from, prev_active in saved_states:
                    for l in list(out.inputs["Surface"].links):
                        nt.links.remove(l)
                    if orig_from is not None:
                        nt.links.new(orig_from, out.inputs["Surface"])
                    nt.nodes.remove(em)
                    nt.nodes.remove(tex)
                    if prev_active is not None:
                        nt.nodes.active = prev_active
            meta = {"socket": socket_name, "pixel_filter": "BOX" if map_name == "pbr_metallic" else "DEFAULT"}
        else:
            raise RuntimeError(f"Unsupported bake map '{map_name}'")

        stats = _pixel_stats(img, check_unit_normal=(map_name in {"ws_normal", "ts_normal"}))
        return {
            "map": map_name,
            "approximation": approx,
            "method": method,
            "colorspace_role": "srgb" if is_color else "data",
            "meta": meta,
            "pixel_stats": stats,
        }
    finally:
        for tm in tmp_mats:
            try:
                bpy.data.materials.remove(tm)
            except Exception:
                pass


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    if not args:
        raise RuntimeError("Usage: bake_maps_worker.py -- <config.json>")
    config = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    job_dir = Path(config["job_dir"])
    output_dir = Path(config["output_dir"])
    result_path = job_dir / "result.json"
    progress_path = job_dir / "progress.json"
    result = {"ok": False, "output_path": str(output_dir), "error": None, "artifacts": []}

    try:
        scene = bpy.context.scene
        if scene is None:
            raise RuntimeError("Snapshot has no active scene")

        obj = bpy.data.objects.get(config["object_name"])
        if obj is None or obj.type != "MESH" or obj.data is None:
            raise RuntimeError(f"Mesh object '{config['object_name']}' not found in snapshot")
        if not obj.data.polygons:
            raise RuntimeError(f"Mesh '{obj.name}' has no polygons")

        if bpy.context.active_object and bpy.context.active_object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for o in list(scene.objects):
            o.select_set(o == obj)
        obj.hide_viewport = False
        obj.hide_render = False
        try:
            obj.hide_set(False)
        except Exception:
            pass
        bpy.context.view_layer.objects.active = obj

        uv_name = config["uv_layer"]
        uv = obj.data.uv_layers.get(uv_name) if uv_name else obj.data.uv_layers.active
        if uv is None:
            raise RuntimeError(f"UV layer '{uv_name}' not found on '{obj.name}'")
        obj.data.uv_layers.active = uv
        uv.active_render = True

        scene.render.engine = "CYCLES"
        device_used = _select_device(scene, config.get("device", "CPU"))
        scene.cycles.use_denoising = False

        mw = obj.matrix_world
        world_pts = [mw @ v.co for v in obj.data.vertices]
        xs = [float(p.x) for p in world_pts]
        ys = [float(p.y) for p in world_pts]
        zs = [float(p.z) for p in world_pts]
        world_bmin = [round(min(xs), 6), round(min(ys), 6), round(min(zs), 6)]
        world_extent = [
            round(max(max(xs) - min(xs), 1e-6), 6),
            round(max(max(ys) - min(ys), 1e-6), 6),
            round(max(max(zs) - min(zs), 1e-6), 6),
        ]

        orig_mats = [slot.material for slot in obj.material_slots]
        orig_poly_mats = [p.material_index for p in obj.data.polygons]

        maps = list(config["maps"])
        res = int(config["resolution"])
        file_format = str(config.get("file_format", "PNG16")).upper()
        ext = ".exr" if file_format == "EXR" else ".png"
        safe_prefix = str(config["file_prefix"])
        total = len(maps)
        _write_progress(progress_path, 0, total, maps[0] if maps else None)

        artifacts = []
        for idx, map_name in enumerate(maps, 1):
            is_color = map_name == "pbr_base_color"
            img = bpy.data.images.new(f"__BAB_Bake_{map_name}", width=res, height=res, alpha=True, float_buffer=True)
            try:
                info = _bake_single_map(scene, obj, map_name, img, config, world_bmin, world_extent, orig_mats, orig_poly_mats)
                out_file = output_dir / f"{safe_prefix}_{map_name}{ext}"
                save_info = _save_baked_image(scene, img, out_file, file_format, is_color=is_color)
                artifacts.append({
                    **info,
                    "path": str(out_file),
                    "sha256": _sha256_file(out_file),
                    "file_bytes": out_file.stat().st_size,
                    "width": res,
                    "height": res,
                    **save_info,
                })
            finally:
                try:
                    bpy.data.images.remove(img)
                except Exception:
                    pass
            _write_progress(progress_path, idx, total, maps[idx] if idx < total else None)

        result.update({
            "ok": True,
            "output_path": str(output_dir),
            "object": obj.name,
            "uv_layer": uv.name,
            "resolution": res,
            "file_format": file_format,
            "device_used": device_used,
            "maps_done": total,
            "maps_total": total,
            "artifacts": artifacts,
        })
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()
    finally:
        _write_json_atomic(result_path, result)


if __name__ == "__main__":
    main()

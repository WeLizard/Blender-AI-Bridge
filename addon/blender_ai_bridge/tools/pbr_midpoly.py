# SPDX-License-Identifier: GPL-3.0-or-later
"""Mid-Poly PBR validation (pbr_validate) and Tripo salvage (rebuild_pbr_from_source).

Pure bpy/bmesh/numpy/mathutils + stdlib implementation aligned with:
- docs/TZ_MIDPOLY_PAINTING.md (T2, T3, §3 PBR bounds)
- M-01 / M-04 / M-07 / M-09 material contract & export honesty notes
- Face-Weighted-Normals (FWN) pipelines where omitting a Normal Map is valid.
"""

from __future__ import annotations

import math
from types import MappingProxyType

import bmesh
import bpy
from mathutils import Vector, noise
import numpy as np

from .color_management import image_colorspace_info
from .contract import _error, _request, _result
from .errors import ToolError
from .vision_contract import envelope

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
WRITE_IDEMPOTENT = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

GROUP_NAME = "BAB_REBUILT_PBR"
GROUP_TAG = "bab_rebuilt_pbr"
MAX_GRAPH_DEPTH = 16
MAX_NOISE_EVAL = 4096
MAX_LOOP_SAMPLE = 4096
MAX_GRID_DIM = 512

PROFILES = MappingProxyType({
    "midpoly_tripo": MappingProxyType({
        "albedo_min_srgb": 30.0,
        "albedo_max_srgb": 230.0,
        "albedo_out_warn": 0.02,
        "albedo_out_fail": 0.05,
        "albedo_sat_warn": 0.85,
        "baked_light_warn_r": 0.55,
        "baked_light_fail_r": 0.75,
        "baked_light_min_luma_std": 0.03,
        "roughness_min": 0.20,
        "roughness_max": 0.85,
        "roughness_out_warn": 0.05,
        "roughness_out_fail": 0.15,
        "roughness_min_std": 0.02,
        "roughness_min_entropy": 0.5,
        "flat_roughness_verdict": "fail",
        "metallic_mid_low": 0.10,
        "metallic_mid_high": 0.90,
        "metallic_mid_warn": 0.02,
        "metallic_mid_fail": 0.08,
        "mid_metallic_verdict": "fail",
        "normal_strength_warn": 0.50,
    }),
    "relaxed": MappingProxyType({
        "albedo_min_srgb": 15.0,
        "albedo_max_srgb": 240.0,
        "albedo_out_warn": 0.05,
        "albedo_out_fail": 0.15,
        "albedo_sat_warn": 0.92,
        "baked_light_warn_r": 0.65,
        "baked_light_fail_r": 0.85,
        "baked_light_min_luma_std": 0.04,
        "roughness_min": 0.05,
        "roughness_max": 0.95,
        "roughness_out_warn": 0.08,
        "roughness_out_fail": 0.20,
        "roughness_min_std": 0.01,
        "roughness_min_entropy": 0.25,
        "flat_roughness_verdict": "warn",
        "metallic_mid_low": 0.10,
        "metallic_mid_high": 0.90,
        "metallic_mid_warn": 0.05,
        "metallic_mid_fail": 0.20,
        "mid_metallic_verdict": "warn",
        "normal_strength_warn": 0.70,
    }),
    "stylized": MappingProxyType({
        "albedo_min_srgb": 20.0,
        "albedo_max_srgb": 242.0,
        "albedo_out_warn": 0.05,
        "albedo_out_fail": 0.15,
        "albedo_sat_warn": 0.95,
        "baked_light_warn_r": None,
        "baked_light_fail_r": None,
        "baked_light_min_luma_std": 0.04,
        "roughness_min": 0.10,
        "roughness_max": 0.95,
        "roughness_out_warn": 0.08,
        "roughness_out_fail": 0.25,
        "roughness_min_std": 0.01,
        "roughness_min_entropy": 0.25,
        "flat_roughness_verdict": "warn",
        "metallic_mid_low": 0.10,
        "metallic_mid_high": 0.90,
        "metallic_mid_warn": 0.05,
        "metallic_mid_fail": 0.25,
        "mid_metallic_verdict": "warn",
        "normal_strength_warn": 0.75,
    }),
})

COLOR_SOCKETS = frozenset({
    "Base Color", "Emission Color", "Coat Tint", "Sheen Tint", "Specular Tint",
})
DATA_SOCKETS = frozenset({
    "Roughness", "Metallic", "Normal", "Height", "Alpha", "Coat Roughness",
    "Specular IOR Level", "Subsurface Weight", "Transmission Weight", "Anisotropic",
    "Sheen Roughness", "Coat Weight", "Diffuse Roughness",
})
_VERDICT_RANK = {"pass": 0, "warn": 1, "fail": 2}


def _worst_verdict(*verdicts):
    best = "pass"
    for v in verdicts:
        if v in _VERDICT_RANK and _VERDICT_RANK[v] > _VERDICT_RANK[best]:
            best = v
    return best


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


def _materials_for(obj=None, material_id=""):
    if material_id:
        material = bpy.data.materials.get(str(material_id))
        if material is None:
            raise ToolError(f"Material '{material_id}' not found")
        return [material]
    if obj is not None:
        materials = []
        for slot in getattr(obj, "material_slots", []):
            if slot.material is not None and slot.material not in materials:
                materials.append(slot.material)
        return materials
    raise ToolError("Provide material_id or object_id")


def _principled(nodes):
    return next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)


def _enabled_socket(sockets, name, preferred_id=None):
    if preferred_id:
        match = next((s for s in sockets if s.identifier == preferred_id and s.enabled), None)
        if match is not None:
            return match
    match = next((s for s in sockets if s.name == name and s.enabled), None)
    if match is not None:
        return match
    return next((s for s in sockets if s.identifier == name or s.name == name), None)


def _srgb_to_linear(arr):
    a = np.asarray(arr, dtype=np.float32)
    return np.where(a <= 0.04045, a / 12.92, np.power(np.maximum((a + 0.055) / 1.055, 0.0), 2.4))


def _linear_to_srgb(arr):
    a = np.asarray(arr, dtype=np.float32)
    return np.where(a <= 0.0031308, a * 12.92, 1.055 * np.power(np.maximum(a, 0.0), 1.0 / 2.4) - 0.055)


def _luma(rgb):
    return 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]


def _read_image_pixels(image, max_sample_pixels, image_cache):
    """Read image pixels once per call with deterministic subsampling and colorspace awareness."""
    if image is None:
        return None
    key = (image.as_pointer(), int(max_sample_pixels))
    if key in image_cache:
        return image_cache[key]

    w = int(image.size[0]) if len(image.size) >= 2 else 0
    h = int(image.size[1]) if len(image.size) >= 2 else 0
    n_floats = len(image.pixels)
    if w <= 0 or h <= 0 or n_floats <= 0:
        info = {"valid": False, "reason": "empty_image", "name": image.name, "size": [w, h]}
        image_cache[key] = info
        return info

    ch = int(image.channels) or max(1, n_floats // (w * h))
    buf = np.empty(n_floats, dtype=np.float32)
    image.pixels.foreach_get(buf)
    full = buf.reshape(-1, ch)
    total = full.shape[0]
    has_non_finite = bool(not np.isfinite(full).all())
    if has_non_finite:
        full = np.nan_to_num(full, nan=0.0, posinf=1.0, neginf=0.0)

    step = max(1, total // int(max_sample_pixels))
    sample = full[::step]
    rgb_raw = sample[:, :3] if ch >= 3 else np.repeat(sample[:, :1], 3, axis=1)

    cs_info = image_colorspace_info(image) or {}
    is_data = bool(cs_info.get("is_data", False))
    is_float = bool(image.is_float)

    # Blender 5.x stores file-encoded [0,1] values in image.pixels for 8/16-bit images,
    # and linear values for float_buffer/EXR images.
    if is_float:
        linear_rgb = rgb_raw
        srgb_01 = _linear_to_srgb(np.clip(rgb_raw, 0.0, 1.0))
    else:
        srgb_01 = np.clip(rgb_raw, 0.0, 1.0)
        linear_rgb = rgb_raw if is_data else _srgb_to_linear(srgb_01)

    grid_2d = None
    if total == w * h:
        grid_full = full.reshape(h, w, ch)
        g_step = max(1, max(h, w) // MAX_GRID_DIM)
        grid_sub = grid_full[::g_step, ::g_step, :3] if ch >= 3 else np.repeat(grid_full[::g_step, ::g_step, :1], 3, axis=2)
        if not is_float and not is_data:
            grid_2d = _srgb_to_linear(np.clip(grid_sub, 0.0, 1.0))
        else:
            grid_2d = grid_sub

    info = {
        "valid": True,
        "name": image.name,
        "size": [w, h],
        "channels": ch,
        "is_float": is_float,
        "is_data": is_data,
        "colorspace": cs_info.get("name"),
        "interop_id": cs_info.get("interop_id"),
        "has_non_finite": has_non_finite,
        "sample_count": int(sample.shape[0]),
        "linear_rgb": linear_rgb.astype(np.float32),
        "srgb_01": srgb_01.astype(np.float32),
        "grid_2d": grid_2d.astype(np.float32) if grid_2d is not None else None,
        "full_raw": full if total <= 4_194_304 else None,
    }
    image_cache[key] = info
    return info


def _socket_scalar_default(socket):
    val = getattr(socket, "default_value", 0.0)
    if isinstance(val, (int, float, bool)):
        return np.array([float(val)], dtype=np.float32)
    try:
        items = [float(x) for x in val]
        if len(items) >= 3:
            return np.array(items[:3], dtype=np.float32).reshape(1, 3)
        if items:
            return np.array([items[0]], dtype=np.float32)
    except Exception:
        pass
    return np.array([0.0], dtype=np.float32)


def _to_rgb(arr):
    a = np.asarray(arr, dtype=np.float32)
    if a.ndim == 1:
        return np.repeat(a[:, None], 3, axis=1)
    if a.shape[1] == 1:
        return np.repeat(a, 3, axis=1)
    return a[:, :3]


def _to_scalar(arr):
    a = np.asarray(arr, dtype=np.float32)
    if a.ndim == 1:
        return a
    if a.shape[1] == 1:
        return a[:, 0]
    return _luma(a[:, :3])


def _align(a, b, sa="image", sb="image"):
    na = a.shape[0]
    nb = b.shape[0]
    if na == nb:
        return a, b
    if na == 1:
        return np.broadcast_to(a, (nb,) + a.shape[1:]).copy(), b
    if nb == 1:
        return a, np.broadcast_to(b, (na,) + b.shape[1:]).copy()
    if sa == "procedural" and na < nb:
        return a[np.arange(nb) % na], b
    if sb == "procedural" and nb < na:
        return a, b[np.arange(na) % nb]
    n = min(na, nb)
    return a[:n], b[:n]


def _eval_color_ramp(node, fac):
    fac = np.clip(_to_scalar(fac), 0.0, 1.0)
    elems = sorted(node.color_ramp.elements, key=lambda e: float(e.position))
    if not elems:
        return np.zeros((fac.shape[0], 3), dtype=np.float32)
    pos = np.array([float(e.position) for e in elems], dtype=np.float32)
    cols = np.array([[float(c) for c in e.color[:3]] for e in elems], dtype=np.float32)
    if node.color_ramp.interpolation == "CONSTANT":
        idx = np.searchsorted(pos, fac, side="right") - 1
        idx = np.clip(idx, 0, len(elems) - 1)
        return cols[idx]
    out = np.empty((fac.shape[0], 3), dtype=np.float32)
    for k in range(3):
        out[:, k] = np.interp(fac, pos, cols[:, k])
    return out


def _eval_mix_op(blend_type, fac, a, b, clamp_factor=True, clamp_result=False):
    if clamp_factor:
        fac = np.clip(fac, 0.0, 1.0)
    if blend_type == "MIX":
        res = (1.0 - fac) * a + fac * b
    elif blend_type == "ADD":
        res = a + fac * b
    elif blend_type == "SUBTRACT":
        res = a - fac * b
    elif blend_type == "MULTIPLY":
        res = (1.0 - fac) * a + fac * (a * b)
    elif blend_type == "SCREEN":
        res = (1.0 - fac) * a + fac * (1.0 - (1.0 - a) * (1.0 - b))
    elif blend_type == "DARKEN":
        res = (1.0 - fac) * a + fac * np.minimum(a, b)
    elif blend_type == "LIGHTEN":
        res = (1.0 - fac) * a + fac * np.maximum(a, b)
    elif blend_type == "OVERLAY":
        # Blender RGBA overlay in linear [0,1] range
        overlay = np.where(a < 0.5, 2.0 * a * b, 1.0 - 2.0 * (1.0 - a) * (1.0 - b))
        res = (1.0 - fac) * a + fac * overlay
    else:
        return None
    if clamp_result:
        res = np.clip(res, 0.0, 1.0)
    return res


class _ShaderEvaluator:
    """Read-only vectorized NumPy evaluator for Principled BSDF input graphs."""

    def __init__(self, max_sample_pixels):
        self.max_sample_pixels = int(max_sample_pixels)
        self.image_cache = {}
        self.unsupported = set()
        self.texture_sources = []
        self.grid_2d = None
        self._noise_pts = None

    def _get_noise_points(self, count):
        if self._noise_pts is None or len(self._noise_pts) < count:
            rng = np.random.default_rng(1337)
            self._noise_pts = rng.uniform(-0.5, 0.5, size=(max(count, MAX_NOISE_EVAL), 3)).astype(np.float32)
        return self._noise_pts[:count]

    def eval_socket(self, socket, group_stack=(), depth=0):
        if depth > MAX_GRAPH_DEPTH:
            self.unsupported.add("MAX_DEPTH")
            return _socket_scalar_default(socket), "partial"
        if not socket.is_linked or not socket.links:
            return _socket_scalar_default(socket), "constant"
        link = socket.links[0]
        return self._eval_node_output(link.from_node, link.from_socket, group_stack, depth + 1)

    def _eval_input(self, node, names, group_stack, depth, preferred_id=None):
        sock = None
        for name in (names if isinstance(names, (tuple, list)) else (names,)):
            sock = _enabled_socket(node.inputs, name, preferred_id=preferred_id)
            if sock is not None:
                break
        if sock is None:
            return np.array([0.0], dtype=np.float32), "constant"
        return self.eval_socket(sock, group_stack, depth)

    def _eval_node_output(self, node, out_socket, group_stack, depth):
        ntype = node.type
        if ntype == "REROUTE":
            return self.eval_socket(node.inputs[0], group_stack, depth)

        if ntype == "GROUP_INPUT":
            if not group_stack:
                return np.array([0.0], dtype=np.float32), "constant"
            parent_group, parent_stack = group_stack[-1]
            ext_sock = _enabled_socket(parent_group.inputs, out_socket.name, preferred_id=out_socket.identifier)
            if ext_sock is None:
                return _socket_scalar_default(out_socket), "constant"
            return self.eval_socket(ext_sock, parent_stack, depth)

        if ntype == "GROUP":
            nt = getattr(node, "node_tree", None)
            if nt is None:
                self.unsupported.add("GROUP_MISSING_TREE")
                return _socket_scalar_default(out_socket), "partial"
            g_out = next((n for n in nt.nodes if n.type == "GROUP_OUTPUT" and getattr(n, "is_active_output", True)), None)
            if g_out is None:
                g_out = next((n for n in nt.nodes if n.type == "GROUP_OUTPUT"), None)
            if g_out is None:
                self.unsupported.add("GROUP_NO_OUTPUT")
                return _socket_scalar_default(out_socket), "partial"
            in_sock = _enabled_socket(g_out.inputs, out_socket.name, preferred_id=out_socket.identifier)
            if in_sock is None:
                return _socket_scalar_default(out_socket), "partial"
            new_stack = group_stack + ((node, group_stack),)
            return self.eval_socket(in_sock, new_stack, depth)

        if ntype == "TEX_IMAGE":
            info = _read_image_pixels(node.image, self.max_sample_pixels, self.image_cache)
            if info is None or not info.get("valid"):
                self.unsupported.add("TEX_IMAGE_EMPTY")
                return np.array([[0.0, 0.0, 0.0]], dtype=np.float32), "empty_image"
            self.texture_sources.append((node, info))
            if info.get("grid_2d") is not None and self.grid_2d is None:
                self.grid_2d = info["grid_2d"]
            if out_socket.name == "Alpha":
                return np.ones(info["sample_count"], dtype=np.float32), "image"
            return info["linear_rgb"], "image"

        if ntype == "VALTORGB":
            fac, src = self.eval_socket(node.inputs[0], group_stack, depth)
            return _eval_color_ramp(node, fac), src

        if ntype == "TEX_NOISE":
            scale_v, _ = self._eval_input(node, "Scale", group_stack, depth)
            detail_v, _ = self._eval_input(node, "Detail", group_stack, depth)
            rough_v, _ = self._eval_input(node, "Roughness", group_stack, depth)
            lac_v, _ = self._eval_input(node, "Lacunarity", group_stack, depth)
            scale = max(0.01, float(np.mean(scale_v)))
            octaves = max(1, min(16, int(round(float(np.mean(detail_v)))) + 1))
            lac = max(1.01, float(np.mean(lac_v)) or 2.0)
            rough = max(1e-4, min(0.9999, float(np.mean(rough_v))))
            h_exp = max(0.01, -math.log(rough, lac))
            pts = self._get_noise_points(MAX_NOISE_EVAL)
            vals = np.fromiter(
                (0.5 + 0.5 * noise.fractal(Vector(p) * scale, h_exp, lac, octaves) for p in pts),
                dtype=np.float32,
                count=len(pts),
            )
            vals = np.clip(vals, 0.0, 1.0)
            if out_socket.name == "Color":
                c2 = np.roll(vals, 137)
                c3 = np.roll(vals, 271)
                return np.stack([vals, c2, c3], axis=1), "procedural"
            return vals, "procedural"

        if ntype in {"MIX", "MIX_RGB"}:
            if ntype == "MIX" and getattr(node, "data_type", "FLOAT") == "RGBA":
                fac_arr, s_f = self._eval_input(node, ("Factor", "Fac"), group_stack, depth, preferred_id="Factor_Float")
                a_arr, s_a = self._eval_input(node, "A", group_stack, depth, preferred_id="A_Color")
                b_arr, s_b = self._eval_input(node, "B", group_stack, depth, preferred_id="B_Color")
                a_arr, b_arr = _align(_to_rgb(a_arr), _to_rgb(b_arr), s_a, s_b)
                s_ab = "image" if "image" in {s_a, s_b} else ("procedural" if "procedural" in {s_a, s_b} else "constant")
                fac_arr = _to_scalar(fac_arr)[:, None]
                fac_arr, a_arr = _align(fac_arr, a_arr, s_f, s_ab)
                fac_arr, b_arr = _align(fac_arr, b_arr, s_f, s_ab)
            elif ntype == "MIX":
                fac_arr, s_f = self._eval_input(node, ("Factor", "Fac"), group_stack, depth, preferred_id="Factor_Float")
                a_arr, s_a = self._eval_input(node, "A", group_stack, depth, preferred_id="A_Float")
                b_arr, s_b = self._eval_input(node, "B", group_stack, depth, preferred_id="B_Float")
                a_arr, b_arr = _align(_to_scalar(a_arr), _to_scalar(b_arr), s_a, s_b)
                s_ab = "image" if "image" in {s_a, s_b} else ("procedural" if "procedural" in {s_a, s_b} else "constant")
                fac_arr, a_arr = _align(_to_scalar(fac_arr), a_arr, s_f, s_ab)
                fac_arr, b_arr = _align(fac_arr, b_arr, s_f, s_ab)
            else:
                fac_arr, s_f = self.eval_socket(node.inputs[0], group_stack, depth)
                a_arr, s_a = self.eval_socket(node.inputs[1], group_stack, depth)
                b_arr, s_b = self.eval_socket(node.inputs[2], group_stack, depth)
                a_arr, b_arr = _align(_to_rgb(a_arr), _to_rgb(b_arr), s_a, s_b)
                s_ab = "image" if "image" in {s_a, s_b} else ("procedural" if "procedural" in {s_a, s_b} else "constant")
                fac_arr = _to_scalar(fac_arr)[:, None]
                fac_arr, a_arr = _align(fac_arr, a_arr, s_f, s_ab)
                fac_arr, b_arr = _align(fac_arr, b_arr, s_f, s_ab)
            blend = getattr(node, "blend_type", "MIX")
            res = _eval_mix_op(
                blend,
                fac_arr,
                a_arr,
                b_arr,
                clamp_factor=bool(getattr(node, "clamp_factor", True)),
                clamp_result=bool(getattr(node, "clamp_result", False)),
            )
            if res is None:
                self.unsupported.add(f"MIX_{blend}")
                return a_arr, "partial"
            src = "procedural" if "procedural" in {s_f, s_a, s_b} or "image" in {s_f, s_a, s_b} else "constant"
            return res, src

        if ntype in {"SEPARATE_COLOR", "SEPRGB"}:
            col, src = self.eval_socket(node.inputs[0], group_stack, depth)
            rgb = _to_rgb(col)
            idx_map = {"Red": 0, "R": 0, "Green": 1, "G": 1, "Blue": 2, "B": 2}
            ch = idx_map.get(out_socket.name, 0)
            return rgb[:, ch], src

        if ntype in {"COMBINE_COLOR", "COMBRGB"}:
            r, sr = self.eval_socket(node.inputs[0], group_stack, depth)
            g, sg = self.eval_socket(node.inputs[1], group_stack, depth)
            b, sb = self.eval_socket(node.inputs[2], group_stack, depth)
            r, g = _align(_to_scalar(r), _to_scalar(g))
            r, b = _align(r, _to_scalar(b))
            g, _ = _align(g, b)
            src = "procedural" if "procedural" in {sr, sg, sb} or "image" in {sr, sg, sb} else "constant"
            return np.stack([r, g, b], axis=1), src

        if ntype == "RGBTOBW":
            col, src = self.eval_socket(node.inputs[0], group_stack, depth)
            return _luma(_to_rgb(col)), src

        if ntype == "INVERT":
            fac, sf = self.eval_socket(node.inputs[0], group_stack, depth)
            col, sc = self.eval_socket(node.inputs[1], group_stack, depth)
            rgb = _to_rgb(col)
            fac_arr = _to_scalar(fac)[:, None]
            fac_arr, rgb = _align(fac_arr, rgb)
            src = sc if sc != "constant" else sf
            return (1.0 - fac_arr) * rgb + fac_arr * (1.0 - rgb), src

        if ntype == "CLAMP":
            val, src = self.eval_socket(node.inputs[0], group_stack, depth)
            lo, _ = self.eval_socket(node.inputs[1], group_stack, depth)
            hi, _ = self.eval_socket(node.inputs[2], group_stack, depth)
            v = _to_scalar(val)
            lo_s = _to_scalar(lo)
            hi_s = _to_scalar(hi)
            v, lo_s = _align(v, lo_s)
            v, hi_s = _align(v, hi_s)
            return np.clip(v, np.minimum(lo_s, hi_s), np.maximum(lo_s, hi_s)), src

        if ntype == "MAP_RANGE":
            val, src = self._eval_input(node, "Value", group_stack, depth)
            fmin, _ = self._eval_input(node, "From Min", group_stack, depth, preferred_id="From Min")
            fmax, _ = self._eval_input(node, "From Max", group_stack, depth, preferred_id="From Max")
            tmin, _ = self._eval_input(node, "To Min", group_stack, depth, preferred_id="To Min")
            tmax, _ = self._eval_input(node, "To Max", group_stack, depth, preferred_id="To Max")
            v = _to_scalar(val)
            f0 = float(np.mean(_to_scalar(fmin)))
            f1 = float(np.mean(_to_scalar(fmax)))
            t0 = float(np.mean(_to_scalar(tmin)))
            t1 = float(np.mean(_to_scalar(tmax)))
            denom = f1 - f0
            t = np.zeros_like(v) if abs(denom) < 1e-12 else (v - f0) / denom
            if getattr(node, "clamp", True):
                t = np.clip(t, 0.0, 1.0)
            return t0 + t * (t1 - t0), src

        if ntype == "MATH":
            v0, s0 = self.eval_socket(node.inputs[0], group_stack, depth)
            v1, s1 = self.eval_socket(node.inputs[1], group_stack, depth)
            a, b = _align(_to_scalar(v0), _to_scalar(v1))
            op = getattr(node, "operation", "ADD")
            ops = {
                "ADD": lambda x, y: x + y,
                "SUBTRACT": lambda x, y: x - y,
                "MULTIPLY": lambda x, y: x * y,
                "DIVIDE": lambda x, y: np.where(np.abs(y) > 1e-12, x / np.where(np.abs(y) > 1e-12, y, 1.0), 0.0),
                "MINIMUM": np.minimum,
                "MAXIMUM": np.maximum,
                "POWER": lambda x, y: np.power(np.maximum(x, 0.0), y),
                "LESS_THAN": lambda x, y: (x < y).astype(np.float32),
                "GREATER_THAN": lambda x, y: (x > y).astype(np.float32),
                "ABSOLUTE": lambda x, _: np.abs(x),
                "SQRT": lambda x, _: np.sqrt(np.maximum(x, 0.0)),
            }
            fn = ops.get(op)
            if fn is None:
                self.unsupported.add(f"MATH_{op}")
                return a, "partial"
            res = fn(a, b)
            if getattr(node, "use_clamp", False):
                res = np.clip(res, 0.0, 1.0)
            src = "procedural" if "procedural" in {s0, s1} or "image" in {s0, s1} else "constant"
            return res, src

        if ntype == "BRIGHTCONTRAST":
            col, src = self.eval_socket(node.inputs[0], group_stack, depth)
            br, _ = self.eval_socket(node.inputs[1], group_stack, depth)
            ct, _ = self.eval_socket(node.inputs[2], group_stack, depth)
            rgb = _to_rgb(col)
            b_val = float(np.mean(_to_scalar(br)))
            c_val = float(np.mean(_to_scalar(ct)))
            return np.clip((rgb - 0.5) * (1.0 + c_val) + 0.5 + b_val, 0.0, 1.0), src

        if ntype == "GAMMA":
            col, src = self.eval_socket(node.inputs[0], group_stack, depth)
            gm, _ = self.eval_socket(node.inputs[1], group_stack, depth)
            g_val = max(1e-4, float(np.mean(_to_scalar(gm))))
            return np.power(np.maximum(_to_rgb(col), 0.0), g_val), src

        if ntype == "HUE_SAT":
            sat, _ = self._eval_input(node, "Saturation", group_stack, depth)
            val, _ = self._eval_input(node, "Value", group_stack, depth)
            fac, _ = self._eval_input(node, ("Factor", "Fac"), group_stack, depth)
            col, src = self._eval_input(node, "Color", group_stack, depth)
            rgb = _to_rgb(col)
            s_v = float(np.mean(_to_scalar(sat)))
            v_v = float(np.mean(_to_scalar(val)))
            f_v = float(np.clip(np.mean(_to_scalar(fac)), 0.0, 1.0))
            lum = _luma(rgb)[:, None]
            adj = np.clip((lum + s_v * (rgb - lum)) * v_v, 0.0, 1.0)
            return (1.0 - f_v) * rgb + f_v * adj, src

        self.unsupported.add(ntype)
        return _socket_scalar_default(out_socket), "partial"


def _dilate3x3(mask):
    h, w = mask.shape
    padded = np.pad(mask, ((1, 1), (1, 1)), mode="constant", constant_values=False)
    out = np.zeros((h, w), dtype=bool)
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            out |= padded[dy:dy + h, dx:dx + w]
    return out


def _entropy_bits(values):
    clipped = np.clip(np.asarray(values, dtype=np.float32), 0.0, 1.0)
    if clipped.size == 0:
        return 0.0
    hist, _ = np.histogram(clipped, bins=32, range=(0.0, 1.0))
    total = hist.sum()
    if total == 0:
        return 0.0
    probs = hist[hist > 0] / float(total)
    return float(-np.sum(probs * np.log2(probs)))


def _check_baked_lighting(obj, image_info, min_luma_std):
    if obj is None or obj.type != "MESH" or image_info is None or not image_info.get("valid"):
        return {"checked": False, "reason": "no_mesh_or_image"}
    full = image_info.get("full_raw")
    if full is None:
        return {"checked": False, "reason": "image_too_large_for_baked_light_probe"}
    w, h = image_info["size"]
    ch = image_info["channels"]
    if full.shape[0] != w * h:
        return {"checked": False, "reason": "non_matching_pixel_buffer"}

    depsgraph = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        uv_layer = me.uv_layers.active
        n_loops = len(me.loops)
        n_verts = len(me.vertices)
        if uv_layer is None or n_loops == 0 or n_verts == 0:
            return {"checked": False, "reason": "no_uv_or_loops"}
        uvs = np.empty(n_loops * 2, dtype=np.float32)
        uv_layer.data.foreach_get("uv", uvs)
        uvs = uvs.reshape(-1, 2)
        v_idx = np.empty(n_loops, dtype=np.int32)
        me.loops.foreach_get("vertex_index", v_idx)
        v_no = np.empty(n_verts * 3, dtype=np.float32)
        me.vertices.foreach_get("normal", v_no)
        v_no = v_no.reshape(-1, 3)
    finally:
        ev.to_mesh_clear()

    mw = np.array(obj.matrix_world, dtype=np.float32)[:3, :3]
    try:
        nm = np.linalg.inv(mw).T
    except np.linalg.LinAlgError:
        nm = np.eye(3, dtype=np.float32)
    world_no = v_no[v_idx] @ nm.T
    norms = np.linalg.norm(world_no, axis=1, keepdims=True)
    world_no = world_no / np.maximum(norms, 1e-8)

    step = max(1, len(uvs) // MAX_LOOP_SAMPLE)
    uvs = uvs[::step]
    world_no = world_no[::step]
    if len(uvs) < 64:
        return {"checked": False, "reason": "too_few_samples"}
    unique_normals = len(np.unique(np.round(world_no, 2), axis=0))
    if unique_normals < 24:
        return {"checked": False, "reason": "too_few_unique_normals", "unique_normals": int(unique_normals)}

    u = np.mod(uvs[:, 0], 1.0)
    v = np.mod(uvs[:, 1], 1.0)
    cols = np.clip((u * w).astype(np.int32), 0, w - 1)
    rows = np.clip((v * h).astype(np.int32), 0, h - 1)
    sampled = full.reshape(h, w, ch)[rows, cols]
    rgb = sampled[:, :3] if ch >= 3 else np.repeat(sampled[:, :1], 3, axis=1)
    if image_info.get("is_float"):
        srgb_01 = _linear_to_srgb(np.clip(rgb, 0.0, 1.0))
    else:
        srgb_01 = np.clip(rgb, 0.0, 1.0)
    luma = _luma(srgb_01)
    luma_std = float(np.std(luma))
    if luma_std < min_luma_std:
        return {"checked": True, "correlation_r": 0.0, "luma_std": round(luma_std, 5), "reason": "low_luma_variance"}

    n_c = world_no - world_no.mean(axis=0, keepdims=True)
    _, singular, _ = np.linalg.svd(n_c, full_matrices=False)
    if np.sum(singular > 1e-2) < 2:
        return {"checked": False, "reason": "planar_normals"}

    y_c = luma - luma.mean()
    beta, _, _, _ = np.linalg.lstsq(n_c, y_c, rcond=None)
    y_hat = n_c @ beta
    denom = float(np.linalg.norm(y_c) * np.linalg.norm(y_hat))
    r_linear = float(np.clip(np.dot(y_c, y_hat) / denom, 0.0, 1.0)) if denom > 1e-12 else 0.0

    r_lambert = 0.0
    b_norm = float(np.linalg.norm(beta))
    light_dir = None
    if b_norm > 1e-8:
        unit_l = beta / b_norm
        light_dir = [round(float(x), 4) for x in unit_l]
        lam = np.maximum(0.0, world_no @ unit_l)
        lam_c = lam - lam.mean()
        denom_l = float(np.linalg.norm(y_c) * np.linalg.norm(lam_c))
        if denom_l > 1e-12:
            r_lambert = float(np.clip(np.dot(y_c, lam_c) / denom_l, 0.0, 1.0))

    r_val = max(r_linear, r_lambert)
    return {
        "checked": True,
        "samples": int(len(luma)),
        "luma_std": round(luma_std, 5),
        "correlation_r": round(r_val, 4),
        "estimated_light_dir": light_dir,
    }


def _check_normal_chain(material, bsdf, profile, image_cache):
    norm_sock = bsdf.inputs.get("Normal")
    if norm_sock is None or not norm_sock.is_linked:
        return {
            "verdict": "pass",
            "mode": "fwn_or_procedural",
            "normal_maps": [],
            "bumps": [],
            "bevels": [],
            "direct_image_link": False,
        }

    normal_maps = []
    bumps = []
    bevels = []
    direct_image = False
    issues = []

    stack = [(norm_sock.links[0].from_node, True, ())]
    seen = set()
    while stack:
        node, direct_to_normal, gstack = stack.pop()
        visit_key = (node.as_pointer(), direct_to_normal)
        if visit_key in seen:
            continue
        seen.add(visit_key)
        nt = node.type

        if nt == "REROUTE":
            if node.inputs and node.inputs[0].is_linked:
                stack.append((node.inputs[0].links[0].from_node, direct_to_normal, gstack))
            continue

        if nt == "GROUP":
            tree = getattr(node, "node_tree", None)
            if tree is not None:
                g_out = next((n for n in tree.nodes if n.type == "GROUP_OUTPUT" and getattr(n, "is_active_output", True)), None)
                if g_out is None:
                    g_out = next((n for n in tree.nodes if n.type == "GROUP_OUTPUT"), None)
                if g_out is not None:
                    s = _enabled_socket(g_out.inputs, "Normal")
                    if s is not None and s.is_linked:
                        stack.append((s.links[0].from_node, direct_to_normal, gstack + (node,)))
            continue

        if nt == "GROUP_INPUT" and gstack:
            parent = gstack[-1]
            s = _enabled_socket(parent.inputs, "Normal")
            if s is not None and s.is_linked:
                stack.append((s.links[0].from_node, direct_to_normal, gstack[:-1]))
            continue

        if nt == "TEX_IMAGE" and direct_to_normal:
            direct_image = True
            issues.append("direct_normal_link")
            continue

        if nt == "NORMAL_MAP":
            strength = float(node.inputs["Strength"].default_value) if "Strength" in node.inputs else 1.0
            normal_maps.append({
                "node": node.name,
                "strength": round(strength, 4),
                "space": getattr(node, "space", None),
                "uv_map": getattr(node, "uv_map", "") or None,
                "image": node.inputs["Color"].links[0].from_node.image.name
                if "Color" in node.inputs and node.inputs["Color"].is_linked and node.inputs["Color"].links[0].from_node.type == "TEX_IMAGE" and node.inputs["Color"].links[0].from_node.image
                else None,
            })
            continue

        if nt == "BUMP":
            strength = float(node.inputs["Strength"].default_value) if "Strength" in node.inputs else 1.0
            distance = float(node.inputs["Distance"].default_value) if "Distance" in node.inputs else 1.0
            bumps.append({"node": node.name, "strength": round(strength, 4), "distance": round(distance, 5)})
            if "Normal" in node.inputs and node.inputs["Normal"].is_linked:
                stack.append((node.inputs["Normal"].links[0].from_node, True, gstack))
            continue

        if nt == "BEVEL":
            radius = float(node.inputs["Radius"].default_value) if "Radius" in node.inputs else 0.0
            bevels.append({"node": node.name, "radius": round(radius, 5), "samples": int(getattr(node, "samples", 0))})
            if "Normal" in node.inputs and node.inputs["Normal"].is_linked:
                stack.append((node.inputs["Normal"].links[0].from_node, True, gstack))
            continue

        for sock in node.inputs:
            if sock.is_linked:
                stack.append((sock.links[0].from_node, False, gstack))

    max_strength = max((item["strength"] for item in normal_maps), default=0.0)
    verdict = "pass"
    if direct_image:
        verdict = "fail"
    elif max_strength > profile["normal_strength_warn"]:
        verdict = "warn"
        issues.append("normal_strength_high")

    mode = "normal_map" if normal_maps else ("procedural_bump_bevel" if (bumps or bevels) else "custom_vector")
    return {
        "verdict": verdict,
        "mode": mode,
        "max_strength": round(max_strength, 4) if normal_maps else None,
        "normal_maps": normal_maps,
        "bumps": bumps,
        "bevels": bevels,
        "direct_image_link": direct_image,
        "issues": issues,
    }


def _contract_checks(material, bsdf, obj, max_sample_pixels, image_cache):
    """M-01 checks: colorspace per socket role, missing UV maps, non-finite pixels."""
    colorspace_issues = []
    missing_uv_maps = []
    non_finite_images = []
    available_uvs = {uv.name for uv in obj.data.uv_layers} if (obj is not None and obj.type == "MESH" and obj.data) else None

    seen_images_role = set()
    seen_uvs = set()

    def walk(node, role_kind, via_base_color, gstack, visited):
        vkey = (node.as_pointer(), role_kind, via_base_color)
        if vkey in visited or len(visited) > 400:
            return
        visited.add(vkey)
        nt = node.type

        if nt == "TEX_IMAGE":
            uv_name = getattr(node, "uv_map", "") or None
            if uv_name and available_uvs is not None and uv_name not in available_uvs and uv_name not in seen_uvs:
                seen_uvs.add(uv_name)
                missing_uv_maps.append({"node": node.name, "uv_map": uv_name})
            img = node.image
            if img is not None:
                info = _read_image_pixels(img, max_sample_pixels, image_cache)
                if info and info.get("has_non_finite") and img.name not in non_finite_images:
                    non_finite_images.append(img.name)
                is_data = bool(img.colorspace_settings.is_data)
                if role_kind == "color" and is_data and (img.name, "color_as_data") not in seen_images_role:
                    seen_images_role.add((img.name, "color_as_data"))
                    colorspace_issues.append({"image": img.name, "node": node.name, "code": "color_as_data", "expected_is_data": False, "actual_is_data": True})
                elif role_kind == "data" and not via_base_color and not is_data and (img.name, "data_color_transform") not in seen_images_role:
                    seen_images_role.add((img.name, "data_color_transform"))
                    colorspace_issues.append({"image": img.name, "node": node.name, "code": "data_color_transform", "expected_is_data": True, "actual_is_data": False})
            return

        if nt == "UVMAP":
            uv_name = getattr(node, "uv_map", "") or None
            if uv_name and available_uvs is not None and uv_name not in available_uvs and uv_name not in seen_uvs:
                seen_uvs.add(uv_name)
                missing_uv_maps.append({"node": node.name, "uv_map": uv_name})
            return

        if nt == "NORMAL_MAP":
            uv_name = getattr(node, "uv_map", "") or None
            if uv_name and available_uvs is not None and uv_name not in available_uvs and uv_name not in seen_uvs:
                seen_uvs.add(uv_name)
                missing_uv_maps.append({"node": node.name, "uv_map": uv_name})

        if nt == "GROUP":
            tree = getattr(node, "node_tree", None)
            if tree is not None:
                for g_out in tree.nodes:
                    if g_out.type == "GROUP_OUTPUT":
                        for s in g_out.inputs:
                            if s.is_linked:
                                walk(s.links[0].from_node, role_kind, via_base_color, gstack + (node,), visited)
            return

        if nt == "GROUP_INPUT" and gstack:
            parent = gstack[-1]
            for s in parent.inputs:
                if s.is_linked:
                    is_bc = via_base_color or s.name == "Base Color"
                    walk(s.links[0].from_node, role_kind, is_bc, gstack[:-1], visited)
            return

        for s in node.inputs:
            if s.is_linked:
                walk(s.links[0].from_node, role_kind, via_base_color, gstack, visited)

    visited = set()
    for s in bsdf.inputs:
        if not s.is_linked:
            continue
        if s.name in COLOR_SOCKETS:
            walk(s.links[0].from_node, "color", s.name == "Base Color", (), visited)
        elif s.name in DATA_SOCKETS:
            walk(s.links[0].from_node, "data", False, (), visited)

    verdict = "fail" if (colorspace_issues or missing_uv_maps or non_finite_images) else "pass"
    return {
        "verdict": verdict,
        "colorspace_issues": colorspace_issues,
        "missing_uv_maps": missing_uv_maps,
        "non_finite_images": non_finite_images,
    }


def _mesh_orientation_checks(obj):
    if obj is None or obj.type != "MESH" or not obj.data:
        return {"checked": False}
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        opposite_winding = 0
        for e in bm.edges:
            if len(e.link_faces) == 2:
                f0, f1 = e.link_faces[0], e.link_faces[1]
                l0 = next((l for l in f0.loops if l.edge == e), None)
                l1 = next((l for l in f1.loops if l.edge == e), None)
                if l0 is not None and l1 is not None and l0.vert == l1.vert:
                    opposite_winding += 1

        seen = set()
        inverted_components = 0
        inverted_faces = 0
        total_faces = len(bm.faces)
        for f0 in bm.faces:
            if f0.index in seen:
                continue
            comp = []
            stack = [f0]
            seen.add(f0.index)
            closed = True
            while stack:
                f = stack.pop()
                comp.append(f)
                for e in f.edges:
                    if len(e.link_faces) != 2:
                        closed = False
                        continue
                    for nf in e.link_faces:
                        if nf.index not in seen:
                            seen.add(nf.index)
                            stack.append(nf)
            if closed and comp:
                vol = 0.0
                for f in comp:
                    vs = [v.co for v in f.verts]
                    for idx in range(1, len(vs) - 1):
                        vol += vs[0].dot(vs[idx].cross(vs[idx + 1])) / 6.0
                if vol < -1e-9:
                    inverted_components += 1
                    inverted_faces += len(comp)

        uv_names = [uv.name for uv in obj.data.uv_layers]
        return {
            "checked": True,
            "uv_layers": uv_names,
            "has_uv": bool(uv_names),
            "face_count": total_faces,
            "opposite_winding_edges": opposite_winding,
            "inverted_components": inverted_components,
            "inverted_face_ratio": round(inverted_faces / max(1, total_faces), 5),
        }
    finally:
        bm.free()


def _validate_one_material(material, obj, profile_name, max_sample_pixels, include_mesh_checks):
    profile = PROFILES[profile_name]
    if not getattr(material, "use_nodes", True) or material.node_tree is None:
        return {
            "material": material.name,
            "verdict": "fail",
            "error": "Material does not use shader nodes",
        }
    nodes = material.node_tree.nodes
    bsdf = _principled(nodes)
    if bsdf is None:
        return {
            "material": material.name,
            "verdict": "fail",
            "error": "No Principled BSDF node found",
        }

    # --- 1. Albedo ---
    bc_sock = bsdf.inputs.get("Base Color")
    ev_bc = _ShaderEvaluator(max_sample_pixels)
    bc_val, bc_src = ev_bc.eval_socket(bc_sock)
    primary_bc_img_info = None
    if bc_src == "image" and len(ev_bc.texture_sources) == 1:
        info = ev_bc.texture_sources[0][1]
        if info and info.get("valid"):
            primary_bc_img_info = info
            bc_srgb_01 = info["srgb_01"]
        else:
            bc_srgb_01 = _linear_to_srgb(np.clip(_to_rgb(bc_val), 0.0, 1.0))
    else:
        bc_srgb_01 = _linear_to_srgb(np.clip(_to_rgb(bc_val), 0.0, 1.0))
        if ev_bc.texture_sources and ev_bc.texture_sources[0][1].get("valid"):
            primary_bc_img_info = ev_bc.texture_sources[0][1]

    srgb_255 = np.clip(bc_srgb_01, 0.0, 1.0) * 255.0
    srgb_luma = _luma(srgb_255)
    cmax = np.max(bc_srgb_01, axis=1)
    cmin = np.min(bc_srgb_01, axis=1)
    sat = np.where(cmax > 1e-6, (cmax - cmin) / np.maximum(cmax, 1e-6), 0.0)
    below_ratio = float(np.mean(srgb_luma < profile["albedo_min_srgb"]))
    above_ratio = float(np.mean(srgb_luma > profile["albedo_max_srgb"]))
    out_ratio = below_ratio + above_ratio
    mean_sat = float(np.mean(sat))

    baked_light = {"checked": False, "reason": "skipped"}
    if include_mesh_checks and obj is not None and primary_bc_img_info is not None:
        baked_light = _check_baked_lighting(obj, primary_bc_img_info, profile["baked_light_min_luma_std"])

    albedo_issues = []
    albedo_verdict = "pass"
    if bc_src == "empty_image":
        albedo_verdict = "fail"
        albedo_issues.append("empty_base_color_image")
    if out_ratio > profile["albedo_out_fail"]:
        albedo_verdict = "fail"
        albedo_issues.append("albedo_out_of_srgb_bounds")
    elif out_ratio > profile["albedo_out_warn"]:
        albedo_verdict = _worst_verdict(albedo_verdict, "warn")
        albedo_issues.append("albedo_near_srgb_bounds")
    if mean_sat > profile["albedo_sat_warn"]:
        albedo_verdict = _worst_verdict(albedo_verdict, "warn")
        albedo_issues.append("high_saturation")
    if baked_light.get("checked") and profile["baked_light_warn_r"] is not None:
        r_val = baked_light.get("correlation_r", 0.0)
        if profile["baked_light_fail_r"] is not None and r_val >= profile["baked_light_fail_r"]:
            albedo_verdict = "fail"
            albedo_issues.append("baked_lighting_gradient")
        elif r_val >= profile["baked_light_warn_r"]:
            albedo_verdict = _worst_verdict(albedo_verdict, "warn")
            albedo_issues.append("possible_baked_lighting")

    albedo_report = {
        "verdict": albedo_verdict,
        "source": bc_src,
        "srgb_min": round(float(np.min(srgb_luma)), 2),
        "srgb_max": round(float(np.max(srgb_luma)), 2),
        "srgb_mean": round(float(np.mean(srgb_luma)), 2),
        "below_min_ratio": round(below_ratio, 5),
        "above_max_ratio": round(above_ratio, 5),
        "out_of_range_ratio": round(out_ratio, 5),
        "mean_saturation": round(mean_sat, 4),
        "baked_lighting": baked_light,
        "issues": albedo_issues,
    }

    # --- 2. Roughness ---
    rough_sock = bsdf.inputs.get("Roughness")
    ev_r = _ShaderEvaluator(max_sample_pixels)
    r_raw, r_src = ev_r.eval_socket(rough_sock)
    r_vals = np.clip(_to_scalar(r_raw), 0.0, 1.0)
    r_std = float(np.std(r_vals))
    r_ent = _entropy_bits(r_vals)
    r_below = float(np.mean(r_vals < profile["roughness_min"]))
    r_above = float(np.mean(r_vals > profile["roughness_max"]))
    r_out = r_below + r_above
    is_flat = (r_src == "constant") or (r_std < profile["roughness_min_std"])

    r_issues = []
    r_verdict = "pass"
    if r_src == "empty_image":
        r_verdict = "fail"
        r_issues.append("empty_roughness_image")
    if is_flat:
        r_verdict = _worst_verdict(r_verdict, profile["flat_roughness_verdict"])
        r_issues.append("flat_roughness")
    if r_out > profile["roughness_out_fail"]:
        r_verdict = "fail"
        r_issues.append("roughness_out_of_corridor")
    elif r_out > profile["roughness_out_warn"]:
        r_verdict = _worst_verdict(r_verdict, "warn")
        r_issues.append("roughness_near_corridor_edge")
    if not is_flat and r_ent < profile["roughness_min_entropy"]:
        r_verdict = _worst_verdict(r_verdict, "warn")
        r_issues.append("low_roughness_entropy")

    roughness_report = {
        "verdict": r_verdict,
        "source": r_src,
        "min": round(float(np.min(r_vals)), 5),
        "max": round(float(np.max(r_vals)), 5),
        "mean": round(float(np.mean(r_vals)), 5),
        "std": round(r_std, 5),
        "entropy_bits": round(r_ent, 4),
        "is_flat": bool(is_flat),
        "below_min_ratio": round(r_below, 5),
        "above_max_ratio": round(r_above, 5),
        "out_of_range_ratio": round(r_out, 5),
        "issues": r_issues,
    }

    # --- 3. Metallic ---
    metal_sock = bsdf.inputs.get("Metallic")
    ev_m = _ShaderEvaluator(max_sample_pixels)
    m_raw, m_src = ev_m.eval_socket(metal_sock)
    m_vals = np.clip(_to_scalar(m_raw), 0.0, 1.0)
    m_lo, m_hi = profile["metallic_mid_low"], profile["metallic_mid_high"]
    zero_ratio = float(np.mean(m_vals <= m_lo))
    one_ratio = float(np.mean(m_vals >= m_hi))
    inter_ratio = float(np.mean((m_vals > m_lo) & (m_vals < m_hi)))

    border_inter = 0.0
    non_border_inter = inter_ratio
    if m_src == "image" and ev_m.grid_2d is not None and len(ev_m.texture_sources) == 1:
        g_scalar = _luma(ev_m.grid_2d)
        is_z = g_scalar <= m_lo
        is_o = g_scalar >= m_hi
        is_mid = (~is_z) & (~is_o)
        if is_mid.any() and is_z.any() and is_o.any():
            is_border = is_mid & _dilate3x3(is_z) & _dilate3x3(is_o)
            border_inter = float(np.mean(is_border))
            non_border_inter = float(np.mean(is_mid & (~is_border)))

    m_issues = []
    m_verdict = "pass"
    if m_src == "empty_image":
        m_verdict = "fail"
        m_issues.append("empty_metallic_image")
    if non_border_inter > profile["metallic_mid_fail"]:
        m_verdict = _worst_verdict(m_verdict, profile["mid_metallic_verdict"])
        m_issues.append("non_binary_metallic")
    elif non_border_inter > profile["metallic_mid_warn"]:
        m_verdict = _worst_verdict(m_verdict, "warn")
        m_issues.append("metallic_intermediate_values")

    metallic_report = {
        "verdict": m_verdict,
        "source": m_src,
        "min": round(float(np.min(m_vals)), 5),
        "max": round(float(np.max(m_vals)), 5),
        "mean": round(float(np.mean(m_vals)), 5),
        "zero_ratio": round(zero_ratio, 5),
        "one_ratio": round(one_ratio, 5),
        "intermediate_ratio": round(inter_ratio, 5),
        "border_intermediate_ratio": round(border_inter, 5),
        "non_border_intermediate_ratio": round(non_border_inter, 5),
        "issues": m_issues,
    }

    # --- 4. Normal & Contract checks ---
    normal_report = _check_normal_chain(material, bsdf, profile, ev_m.image_cache)
    contract_report = _contract_checks(material, bsdf, obj, max_sample_pixels, ev_m.image_cache)

    unsupported = sorted(ev_bc.unsupported | ev_r.unsupported | ev_m.unsupported)
    overall = _worst_verdict(
        albedo_report["verdict"],
        roughness_report["verdict"],
        metallic_report["verdict"],
        normal_report["verdict"],
        contract_report["verdict"],
    )
    return {
        "material": material.name,
        "verdict": overall,
        "evaluation_mode": "partial" if unsupported else "exact_graph_eval",
        "unsupported_nodes": unsupported,
        "channels": {
            "albedo": albedo_report,
            "roughness": roughness_report,
            "metallic": metallic_report,
            "normal": normal_report,
        },
        "contract_checks": contract_report,
    }


def pbr_validate(object_id="", material_id="", profile="midpoly_tripo", max_sample_pixels=65536, include_mesh_checks=True):
    request_id = _request()
    if profile not in PROFILES:
        return _error("INVALID_INPUT", f"Unknown profile '{profile}'", {"profile": profile}, request_id)
    try:
        obj = _find_object(object_id) if object_id else None
        if object_id and obj is None:
            return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
        materials = _materials_for(obj, material_id)
    except ToolError as exc:
        return _error("MATERIAL_NOT_FOUND", str(exc), {}, request_id)
    if not materials:
        return _error("MATERIAL_NOT_FOUND", "Target has no assigned materials", {}, request_id)

    reports = [
        _validate_one_material(mat, obj, profile, max_sample_pixels, include_mesh_checks)
        for mat in materials
    ]
    mesh_checks = _mesh_orientation_checks(obj) if include_mesh_checks and obj is not None else {"checked": False}
    overall = _worst_verdict(*(r["verdict"] for r in reports))
    if mesh_checks.get("checked") and (mesh_checks.get("opposite_winding_edges", 0) > 0 or mesh_checks.get("inverted_components", 0) > 0):
        overall = _worst_verdict(overall, "warn")

    data = {
        "object": obj.name if obj else None,
        "profile": profile,
        "verdict": overall,
        "material_count": len(reports),
        "materials": reports,
        "mesh_checks": mesh_checks,
        "read_only": True,
        "undo_pushed": False,
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- T3 rebuild_pbr_from_source


def _is_rebuilt_group(node):
    if node.type != "GROUP":
        return False
    if node.get(GROUP_TAG) is True:
        return True
    if node.name == GROUP_NAME or node.label == GROUP_NAME:
        return True
    nt = getattr(node, "node_tree", None)
    return bool(nt and nt.name.startswith(GROUP_NAME))


def _trace_normal_map_output(socket):
    """Find an upstream NORMAL_MAP node's output socket feeding ``socket`` (excluding BAB_REBUILT_PBR)."""
    seen = set()
    cur = socket
    for _ in range(MAX_GRAPH_DEPTH):
        if cur is None or not cur.is_linked or not cur.links:
            return None, None
        node = cur.links[0].from_node
        if node.as_pointer() in seen or _is_rebuilt_group(node):
            return None, None
        seen.add(node.as_pointer())
        if node.type == "NORMAL_MAP":
            return node, cur.links[0].from_socket
        if node.type == "REROUTE":
            cur = node.inputs[0]
            continue
        if node.type in {"BUMP", "BEVEL"} and "Normal" in node.inputs:
            cur = node.inputs["Normal"]
            continue
        return None, None
    return None, None


def _ensure_group_interface(ng):
    existing_in = {item.name: item for item in ng.interface.items_tree if item.item_type == "SOCKET" and item.in_out == "INPUT"}
    existing_out = {item.name: item for item in ng.interface.items_tree if item.item_type == "SOCKET" and item.in_out == "OUTPUT"}
    if "Base Color" not in existing_in:
        ng.interface.new_socket(name="Base Color", in_out="INPUT", socket_type="NodeSocketColor")
    if "Normal" not in existing_in:
        ng.interface.new_socket(name="Normal", in_out="INPUT", socket_type="NodeSocketVector")
    if "Roughness" not in existing_out:
        ng.interface.new_socket(name="Roughness", in_out="OUTPUT", socket_type="NodeSocketFloat")
    if "Metallic" not in existing_out:
        ng.interface.new_socket(name="Metallic", in_out="OUTPUT", socket_type="NodeSocketFloat")
    if "Normal" not in existing_out:
        ng.interface.new_socket(name="Normal", in_out="OUTPUT", socket_type="NodeSocketVector")


def _get_or_new(nodes, name, node_type, location):
    node = nodes.get(name)
    if node is not None and node.bl_idname == node_type:
        return node
    node = nodes.new(node_type)
    node.name = name
    node.location = location
    return node


def _ensure_link(links, from_sock, to_sock):
    for link in list(to_sock.links):
        if link.from_socket == from_sock:
            return
        links.remove(link)
    links.new(from_sock, to_sock)


def _populate_group_tree(ng, params, has_external_normal):
    _ensure_group_interface(ng)
    nodes = ng.nodes
    links = ng.links

    g_in = _get_or_new(nodes, "group_input", "NodeGroupInput", (-900, 0))
    g_out = _get_or_new(nodes, "group_output", "NodeGroupOutput", (400, 0))

    ramp_rough = _get_or_new(nodes, "ramp_rough", "ShaderNodeValToRGB", (-520, 120))
    ramp_rough.color_ramp.interpolation = "LINEAR"
    while len(ramp_rough.color_ramp.elements) > 2:
        ramp_rough.color_ramp.elements.remove(ramp_rough.color_ramp.elements[-1])
    while len(ramp_rough.color_ramp.elements) < 2:
        ramp_rough.color_ramp.elements.new(1.0)
    e0, e1 = ramp_rough.color_ramp.elements[0], ramp_rough.color_ramp.elements[1]
    e0.position = float(params["rough_low_pos"])
    e0.color = (params["rough_max"], params["rough_max"], params["rough_max"], 1.0)
    e1.position = float(params["rough_high_pos"])
    e1.color = (params["rough_min"], params["rough_min"], params["rough_min"], 1.0)

    tex_coord = _get_or_new(nodes, "tex_coord", "ShaderNodeTexCoord", (-900, -240))
    noise_node = _get_or_new(nodes, "noise", "ShaderNodeTexNoise", (-680, -240))
    noise_node.inputs["Scale"].default_value = float(params["noise_scale"])
    noise_node.inputs["Detail"].default_value = float(params["noise_detail"])
    noise_node.inputs["Roughness"].default_value = float(params["noise_roughness"])

    mix_rough = _get_or_new(nodes, "mix_rough", "ShaderNodeMix", (-220, 60))
    mix_rough.data_type = "RGBA"
    mix_rough.blend_type = "OVERLAY"
    mix_rough.clamp_factor = True
    mix_rough.clamp_result = True
    fac_sock = _enabled_socket(mix_rough.inputs, "Factor", preferred_id="Factor_Float")
    a_sock = _enabled_socket(mix_rough.inputs, "A", preferred_id="A_Color")
    b_sock = _enabled_socket(mix_rough.inputs, "B", preferred_id="B_Color")
    res_sock = _enabled_socket(mix_rough.outputs, "Result", preferred_id="Result_Color")
    fac_sock.default_value = float(params["noise_mix"])

    sep_rough = _get_or_new(nodes, "sep_rough", "ShaderNodeSeparateColor", (40, 60))

    ramp_metal = _get_or_new(nodes, "ramp_metal", "ShaderNodeValToRGB", (-520, 340))
    ramp_metal.color_ramp.interpolation = "CONSTANT"
    while len(ramp_metal.color_ramp.elements) > 2:
        ramp_metal.color_ramp.elements.remove(ramp_metal.color_ramp.elements[-1])
    while len(ramp_metal.color_ramp.elements) < 2:
        ramp_metal.color_ramp.elements.new(1.0)
    m0, m1 = ramp_metal.color_ramp.elements[0], ramp_metal.color_ramp.elements[1]
    m0.position = 0.0
    m0.color = (0.0, 0.0, 0.0, 1.0)
    m1.position = float(params["metal_threshold"])
    m1.color = (1.0, 1.0, 1.0, 1.0)

    sep_metal = _get_or_new(nodes, "sep_metal", "ShaderNodeSeparateColor", (-220, 340))

    bevel = _get_or_new(nodes, "bevel", "ShaderNodeBevel", (-220, -280))
    bevel.samples = int(params["bevel_samples"])
    bevel.inputs["Radius"].default_value = float(params["bevel_radius"])

    bump = _get_or_new(nodes, "bump", "ShaderNodeBump", (40, -220))
    bump.inputs["Strength"].default_value = float(params["bump_strength"])
    bump.inputs["Distance"].default_value = float(params["bump_distance"])

    bc_in = _enabled_socket(g_in.outputs, "Base Color")
    norm_in = _enabled_socket(g_in.outputs, "Normal")
    rough_out = _enabled_socket(g_out.inputs, "Roughness")
    metal_out = _enabled_socket(g_out.inputs, "Metallic")
    norm_out = _enabled_socket(g_out.inputs, "Normal")

    _ensure_link(links, bc_in, _enabled_socket(ramp_rough.inputs, "Factor", preferred_id="Fac"))
    _ensure_link(links, tex_coord.outputs["Object"], noise_node.inputs["Vector"])
    _ensure_link(links, ramp_rough.outputs["Color"], a_sock)
    _ensure_link(links, _enabled_socket(noise_node.outputs, "Factor", preferred_id="Fac"), b_sock)
    _ensure_link(links, res_sock, sep_rough.inputs["Color"])
    _ensure_link(links, sep_rough.outputs["Red"], rough_out)

    _ensure_link(links, bc_in, _enabled_socket(ramp_metal.inputs, "Factor", preferred_id="Fac"))
    _ensure_link(links, ramp_metal.outputs["Color"], sep_metal.inputs["Color"])
    _ensure_link(links, sep_metal.outputs["Red"], metal_out)

    # Critical: only wire group Normal input into Bevel when an external Normal Map drives it;
    # otherwise an unlinked Vector group input evaluates to (0,0,0) and flattens shading normals.
    bevel_norm_in = bevel.inputs["Normal"]
    if has_external_normal and norm_in is not None:
        _ensure_link(links, norm_in, bevel_norm_in)
    else:
        for link in list(bevel_norm_in.links):
            links.remove(link)

    _ensure_link(links, _enabled_socket(noise_node.outputs, "Factor", preferred_id="Fac"), bump.inputs["Height"])
    _ensure_link(links, bevel.outputs["Normal"], bump.inputs["Normal"])
    _ensure_link(links, bump.outputs["Normal"], norm_out)


def _rebuild_single_material(material, params, dry_run):
    if getattr(material, "node_tree", None) is None:
        if hasattr(material, "use_nodes") and not material.use_nodes:
            return {"material": material.name, "status": "skipped", "reason": "use_nodes_disabled"}
        return {"material": material.name, "status": "skipped", "reason": "no_node_tree"}

    nodes = material.node_tree.nodes
    links = material.node_tree.links
    bsdf = _principled(nodes)
    if bsdf is None:
        return {"material": material.name, "status": "skipped", "reason": "no_principled_bsdf"}

    bc_in = bsdf.inputs.get("Base Color")
    if bc_in is None or not bc_in.is_linked:
        return {"material": material.name, "status": "skipped", "reason": "no_base_color_link"}
    base_source_socket = bc_in.links[0].from_socket

    existing_groups = [n for n in nodes if _is_rebuilt_group(n)]
    primary_grp = existing_groups[0] if existing_groups else None
    reused_group = primary_grp is not None
    node_count_before = len(nodes)
    group_node_count_before = len(primary_grp.node_tree.nodes) if (primary_grp and primary_grp.node_tree) else 0

    removed_links = []
    for inp_name in ("Roughness", "Metallic"):
        sock = bsdf.inputs.get(inp_name)
        if sock is not None:
            for l in list(sock.links):
                if primary_grp is None or l.from_node != primary_grp:
                    removed_links.append({"input": inp_name, "from_node": l.from_node.name})

    norm_map_node, norm_map_sock = _trace_normal_map_output(bsdf.inputs.get("Normal"))
    if norm_map_node is None and primary_grp is not None:
        grp_norm_in = primary_grp.inputs.get("Normal")
        if grp_norm_in is not None:
            norm_map_node, norm_map_sock = _trace_normal_map_output(grp_norm_in)

    bsdf_norm = bsdf.inputs.get("Normal")
    if bsdf_norm is not None:
        for l in list(bsdf_norm.links):
            if primary_grp is None or l.from_node != primary_grp:
                removed_links.append({"input": "Normal", "from_node": l.from_node.name})

    preserve_norm = bool(params["preserve_normal_map"] and norm_map_sock is not None)
    if dry_run:
        return {
            "material": material.name,
            "status": "dry_run",
            "reused_group": reused_group,
            "would_create_group": not reused_group,
            "node_count_before": node_count_before,
            "group_node_count_before": group_node_count_before,
            "removed_links": removed_links,
            "preserved_normal_map": norm_map_node.name if preserve_norm else None,
            "base_color_untouched": True,
            "uv_untouched": True,
        }

    # Remove links on Roughness, Metallic, and non-group Normal
    for inp_name in ("Roughness", "Metallic"):
        sock = bsdf.inputs.get(inp_name)
        if sock is not None:
            for l in list(sock.links):
                if primary_grp is None or l.from_node != primary_grp:
                    links.remove(l)
    if bsdf_norm is not None:
        for l in list(bsdf_norm.links):
            if primary_grp is None or l.from_node != primary_grp:
                links.remove(l)

    # Deduplicate accidental extra BAB_REBUILT_PBR groups if present
    for extra in existing_groups[1:]:
        nodes.remove(extra)

    if primary_grp is None:
        ng = bpy.data.node_groups.new(GROUP_NAME, "ShaderNodeTree")
        ng[GROUP_TAG] = True
        grp = nodes.new("ShaderNodeGroup")
        grp.node_tree = ng
        grp.location = (bsdf.location.x - 280, bsdf.location.y - 160)
    else:
        grp = primary_grp
        if grp.node_tree is None:
            ng = bpy.data.node_groups.new(GROUP_NAME, "ShaderNodeTree")
            ng[GROUP_TAG] = True
            grp.node_tree = ng
        elif grp.node_tree.users > 1:
            grp.node_tree = grp.node_tree.copy()
        grp.node_tree[GROUP_TAG] = True

    grp.name = GROUP_NAME
    grp.label = GROUP_NAME
    grp[GROUP_TAG] = True

    if preserve_norm and norm_map_node is not None and "Strength" in norm_map_node.inputs:
        cur_s = float(norm_map_node.inputs["Strength"].default_value)
        if cur_s > params["normal_strength_max"]:
            norm_map_node.inputs["Strength"].default_value = float(params["normal_strength_max"])

    _populate_group_tree(grp.node_tree, params, has_external_normal=preserve_norm)

    _ensure_link(links, base_source_socket, _enabled_socket(grp.inputs, "Base Color"))
    if preserve_norm and norm_map_sock is not None:
        _ensure_link(links, norm_map_sock, _enabled_socket(grp.inputs, "Normal"))
    else:
        grp_norm_in = _enabled_socket(grp.inputs, "Normal")
        if grp_norm_in is not None:
            for l in list(grp_norm_in.links):
                links.remove(l)

    _ensure_link(links, _enabled_socket(grp.outputs, "Roughness"), bsdf.inputs["Roughness"])
    _ensure_link(links, _enabled_socket(grp.outputs, "Metallic"), bsdf.inputs["Metallic"])
    _ensure_link(links, _enabled_socket(grp.outputs, "Normal"), bsdf.inputs["Normal"])

    bab_count = sum(1 for n in nodes if _is_rebuilt_group(n))
    return {
        "material": material.name,
        "status": "rebuilt",
        "reused_group": reused_group,
        "bab_rebuilt_pbr_count": bab_count,
        "node_count_before": node_count_before,
        "node_count_after": len(nodes),
        "group_node_count_before": group_node_count_before,
        "group_node_count_after": len(grp.node_tree.nodes),
        "removed_links": removed_links,
        "preserved_normal_map": {
            "node": norm_map_node.name,
            "strength": round(float(norm_map_node.inputs["Strength"].default_value), 4)
            if "Strength" in norm_map_node.inputs else None,
        } if preserve_norm and norm_map_node is not None else None,
        "base_color_untouched": True,
        "uv_untouched": True,
    }


def rebuild_pbr_from_source(
    object_id="",
    material_id="",
    metal_threshold=0.72,
    rough_min=0.22,
    rough_max=0.82,
    rough_low_pos=0.25,
    rough_high_pos=0.78,
    noise_scale=45.0,
    noise_detail=8.0,
    noise_roughness=0.65,
    noise_mix=0.25,
    bump_strength=0.15,
    bump_distance=0.002,
    bevel_radius=0.004,
    bevel_samples=8,
    preserve_normal_map=True,
    normal_strength_max=0.45,
    dry_run=False,
    label="",
):
    request_id = _request()
    if not (float(rough_low_pos) < float(rough_high_pos)):
        return _error(
            "INVALID_INPUT",
            "rough_low_pos must be strictly less than rough_high_pos",
            {"rough_low_pos": rough_low_pos, "rough_high_pos": rough_high_pos},
            request_id,
        )
    if float(rough_min) > float(rough_max):
        return _error(
            "INVALID_INPUT",
            "rough_min must be <= rough_max",
            {"rough_min": rough_min, "rough_max": rough_max},
            request_id,
        )

    try:
        obj = _find_object(object_id) if object_id else None
        if object_id and obj is None:
            return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
        materials = _materials_for(obj, material_id)
    except ToolError as exc:
        return _error("MATERIAL_NOT_FOUND", str(exc), {}, request_id)
    if not materials:
        return _error("MATERIAL_NOT_FOUND", "Target has no assigned materials", {}, request_id)

    params = {
        "metal_threshold": float(metal_threshold),
        "rough_min": float(rough_min),
        "rough_max": float(rough_max),
        "rough_low_pos": float(rough_low_pos),
        "rough_high_pos": float(rough_high_pos),
        "noise_scale": float(noise_scale),
        "noise_detail": float(noise_detail),
        "noise_roughness": float(noise_roughness),
        "noise_mix": float(noise_mix),
        "bump_strength": float(bump_strength),
        "bump_distance": float(bump_distance),
        "bevel_radius": float(bevel_radius),
        "bevel_samples": int(bevel_samples),
        "preserve_normal_map": bool(preserve_normal_map),
        "normal_strength_max": float(normal_strength_max),
    }

    undo_pushed = False
    if not dry_run:
        from .script import _push_undo
        undo_pushed = _push_undo(label or f"Rebuild PBR ({obj.name if obj else materials[0].name})")

    results = [_rebuild_single_material(mat, params, bool(dry_run)) for mat in materials]
    data = {
        "object": obj.name if obj else None,
        "dry_run": bool(dry_run),
        "undo_pushed": bool(undo_pushed),
        "parameters": params,
        "materials": results,
        "base_color_untouched": True,
        "uv_untouched": True,
        "export_note": (
            "BAB_REBUILT_PBR uses procedural ShaderNodeTexNoise, ColorRamp and Bevel nodes for Cycles/lookdev; "
            "bake Roughness, Metallic and Normal maps before exporting to glTF/GLB or Unity (M-07)."
        ),
    }
    return _result(envelope(request_id, "complete", data, []))


# ---------------------------------------------------------------- registry

TOOLS = {
    "pbr_validate": {
        "fn": pbr_validate,
        "description": (
            "Read-only Mid-Poly PBR validator: checks Base Color sRGB bounds [30..230] and baked-lighting normal "
            "correlation, Roughness variation/std/entropy and corridor [0.20..0.85], binary Metallic (border-aware), "
            "Normal chain strength/validity (FWN without Normal Map is pass), M-01 colorspace/UV contract, and mesh "
            "face orientation. No undo steps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"], "default": ""},
                "material_id": {"type": "string", "default": ""},
                "profile": {"type": "string", "enum": ["midpoly_tripo", "relaxed", "stylized"], "default": "midpoly_tripo"},
                "max_sample_pixels": {"type": "integer", "minimum": 256, "maximum": 262144, "default": 65536},
                "include_mesh_checks": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "rebuild_pbr_from_source": {
        "fn": rebuild_pbr_from_source,
        "description": (
            "Salvage a Tripo/AI material without touching Base Color or UVs: strips incoming Roughness/Metallic links, "
            "builds procedural Roughness (ColorRamp + Noise OVERLAY), binary Metallic (CONSTANT ColorRamp), micro-Bump "
            "and Bevel inside an idempotent BAB_REBUILT_PBR node group (optionally preserving/clamping Normal Map). "
            "Procedural outputs require baking before glTF/Unity export."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"], "default": ""},
                "material_id": {"type": "string", "default": ""},
                "metal_threshold": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.72},
                "rough_min": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.22},
                "rough_max": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.82},
                "rough_low_pos": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.25},
                "rough_high_pos": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.78},
                "noise_scale": {"type": "number", "minimum": 0.01, "maximum": 10000.0, "default": 45.0},
                "noise_detail": {"type": "number", "minimum": 0.0, "maximum": 15.0, "default": 8.0},
                "noise_roughness": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.65},
                "noise_mix": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.25},
                "bump_strength": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.15},
                "bump_distance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.002},
                "bevel_radius": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.004},
                "bevel_samples": {"type": "integer", "minimum": 2, "maximum": 16, "default": 8},
                "preserve_normal_map": {"type": "boolean", "default": True},
                "normal_strength_max": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.45},
                "dry_run": {"type": "boolean", "default": False},
                "label": {"type": "string", "default": ""},
            },
            "additionalProperties": False,
        },
        "annotations": WRITE_IDEMPOTENT,
    },
}

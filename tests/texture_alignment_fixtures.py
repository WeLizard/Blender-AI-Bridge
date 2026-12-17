"""Synthetic surfaces with a known form line and a known texture boundary (numpy only).

Every fixture is a grid surface that unrolls flat without stretch, so the distance along the
surface between the form line and the painted boundary is known exactly. `across` runs over
the form line, `along` follows it. Sizes are metres.
"""
from __future__ import annotations

import math

import numpy as np


def _blur(values, sigma):
    radius = max(int(math.ceil(3 * sigma)), 1)
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    for axis in (0, 1):
        padded = np.pad(values, [(radius, radius) if a == axis else (0, 0) for a in (0, 1)], mode="wrap")
        values = np.lib.stride_tricks.sliding_window_view(padded, len(kernel), axis=axis) @ kernel
    return values


def knit(shape, seed, grain=1.6, contrast=0.07):
    """Fine even pattern with no direction."""
    noise = _blur(np.random.default_rng(seed).standard_normal(shape), grain)
    return contrast * noise / noise.std()


def paint(along, across, boundary, style, seed=0, pixel=None):
    """Grey texture: one look where `across < boundary(along)`, another beyond it.

    `along`, `across` are per-pixel surface coordinates in metres. Styles:
      "shade"   - same knit both sides, the far side lighter;
      "rib"     - stripes that run across the form line before the boundary, knit after, far side lighter;
      "pattern" - the same stripes and knit, with equal mean lightness;
      "plain"   - one knit everywhere (no boundary at all);
      "stitch"  - one knit everywhere and a thin dark line on the boundary.
    """
    shape = along.shape
    base = 0.62 + knit(shape, seed)
    if style == "plain":
        value = base
    else:
        edge = boundary(along)
        pixel = pixel or 1e-4
        far = np.clip((across - edge) / pixel + 0.5, 0.0, 1.0)  # one-pixel soft edge
        if style == "shade":
            value = base + 0.07 * far
        elif style == "stitch":
            value = base - 0.22 * np.exp(-0.5 * ((across - edge) / 0.00025) ** 2)
        else:
            stripes = 0.62 + 0.09 * np.cos(2 * math.pi * along / 0.0026) + 0.5 * knit(shape, seed + 1)
            lift = 0.06 if style == "rib" else 0.0
            value = stripes * (1 - far) + (base + lift) * far
    grey = np.clip(value, 0.0, 1.0).astype(np.float32)
    return np.repeat(grey[..., None], 3, axis=2)


def grid_quads(n_along, n_across):
    """Corner indices (a, b, c, d) of every cell of a grid of points, as four arrays."""
    index = np.arange(n_along * n_across).reshape(n_along, n_across)
    return index[:-1, :-1].ravel(), index[1:, :-1].ravel(), index[1:, 1:].ravel(), index[:-1, 1:].ravel()


def grid_surface(points, uv, diagonals="fixed", seed=0):
    """Triangles of a (n_along, n_across) grid of points. Returns co, tri, tri_poly, tri_uv."""
    a, b, c, d = grid_quads(*points.shape[:2])
    if diagonals == "fixed":
        flip = np.zeros(len(a), dtype=bool)
    elif diagonals == "other":
        flip = np.ones(len(a), dtype=bool)
    else:
        flip = np.random.default_rng(seed).random(len(a)) < 0.5
    first = np.where(flip[:, None], np.stack((a, b, d), 1), np.stack((a, b, c), 1))
    second = np.where(flip[:, None], np.stack((b, c, d), 1), np.stack((a, c, d), 1))
    tri = np.concatenate((first, second))
    tri_poly = np.concatenate((np.arange(len(a)), np.arange(len(a))))
    co = points.reshape(-1, 3)
    return co, tri, tri_poly, uv.reshape(-1, 2)[tri]


def profile_surface(profile, along_points, closed_radius=None):
    """Sweep a 2D profile (across, height) straight along a line, or around an axis for a tube.

    For a tube the profile is (axial position, radius) and `along_points` are angles.
    """
    profile = np.asarray(profile, dtype=np.float64)
    step = np.linalg.norm(np.diff(profile, axis=0), axis=1)
    arc = np.concatenate(([0.0], np.cumsum(step)))
    if closed_radius is None:
        points = np.stack(np.broadcast_arrays(along_points[:, None], profile[None, :, 0], profile[None, :, 1]), axis=-1)
    else:
        angle = along_points[:, None]
        radius = profile[None, :, 1]
        points = np.stack(np.broadcast_arrays(profile[None, :, 0], radius * np.cos(angle), radius * np.sin(angle)), axis=-1)
    return points, arc


def _image(resolution, length_along, arc_total, boundary, style, seed):
    width, height = resolution
    u = (np.arange(width) + 0.5) / width
    v = (np.arange(height) + 0.5) / height
    along, across = np.meshgrid(u * length_along, v * arc_total)
    return paint(along, across, boundary, style, seed, pixel=arc_total / height)


def panel(profile, form_arc, offset, style="shade", length=0.12, rows=25, resolution=(1024, 1024), diagonals="fixed", seed=0):
    """Flat-sided panel bent along straight lines. `offset(along)` is boundary minus form line, along the surface."""
    along = np.linspace(0.0, length, rows)
    points, arc = profile_surface(profile, along)
    uv = np.stack(np.broadcast_arrays(along[:, None] / length, arc[None, :] / arc[-1]), axis=-1)
    co, tri, tri_poly, tri_uv = grid_surface(points, uv, diagonals, seed)
    image = _image(resolution, length, arc[-1], lambda a: form_arc + offset(a), style, seed)
    return {"co": co, "tri": tri, "tri_poly": tri_poly, "tri_uv": tri_uv, "image": image,
            "quads": np.stack(grid_quads(*points.shape[:2]), axis=1), "vertex_uv": uv.reshape(-1, 2),
            "truth": lambda p: offset(p[..., 0]), "across_axis": np.array((0.0, 1.0, 0.0)), "form_arc": form_arc, "arc": arc}


def tube(profile, form_arc, offset, style="rib", segments=13, resolution=(2048, 1024), diagonals="fixed", seed=0):
    """Tube around the X axis with radius profile (axial, radius). `offset(angle)` is boundary minus form line."""
    angle = np.linspace(0.0, 2 * math.pi, segments + 1)
    points, arc = profile_surface(profile, angle, closed_radius=True)
    points[-1] = points[0]  # the seam column repeats positions with u = 1, like a cut sleeve
    uv = np.stack(np.broadcast_arrays(angle[:, None] / (2 * math.pi), arc[None, :] / arc[-1]), axis=-1)
    co, tri, tri_poly, tri_uv = grid_surface(points, uv, diagonals, seed)
    radius = float(np.asarray(profile)[0, 1])
    width, height = resolution
    u = (np.arange(width) + 0.5) / width
    v = (np.arange(height) + 0.5) / height
    turn, across = np.meshgrid(u * 2 * math.pi, v * arc[-1])
    image = paint(turn * radius, across, lambda a: form_arc + offset(a / radius), style, seed, pixel=arc[-1] / height)
    return {"co": co, "tri": tri, "tri_poly": tri_poly, "tri_uv": tri_uv, "image": image,
            "quads": np.stack(grid_quads(*points.shape[:2]), axis=1), "vertex_uv": uv.reshape(-1, 2),
            "truth": lambda p: offset(np.mod(np.arctan2(p[..., 2], p[..., 1]), 2 * math.pi)), "across_axis": np.array((1.0, 0.0, 0.0)),
            "form_arc": form_arc, "arc": arc}


def bend_profile(before, after, angle_degrees, steps=1, step_width=0.001, rings_before=4, rings_after=4):
    """Flat run, a bend of `angle_degrees` spread over `steps` creases, flat run. Returns profile and arc of the bend's middle."""
    points = [np.array((x, 0.0)) for x in np.linspace(0.0, before, rings_before + 1)]
    heading = 0.0
    for index in range(steps):
        heading += math.radians(angle_degrees) / steps
        length = step_width if index < steps - 1 else after / rings_after
        points.append(points[-1] + length * np.array((math.cos(heading), -math.sin(heading))))
    for _ in range(rings_after - 1):
        points.append(points[-1] + (after / rings_after) * np.array((math.cos(heading), -math.sin(heading))))
    return np.array(points), before + 0.5 * (steps - 1) * step_width


def cuff_profile(radius=0.018, sleeve_radius=0.024, cuff_length=0.03, bevel=0.005, sleeve_length=0.05):
    """Cuff cylinder, a bevel out to the sleeve, sleeve cylinder. Returns profile and arc of the bevel start."""
    points = [(x, radius) for x in np.linspace(0.0, cuff_length, 4)]
    points.append((cuff_length + bevel, sleeve_radius))
    points += [(cuff_length + bevel + x, sleeve_radius) for x in np.linspace(sleeve_length / 4, sleeve_length, 4)]
    return np.array(points), cuff_length


def wave(amplitude):
    """Offset that goes from 0 to `amplitude` and back once around a tube."""
    return lambda angle: amplitude * 0.5 * (1 - np.cos(angle))


def constant(value):
    return lambda along: value + 0.0 * along


def cases():
    """Named controls: (name, fixture, options, expectation).

    Expectation: None when nothing may be reported, else a dict with the largest allowed
    mean and largest error of the measured offset in metres, and optionally `kind`.
    """
    cuff, cuff_arc = cuff_profile()
    fold, fold_arc = bend_profile(0.04, 0.04, 35.0)
    soft, soft_arc = bend_profile(0.04, 0.04, 40.0, steps=8)
    found = {"mean": 0.0003, "worst": 0.0013}
    yield "cuff, rib ends 0 to 4 mm past the edge", tube(cuff, cuff_arc, wave(0.004), "rib"), {}, found
    yield "cuff, rib ends on the edge", tube(cuff, cuff_arc, wave(0.0), "rib"), {}, found
    yield "cuff, pattern changes without a change of tone", tube(cuff, cuff_arc, wave(0.004), "pattern"), {}, found
    yield "cuff, tone changes without a change of pattern", tube(cuff, cuff_arc, wave(0.004), "shade"), {}, found
    yield "cuff of 48 segments", tube(cuff, cuff_arc, wave(0.004), "rib", segments=48), {}, found
    yield "cuff, one texture everywhere", tube(cuff, cuff_arc, wave(0.0), "plain"), {}, None
    round_tube = np.array([(x, 0.02) for x in np.linspace(0, 0.08, 9)])
    yield "round tube with a painted ring", tube(round_tube, 0.04, wave(0.003), "shade", segments=24), {}, None
    flat = np.array([(x, 0.0) for x in np.linspace(0, 0.08, 9)])
    yield "flat sheet with random diagonals", panel(flat, 0.04, constant(0.002), "shade", diagonals="random"), {}, None
    yield "sharp fold, paint 7.4 mm away", panel(fold, fold_arc, constant(0.0074), "shade"), {}, found
    yield "sharp fold, paint on it", panel(fold, fold_arc, constant(0.0), "shade"), {}, found
    yield "sharp fold, paint crosses it at a slant", panel(fold, fold_arc, lambda along: -0.003 + 0.006 * along / 0.12, "shade"), {}, found
    yield "sharp fold, one texture everywhere", panel(fold, fold_arc, constant(0.0), "plain"), {}, None
    for diagonals in ("fixed", "other", "random"):
        yield f"soft fold of 8 small creases, diagonals {diagonals}", panel(soft, soft_arc, constant(0.003), "shade", diagonals=diagonals), {"feature_width": 0.012}, found
    yield "stitch 2 mm beside a fold", panel(fold, fold_arc, constant(0.002), "stitch"), {}, {"mean": 0.0002, "worst": 0.0006, "kind": "thin_line"}
    yield ("stitch crossing a fold at a slant", panel(fold, fold_arc, lambda along: -0.003 + 0.006 * along / 0.12, "stitch"), {},
           {"mean": 0.0003, "worst": 0.0013, "kind": "thin_line"})

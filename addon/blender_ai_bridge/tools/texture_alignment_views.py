# SPDX-License-Identifier: GPL-3.0-or-later
"""Pictures of a texture-alignment finding: numpy only, no bpy.

Two kinds, both with the form line in yellow and the texture line in red:

- the strip: the surface beside the form line unrolled into a straight band, so the two
  lines can be compared along their whole length at once;
- the surface: a small software render of the mesh with its texture, seen face-on, so the
  same two lines are shown where they lie on the model.

Images are (height, width, 3) uint8 arrays; the caller encodes them.
"""
from __future__ import annotations

import math

import numpy as np

from . import texture_alignment_core as core

FORM_COLOR = (255, 214, 10)
TEXTURE_COLOR = (255, 45, 85)
BACKGROUND = (23, 28, 38)
NO_SURFACE = (60, 64, 72)
MAX_VIEW_TRIANGLES = 80000
DIGITS = {
    "0": "111101101101111", "1": "010110010010111", "2": "111001111100111", "3": "111001111001111", "4": "101101111001001",
    "5": "111100111001111", "6": "111100111101111", "7": "111001001001001", "8": "111101111101111", "9": "111101111001111",
}


def _bytes(colour):
    return np.clip(np.asarray(colour) * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _group_mean(values, group):
    """Mean of consecutive groups, ignoring NaN; NaN where a whole group is NaN."""
    block = values[:(len(values) // group) * group].reshape(-1, group)
    count = (~np.isnan(block)).sum(axis=1)
    return np.where(count > 0, np.nansum(block, axis=1) / np.maximum(count, 1), np.nan)


def _trace(image, heights, colour, half):
    """Draw one height per pixel column as a connected line `2 * half` pixels thick; NaN leaves a gap."""
    top = image.shape[0] - 1
    previous = None
    for x, value in enumerate(heights):
        if np.isnan(value):
            previous = None
            continue
        y = int(round(float(value)))
        low, high = (y, y) if previous is None else (min(previous, y), max(previous, y))
        image[max(low - half, 0):min(high + half, top + 1), x] = colour
        previous = y


def strip_picture(item, max_width=1280, zoom=4):
    """The unrolled strip of a finding with both lines. Returns the image and what one pixel measures.

    Left to right is along the form line. The + side of the form line is at the top.
    """
    strip, track, measure = item["strip"], item["track"], item["measure"]
    rows, columns = strip.tri.shape
    colour = np.where(strip.valid[..., None], strip.rgb, np.asarray(NO_SURFACE) / 255.0)
    form = np.full(rows, np.nan)
    form[measure["rows"]] = core.form_boundary(strip, measure)
    texture = np.full(rows, np.nan)
    texture[track.rows] = track.positions
    group = max(int(math.ceil(rows / max_width)), 1)
    if group > 1:
        colour = colour[:(rows // group) * group].reshape(-1, group, columns, 3).mean(axis=1)
        form, texture = _group_mean(form, group), _group_mean(texture, group)
    stretch = max(min(zoom, max_width // max(len(colour), 1)), 1)
    image = _bytes(np.repeat(np.repeat(colour, stretch, axis=0), zoom, axis=1).transpose(1, 0, 2)[::-1]).copy()
    height = columns * zoom
    _trace(image, np.repeat(height - form * zoom, stretch), FORM_COLOR, 2)
    _trace(image, np.repeat(height - texture * zoom, stretch), TEXTURE_COLOR, 1)
    return image, {"along_per_pixel": float(strip.station_spacing * group / stretch), "across_per_pixel": float(strip.step / zoom),
                   "plus_side": "top", "form_line": "yellow", "texture_line": "red"}


class View:
    """Orthographic camera looking along `direction` at `centre`; `extent` is the width and height it covers."""

    def __init__(self, centre, direction, up, extent, size):
        direction = np.asarray(direction, dtype=np.float64)
        direction = direction / max(float(np.linalg.norm(direction)), 1e-300)
        right = np.cross(direction, np.asarray(up, dtype=np.float64))
        if float(np.linalg.norm(right)) < 1e-6:
            right = np.cross(direction, np.roll(direction, 1) + (1.0, 0.0, 0.0))
        right /= np.linalg.norm(right)
        self.centre, self.direction, self.right, self.up = np.asarray(centre, dtype=np.float64), direction, right, np.cross(right, direction)
        self.size, self.extent, self.scale = int(size), float(extent), size / float(extent)

    def project(self, points):
        local = np.asarray(points, dtype=np.float64) - self.centre
        return np.stack((local @ self.right * self.scale + self.size / 2.0, self.size / 2.0 - local @ self.up * self.scale, local @ self.direction), axis=-1)


def render(view, topology, tri_uv, image, tri_image=None, triangles=None):
    """Texture-coloured, lightly shaded picture of the mesh and its depth buffer."""
    size = view.size
    picked = np.flatnonzero(topology.valid) if triangles is None else np.asarray(triangles, dtype=np.int64)
    corners = view.project(topology.co[topology.tri[picked]])
    low = np.floor(corners[..., :2].min(axis=1)).astype(np.int64)
    high = np.ceil(corners[..., :2].max(axis=1)).astype(np.int64)
    on_screen = (high[:, 0] >= 0) & (high[:, 1] >= 0) & (low[:, 0] < size) & (low[:, 1] < size)
    owner = np.full((size, size), -1, dtype=np.int64)
    depth = np.full((size, size), np.inf)
    weights = np.zeros((size, size, 3))
    for index in np.flatnonzero(on_screen):
        a, b, c = corners[index]
        denominator = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(denominator) < 1e-12:
            continue
        x0, x1 = max(int(low[index, 0]), 0), min(int(high[index, 0]), size - 1)
        y0, y1 = max(int(low[index, 1]), 0), min(int(high[index, 1]), size - 1)
        x, y = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        first = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / denominator
        second = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / denominator
        third = 1.0 - first - second
        z = first * a[2] + second * b[2] + third * c[2]
        window = (slice(y0, y1 + 1), slice(x0, x1 + 1))
        wins = (first >= -1e-6) & (second >= -1e-6) & (third >= -1e-6) & (z < depth[window])
        if not wins.any():
            continue
        depth[window][wins] = z[wins]
        owner[window][wins] = picked[index]
        weights[window][wins] = np.stack((first, second, third), axis=-1)[wins]
    picture = np.empty((size, size, 3), dtype=np.uint8)
    picture[:] = BACKGROUND
    covered = owner >= 0
    tri = owner[covered]
    uv = (tri_uv[tri] * weights[covered][..., None]).sum(axis=1)
    if tri_image is None:
        colour = core.sample_image(image, uv)
    else:
        colour = np.full((len(tri), 3), 0.5)
        for index in np.unique(tri_image[tri]):
            if index >= 0:
                colour[tri_image[tri] == index] = core.sample_image(image[index], uv[tri_image[tri] == index])
    light = -view.direction + 0.5 * view.up - 0.3 * view.right
    light /= np.linalg.norm(light)
    picture[covered] = _bytes(colour * (0.55 + 0.45 * np.abs(topology.normal[tri] @ light))[:, None])
    return picture, depth


def draw_line(picture, depth, view, points, colour, radius, slack):
    """Draw a world-space polyline where the surface does not hide it. Long jumps between points are gaps."""
    points = np.asarray(points, dtype=np.float64)
    if len(points) < 2:
        return
    size = view.size
    step = np.linalg.norm(np.diff(points, axis=0), axis=1)
    usual = float(np.median(step))
    for first, second, length in zip(points[:-1], points[1:], step):
        if length > 6.0 * usual:
            continue
        a, b = view.project(first), view.project(second)
        count = max(int(math.ceil(float(np.linalg.norm((b - a)[:2])))), 1)
        for x, y, z in a + (b - a) * np.linspace(0.0, 1.0, count + 1)[:, None]:
            column, row = int(x), int(y)
            if 0 <= column < size and 0 <= row < size and z <= depth[row, column] + slack:
                picture[max(row - radius, 0):row + radius + 1, max(column - radius, 0):column + radius + 1] = colour


def draw_number(picture, x, y, number, scale=2):
    """Small label: dark box, white digits, its top-left corner at (x, y)."""
    text = str(int(number))
    width, height = (4 * len(text) + 1) * scale, 7 * scale
    size = picture.shape[0]
    x, y = int(min(max(x, 0), size - width)), int(min(max(y, 0), size - height))
    picture[y:y + height, x:x + width] = (0, 0, 0)
    for k, digit in enumerate(text):
        glyph = np.array([int(bit) for bit in DIGITS[digit]], dtype=bool).reshape(5, 3)
        block = np.repeat(np.repeat(glyph, scale, axis=0), scale, axis=1)
        target = picture[y + scale:y + 6 * scale, x + (4 * k + 1) * scale:x + (4 * k + 4) * scale]
        target[block] = (255, 255, 255)


def finding_lines(item):
    """World polylines of the form line and the texture line of a finding, and the row where they are farthest apart."""
    strip, track, measure = item["strip"], item["track"], item["measure"]
    _, form = core.line_points(strip, measure["rows"], core.form_boundary(strip, measure))
    _, texture = core.line_points(strip, track.rows, track.positions)
    focus = int(measure["rows"][int(np.argmax(np.abs(measure["offset"])))])
    return form, texture, focus


def surface_picture(result, item, image, tri_image=None, size=640):
    """Face-on close-up of the place where the two lines of a finding are farthest apart."""
    topology, strip, measure = result["topology"], item["strip"], item["measure"]
    form, texture, focus = finding_lines(item)
    middle = strip.side_samples
    here = strip.point_at(np.array([focus]), np.array([float(middle)]))[0]
    if np.isnan(here).any():
        here = strip.origin[focus]
    faces = strip.tri[focus][strip.valid[focus]]
    normal = topology.normal[faces].mean(axis=0) if len(faces) else np.array((0.0, 0.0, 1.0))
    reach = min(middle - 1, 6)
    across = strip.point[focus, middle + reach] - strip.point[focus, middle - 1 - reach]
    up = strip.plus_direction if np.isnan(across).any() else across
    extent = max(4.0 * strip.half_width, 6.0 * float(np.abs(measure["offset"]).max()))
    view = View(here, -normal, up, extent, size)
    centroid = topology.co[topology.tri].mean(axis=1)
    near = np.flatnonzero(topology.valid & (np.linalg.norm(centroid - here, axis=1) <= extent))
    if len(near) > MAX_VIEW_TRIANGLES:
        return None, None
    picture, depth = render(view, topology, result["tri_uv"], image, tri_image, near)
    slack = 0.02 * extent
    draw_line(picture, depth, view, form, FORM_COLOR, 2, slack)
    draw_line(picture, depth, view, texture, TEXTURE_COLOR, 1, slack)
    return picture, {"centre": [float(v) for v in here], "view_direction": [float(v) for v in view.direction], "view_width": float(extent),
                     "per_pixel": float(extent / size), "form_line": "yellow", "texture_line": "red"}


def overview_picture(result, items, image, tri_image=None, size=512):
    """The whole object from its two broad sides with every listed finding drawn and numbered."""
    topology = result["topology"]
    if int(topology.valid.sum()) > MAX_VIEW_TRIANGLES or not len(topology.co):
        return None, None
    low, high = topology.co.min(axis=0), topology.co.max(axis=0)
    span = high - low
    thin = int(np.argmin(span))
    axis = np.zeros(3)
    axis[thin] = 1.0
    up = np.array((0.0, 0.0, 1.0)) if thin != 2 else np.array((0.0, 1.0, 0.0))
    extent = 1.05 * float(np.delete(span, thin).max())
    lines = [finding_lines(item) for item in items]
    halves, directions = [], []
    for direction in (axis, -axis):
        view = View(0.5 * (low + high), direction, up, extent, size)
        picture, depth = render(view, topology, result["tri_uv"], image, tri_image)
        slack = 0.01 * extent
        for form, texture, _ in lines:
            draw_line(picture, depth, view, form, FORM_COLOR, 1, slack)
            draw_line(picture, depth, view, texture, TEXTURE_COLOR, 1, slack)
        for number, (form, texture, _) in enumerate(lines):
            if not len(texture):
                continue
            x, y, z = view.project(texture[len(texture) // 2])
            if 0 <= int(x) < size and 0 <= int(y) < size and z <= depth[int(y), int(x)] + 4.0 * slack:
                draw_number(picture, x + 4, y - 6, number)
        halves.append(picture)
        directions.append([float(v) for v in direction])
    return np.concatenate(halves, axis=1), {"view_directions": directions, "view_width_each": float(extent), "per_pixel": float(extent / size),
                                            "form_line": "yellow", "texture_line": "red", "labels": "finding id"}

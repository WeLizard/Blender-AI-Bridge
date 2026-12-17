# SPDX-License-Identifier: GPL-3.0-or-later
"""Small raised or sunk parts of a mesh against the patches of paint that belong to them (numpy only).

A generated model has details with real volume (a button, a buckle) and a texture that may
have landed on them askew, or that shows a detail the mesh does not have at all. Both are read
the same way, on the surface itself: a piece of the surface is laid out as a height map over
its own plane, with the Base Color sampled through each triangle's UV into the same pixels.
A relief detail is where the height stands out from the surface around it; a paint detail is
where the colour stands out from the colour around it. Details of the two kinds that lie
together are paired and the distance between their middles is measured. Paint with no relief
under it is listed on its own: a soft patch of the same hue with nothing in the form to cast
it reads as a shadow that was baked into the picture.

Two passes. Charts tile the whole surface and name the candidates: each chart is read at
three scales, and at each a place is compared with the two points on either side of it in
four directions, which leaves out lines, edges and slopes (the centre-against-surround measure
of Lee et al., "Mesh Saliency", 2005, and the scale steps of Zaharescu et al., "MeshDoG", 2009,
taken on height and on colour). Then every candidate gets a chart of its own, square-on and at
full resolution, where it is outlined and measured against the surface without its details.
"""

from __future__ import annotations

import math

import numpy as np

from . import texture_alignment_core as core

OPTIONS = {
    "step": None,           # finest pixel on the surface; default as for lines: max(2 texels, diagonal / 2500)
    "detail_size": None,    # widest detail looked for; default 3 % of the diagonal
    "min_height": None,     # lowest relief counted; default max(half a step, diagonal / 4000)
    "min_delta_e": 4.0,     # weakest paint counted: CIELAB distance from the colour around it
    "max_aspect": 4.0,      # longer shapes are lines, not details
    "tolerance": None,      # paint this close to its relief is in place; default max(1.5 pixels, a tenth of the detail)
    "max_measured": 80,     # candidates that get a chart of their own
}
WIDEST = 24                 # pixels across the widest detail the search charts are drawn for
LEVELS = 3                  # a search chart is read at its own pixel and at 2 and 4 times that
REACH = 4                   # pixels: how far to either side a place is compared with, at every level
SIDES = ((REACH, 0), (0, REACH), (3, 3), (3, -3))  # the four pairs of opposite directions, as (rows, columns)
LARGEST = 10                # pixels across the largest detail one level names; the next level names larger ones
CELL = 192                  # pixels: side of the cube whose faces one chart answers for
MARGIN = 32                 # pixels of surface shown around that cube
FACING = 0.35               # cosine of the steepest surface a chart still reads
MEASURE_PIXELS = 128        # across the chart a detail is measured in
SMALLEST_AREA = 7           # pixels
SMALLEST_TILE = 400         # pixels of surface below which a group of faces gets no chart of its own


def _spread(values, limit=20000):
    """Median and robust standard deviation."""
    values = np.asarray(values).ravel()
    if not len(values):
        return 0.0, 0.0
    if len(values) > limit:
        values = values[::len(values) // limit + 1]
    middle = float(np.median(values))
    return middle, 1.4826 * float(np.median(np.abs(values - middle)))


# ------------------------------------------------------------------------------ charts

def plane_axes(normal):
    normal = np.asarray(normal, dtype=np.float64)
    normal = normal / max(float(np.linalg.norm(normal)), 1e-300)
    helper = np.array((0.0, 0.0, 1.0)) if abs(normal[2]) < 0.9 else np.array((1.0, 0.0, 0.0))
    right = np.cross(helper, normal)
    right /= np.linalg.norm(right)
    return right, np.cross(normal, right), normal


class Finder:
    """Triangles whose bounding box meets a box."""

    def __init__(self, topology, usable):
        corners = topology.co[topology.tri]
        self.low, self.high = corners.min(axis=1), corners.max(axis=1)
        self.cell = max(topology.diagonal / 48.0, 1e-12)
        small = usable & ((self.high - self.low).max(axis=1) <= self.cell)
        self.large = np.flatnonzero(usable & ~small)
        self.origin = topology.co.min(axis=0) if len(topology.co) else np.zeros(3)
        rows = np.flatnonzero(small)
        cell = np.floor((0.5 * (self.low[rows] + self.high[rows]) - self.origin) / self.cell).astype(np.int64)
        self.shape = cell.max(axis=0) + 1 if len(rows) else np.ones(3, dtype=np.int64)
        key = (cell[:, 0] * self.shape[1] + cell[:, 1]) * self.shape[2] + cell[:, 2]
        order = np.argsort(key, kind="stable")
        self.rows, self.key = rows[order], key[order]

    def query(self, low, high):
        # A small triangle's middle is within half a cell of every point of its box.
        first = np.clip(np.floor((low - 0.5 * self.cell - self.origin) / self.cell).astype(np.int64), 0, self.shape - 1)
        last = np.clip(np.floor((high + 0.5 * self.cell - self.origin) / self.cell).astype(np.int64), 0, self.shape - 1)
        parts = [self.large]
        for i in range(first[0], last[0] + 1):
            for j in range(first[1], last[1] + 1):
                base = (i * self.shape[1] + j) * self.shape[2]
                start, stop = np.searchsorted(self.key, (base + first[2], base + last[2] + 1))
                if stop > start:
                    parts.append(self.rows[start:stop])
        found = np.concatenate(parts)
        return found[(self.high[found] >= low).all(axis=1) & (self.low[found] <= high).all(axis=1)]


class Chart:
    """Height map of a piece of surface over a plane: per pixel the outermost surface, its triangle and weights."""

    def __init__(self, topology, triangles, centre, normal, half, pixel):
        self.centre = np.asarray(centre, dtype=np.float64)
        self.right, self.up, self.normal = plane_axes(normal)
        self.pixel, self.half = float(pixel), float(half)
        size = self.size = max(int(math.ceil(2.0 * half / pixel)), 4)
        triangles = np.asarray(triangles, dtype=np.int64)
        local = topology.co[topology.tri[triangles]] - self.centre
        rows, self.weights, depth = core.rasterise((local @ self.right + half) / pixel, (half - local @ self.up) / pixel, -(local @ self.normal), size)
        self.covered = rows >= 0
        self.owner = np.where(self.covered, triangles[np.maximum(rows, 0)], -1) if len(triangles) else rows
        self.height = np.where(self.covered, -depth, 0.0)
        self.topology = topology

    @classmethod
    def around(cls, topology, finder, centre, normal, half, deep, pixel):
        """Chart of everything that faces `normal` within `half` sideways and `deep` in depth of `centre`."""
        right, up, normal = plane_axes(normal)
        reach = half * (np.abs(right) + np.abs(up)) + deep * np.abs(normal)
        found = finder.query(centre - reach, centre + reach)
        found = found[topology.normal[found] @ normal > FACING]
        depth = (topology.co[topology.tri[found]].mean(axis=1) - centre) @ normal
        return cls(topology, found[np.abs(depth) <= deep], centre, normal, half, pixel)

    def colours(self, tri_uv, image, tri_image=None):
        """Base Color under every pixel; `painted` is false where the triangle has no picture."""
        tri = self.owner[self.covered]
        uv = (tri_uv[tri] * self.weights[self.covered][..., None]).sum(axis=1)
        rgb = np.zeros((len(tri), 3))
        seen = np.ones(len(tri), dtype=bool)
        if tri_image is None:
            rgb = core.sample_image(image, uv)
        else:
            which = tri_image[tri]
            seen = which >= 0
            for index in np.unique(which[seen]):
                picked = which == index
                rgb[picked] = core.sample_image(image[index], uv[picked])
        self.rgb = np.zeros(self.owner.shape + (3,))
        self.rgb[self.covered] = rgb
        self.painted = np.zeros(self.owner.shape, dtype=bool)
        self.painted[self.covered] = seen
        self.uv = np.zeros(self.owner.shape + (2,))
        self.uv[self.covered] = uv

    def world(self, x, y):
        """World points on the surface under pixel coordinates (x to the right, y down, pixel centres at .5)."""
        x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
        column = np.clip(np.floor(x).astype(np.int64), 0, self.size - 1)
        row = np.clip(np.floor(y).astype(np.int64), 0, self.size - 1)
        return (self.centre + (x[..., None] * self.pixel - self.half) * self.right
                + (self.half - y[..., None] * self.pixel) * self.up + self.height[row, column][..., None] * self.normal)

    def address(self, x, y):
        """Where on the mesh pixel (x, y) is: world point, triangle, polygon, barycentric weights and UV."""
        column, row = min(max(int(x), 0), self.size - 1), min(max(int(y), 0), self.size - 1)
        if not self.covered[row, column]:  # the middle of a ring or a crescent can lie off the surface
            rows, columns = np.nonzero(self.covered)
            if not len(rows):
                return None
            nearest = int(np.argmin((rows - row) ** 2 + (columns - column) ** 2))
            row, column = int(rows[nearest]), int(columns[nearest])
            x, y = column + 0.5, row + 0.5
        triangle = int(self.owner[row, column])
        record = {"point": [float(v) for v in self.world(np.array(x), np.array(y))], "triangle": triangle,
                  "polygon": int(self.topology.tri_poly[triangle]), "barycentric": [float(v) for v in self.weights[row, column]]}
        if hasattr(self, "uv") and self.painted[row, column]:
            record["uv"] = [float(v) for v in self.uv[row, column]]
        return record


# ---------------------------------------------------------------------- picture operations

def _box(values, radius):
    """Sum over a square window of half width `radius`, zero outside the array."""
    for axis in (0, 1):
        count = values.shape[axis]
        pad = [(0, 0)] * values.ndim
        pad[axis] = (radius + 1, radius)
        total = np.cumsum(np.pad(values, pad), axis=axis)
        upper, lower = [slice(None)] * values.ndim, [slice(None)] * values.ndim
        upper[axis], lower[axis] = slice(2 * radius + 1, 2 * radius + 1 + count), slice(0, count)
        values = total[tuple(upper)] - total[tuple(lower)]
    return values


def grow(mask, radius):
    """The mask widened by `radius` pixels (square reach)."""
    return _box(mask.astype(np.float64), int(radius)) > 0.5


def blur(values, mask, radius, times=2):
    """Mean over a window that counts only `mask` pixels; applied `times` for a bell-shaped weight.

    Returns the means and where at least one counted pixel was in reach.
    """
    extra = (1,) * (values.ndim - 2)
    weight = mask.astype(np.float64)
    values = np.where(mask.reshape(mask.shape + extra), values, 0.0)
    for _ in range(times):
        cover = _box(weight, radius)
        values = _box(values * weight.reshape(weight.shape + extra), radius) / np.maximum(cover, 1e-12).reshape(cover.shape + extra)
        weight = (cover > 1e-9).astype(np.float64)
    return values, weight > 0


def label(mask):
    """Connected regions of a mask (sides touch, corners do not): a label image counted from 1, and the count."""
    rows, columns = mask.shape
    padded = np.zeros((rows, columns + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    change = np.diff(padded, axis=1)
    run_row, run_start = np.nonzero(change == 1)
    run_end = np.nonzero(change == -1)[1]
    count = len(run_row)
    labels = np.zeros(mask.shape, dtype=np.int64)
    if not count:
        return labels, 0
    parent = list(range(count))

    def find(index):
        root = index
        while parent[root] != root:
            root = parent[root]
        while parent[index] != root:
            parent[index], index = root, parent[index]
        return root

    first = np.searchsorted(run_row, np.arange(rows + 1)).tolist()
    starts, ends = run_start.tolist(), run_end.tolist()
    for row in range(1, rows):
        above, stop = first[row - 1], first[row]
        for run in range(first[row], first[row + 1]):
            while above < stop and ends[above] <= starts[run]:
                above += 1
            other = above
            while other < stop and starts[other] < ends[run]:
                a, b = find(run), find(other)
                if a != b:
                    parent[max(a, b)] = min(a, b)
                other += 1
    _, names = np.unique([find(index) for index in range(count)], return_inverse=True)
    lengths = run_end - run_start
    flat = np.repeat(run_row * columns + run_start, lengths) + (np.arange(int(lengths.sum())) - np.repeat(np.cumsum(lengths) - lengths, lengths))
    labels.reshape(-1)[flat] = np.repeat(names + 1, lengths)
    return labels, int(names.max()) + 1


def fill_holes(mask):
    """The mask with every hole closed: what a closed outline encloses belongs to the shape."""
    outside, count = label(~mask)
    if not count:
        return mask
    border = np.unique(np.concatenate((outside[0], outside[-1], outside[:, 0], outside[:, -1])))
    return mask | ~np.isin(outside, border)


def regions(mask, response):
    """Every connected region of `mask`: its label image and, per region, arrays of area, middle, size and peak (pixels)."""
    labels, count = label(mask)
    rows, columns = np.nonzero(mask)
    name = labels[rows, columns] - 1
    area = np.bincount(name, minlength=count).astype(np.float64)
    safe = np.maximum(area, 1.0)
    x = np.bincount(name, columns + 0.5, count) / safe
    y = np.bincount(name, rows + 0.5, count) / safe
    dx, dy = columns + 0.5 - x[name], rows + 0.5 - y[name]
    xx = np.bincount(name, dx * dx, count) / safe + 1.0 / 12.0
    yy = np.bincount(name, dy * dy, count) / safe + 1.0 / 12.0
    xy = np.bincount(name, dx * dy, count) / safe
    turn = np.sqrt((0.5 * (xx - yy)) ** 2 + xy * xy)
    peak = np.full(count, -np.inf)
    np.maximum.at(peak, name, response[rows, columns])
    edge = np.zeros(count, dtype=bool)
    np.logical_or.at(edge, name, (rows == 0) | (columns == 0) | (rows == mask.shape[0] - 1) | (columns == mask.shape[1] - 1))
    major = 4.0 * np.sqrt(0.5 * (xx + yy) + turn)
    minor = 4.0 * np.sqrt(np.maximum(0.5 * (xx + yy) - turn, 1e-12))
    return labels, {"area": area, "x": x, "y": y, "major": major, "minor": minor, "peak": peak, "at_edge": edge,
                    "fill": area / (math.pi / 4.0 * major * minor), "pixels": (rows, columns, name)}


def compact(found, max_aspect, min_fill=0.5, largest=None):
    """Which regions are details: whole, not a speck, not a line, not a ring."""
    keep = ~found["at_edge"] & (found["area"] >= SMALLEST_AREA) & (found["minor"] >= 2.5)
    keep &= (found["major"] <= max_aspect * found["minor"]) & (found["fill"] >= min_fill)
    if largest is not None:
        keep &= found["major"] <= largest
    return keep


# -------------------------------------------------------------------------- what stands out

def paint_response(lab, painted, inner, outer, floor):
    """Colour of every pixel apart from the colour around it (a CIELAB vector), that colour, and the level that counts.

    The surroundings are averaged twice. The second time, what stood out the first time is
    replaced by the mean of what lies around it, so a patch is not measured against itself and
    the window stays whole.
    """
    lab = lab.astype(np.float32)
    near, _ = blur(lab, painted, inner)
    far, known = blur(lab, painted, outer)
    first = np.where(painted & known, np.linalg.norm(near - far, axis=-1), 0.0)
    middle, spread = _spread(first[painted])
    limit = max(floor, middle + 6.0 * spread)
    stands = first > limit
    calm, known_calm = blur(lab, painted & ~stands, outer)
    around, _ = blur(np.where(stands[..., None], np.where(known_calm[..., None], calm, far), lab), painted, outer)
    return np.where(painted[..., None], near - around, 0.0), around, limit


def smooth_surface(chart, rests, floor, rounds=3):
    """The surface without its details: a polynomial through the heights at `rests`, refitted without what stands out.

    Returns the polynomial over the whole chart and the spread of the heights it was fitted to, or None.
    """
    grid = (np.arange(chart.size) + 0.5) / chart.size * 2.0 - 1.0
    x, y = np.meshgrid(grid, grid)
    degree = 4 if int(rests.sum()) >= 600 else 2
    design = np.stack([x ** i * y ** j for i in range(degree + 1) for j in range(degree + 1 - i)], axis=-1)
    use, fit, noise = rests, None, 0.0
    for _ in range(rounds):
        if int(use.sum()) < 3 * design.shape[-1]:
            break
        coefficients = np.linalg.lstsq(design[use], chart.height[use], rcond=None)[0]
        fit = design @ coefficients
        residual = chart.height - fit
        noise = _spread(residual[use])[1]
        use = rests & (np.abs(residual) <= max(2.5 * noise, floor))
    return None if fit is None else (fit, noise)


def colour_kind(paint_rgb, around_rgb):
    """What the paint is next to the colour around it, and how many times brighter it is (linear luminance).

    `shade` is what the same material looks like in less or more light: the same hue, between
    a quarter and four times as bright. Anything else, a black patch on grey cloth included, is `colour`.
    """
    def linear(rgb):
        rgb = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
        return np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)

    first, second = linear(paint_rgb), linear(around_rgb)
    cosine = float(first @ second / max(float(np.linalg.norm(first) * np.linalg.norm(second)), 1e-12))
    luminance = np.array((0.2126, 0.7152, 0.0722))
    brighter = float((first @ luminance + 1e-4) / (second @ luminance + 1e-4))
    same_hue = math.degrees(math.acos(min(cosine, 1.0))) < 6.0
    return ("shade" if same_hue and 0.25 <= brighter <= 4.0 else "colour"), brighter


# ------------------------------------------------------------------------------- search

def tiles(topology, eligible, side):
    """Triangles grouped by the cube of `side` they lie in and the axis their normal leans to most."""
    rows = np.flatnonzero(eligible)
    if not len(rows):
        return []
    cell = np.floor((topology.co[topology.tri[rows]].mean(axis=1) - topology.co.min(axis=0)) / side).astype(np.int64)
    normal = topology.normal[rows]
    axis = np.argmax(np.abs(normal), axis=1)
    span = cell.max(axis=0) + 1
    key = ((cell[:, 0] * span[1] + cell[:, 1]) * span[2] + cell[:, 2]) * 6 + axis * 2 + (normal[np.arange(len(rows)), axis] < 0)
    order = np.argsort(key, kind="stable")
    edges = np.flatnonzero(np.concatenate(([True], key[order][1:] != key[order][:-1], [True])))
    return [rows[order[start:stop]] for start, stop in zip(edges[:-1], edges[1:])]


def search_chart(topology, finder, mine, pixel):
    """The chart that answers for the triangles `mine`: they and the surface around them, seen along their mean normal."""
    weight = topology.area[mine]
    normal = (topology.normal[mine] * weight[:, None]).sum(axis=0)
    if float(np.linalg.norm(normal)) < 1e-9 * max(float(weight.sum()), 1e-300):
        return None
    corners = topology.co[topology.tri[mine]]
    centre = (corners.mean(axis=1) * weight[:, None]).sum(axis=0) / weight.sum()
    right, up, normal = plane_axes(normal)
    local = corners.reshape(-1, 3) - centre
    half = max(float(np.abs(local @ right).max()), float(np.abs(local @ up).max())) + MARGIN * pixel
    return Chart.around(topology, finder, centre, normal, half, float(np.abs(local @ normal).max()) + MARGIN * pixel, pixel)


def halve(values, mask):
    """The picture at half the size: every pixel the mean of the `mask` pixels of its 2 x 2 block."""
    rows, columns = mask.shape[0] // 2 * 2, mask.shape[1] // 2 * 2
    blocks = mask[:rows, :columns].reshape(rows // 2, 2, columns // 2, 2)
    count = blocks.sum(axis=(1, 3))
    extra = values.shape[2:]
    weighted = np.where(mask.reshape(mask.shape + (1,) * len(extra)), values, 0.0)[:rows, :columns]
    total = weighted.reshape((rows // 2, 2, columns // 2, 2) + extra).sum(axis=(1, 3))
    return total / np.maximum(count, 1).reshape(count.shape + (1,) * len(extra)), count >= 2


def local_max(values, radius):
    """Largest value within `radius` pixels (square reach)."""
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (radius, radius)
        padded = np.pad(values, pad, constant_values=-np.inf)
        values = np.lib.stride_tricks.sliding_window_view(padded, 2 * radius + 1, axis=axis).max(axis=-1)
    return values


def local_level(values, mask, block=16):
    """Typical size of `values` around every pixel: the median of each block of pixels, read back at full size.

    A median is not moved by a detail or by one edge that crosses the block, so busy places
    (hair, a seam) get a high level and calm cloth a low one. Every second pixel is enough.
    """
    values, mask, shape = values[::2, ::2], mask[::2, ::2], mask.shape
    rows, columns = -(-mask.shape[0] // block), -(-mask.shape[1] // block)
    padded = np.full((rows * block, columns * block), np.nan)
    padded[:mask.shape[0], :mask.shape[1]] = np.where(mask, values, np.nan)
    blocks = np.sort(padded.reshape(rows, block, columns, block).transpose(0, 2, 1, 3).reshape(rows, columns, block * block), axis=-1)  # NaN sorts last
    count = (~np.isnan(blocks)).sum(axis=-1)
    middle = np.take_along_axis(blocks, (count // 2)[..., None], axis=-1)[..., 0]
    known = count >= block
    middle, _ = blur(np.where(known, middle, 0.0), known, 1, times=1)
    return np.repeat(np.repeat(middle, 2 * block, axis=0), 2 * block, axis=1)[:shape[0], :shape[1]]


def stands_out(response, limit, seen):
    """Where a response is above its limit and above 0.4 of its largest value nearby: the detail without its skirt."""
    return (response > limit) & (response > 0.4 * local_max(response, REACH)) & seen


def _moved(values, rows, columns, fill):
    """The picture moved by whole pixels, `fill` where nothing moved in."""
    out = np.full_like(values, fill)
    height, width = values.shape[:2]
    out[max(rows, 0):height + min(rows, 0), max(columns, 0):width + min(columns, 0)] = \
        values[max(-rows, 0):height + min(-rows, 0), max(-columns, 0):width + min(-columns, 0)]
    return out


def against_both_sides(values, mask):
    """For each pair of opposite directions: the value minus the mean of the two points REACH away, and where all three exist.

    A compact detail differs from both sides in every direction. A line, an edge or a slope
    does not differ along itself, so the smallest of the four answers leaves them out.
    """
    apart, seen = [], mask
    for rows, columns in SIDES:
        apart.append(values - 0.5 * (_moved(values, rows, columns, 0.0) + _moved(values, -rows, -columns, 0.0)))
        seen = seen & _moved(mask, rows, columns, False) & _moved(mask, -rows, -columns, False)
    return apart, seen


def blobs(height, covered, lab, painted, pixel, settings, floor, finest):
    """Details of one level of a search chart, in its own pixels: (kind, x, y, length, width, strength)."""
    if finest:
        height, _ = blur(height, covered, 1, times=1)
        lab, _ = blur(lab, painted, 1, times=1)
    apart, seen = against_both_sides(height, covered)
    noise = np.minimum.reduce([local_level(np.abs(item), seen) for item in apart])
    limit = np.maximum(floor, 4.0 * 1.4826 * noise)
    raised, sunk = np.minimum.reduce(apart), -np.maximum.reduce(apart)
    apart_lab, seen_lab = against_both_sides(lab, painted)
    way = sum(apart_lab)
    way = way / np.maximum(np.linalg.norm(way, axis=-1), 1e-12)[..., None]
    differs = np.minimum.reduce([(item * way).sum(axis=-1) for item in apart_lab])
    noise_colour = np.minimum.reduce([local_level(np.linalg.norm(item, axis=-1), seen_lab) for item in apart_lab])
    limit_colour = np.maximum(settings["min_delta_e"], 3.0 * noise_colour)
    found = []
    for kind, response, bound, valid in (("raised", raised, limit, seen), ("sunk", sunk, limit, seen), ("paint", differs, limit_colour, seen_lab)):
        mask = stands_out(response, bound, valid)
        if kind == "paint":
            mask = fill_holes(mask) & covered
        _, stats = regions(mask, response / bound)
        keep = compact(stats, settings["max_aspect"], largest=LARGEST)
        if kind != "paint":  # deeper than it is long is a gap between two parts, not a detail
            rows, columns, name = stats["pixels"]
            peak = np.full(len(keep), -np.inf)
            np.maximum.at(peak, name, response[rows, columns])
            keep &= peak <= 1.5 * stats["major"] * pixel
        for which in np.flatnonzero(keep):
            found.append((kind, float(stats["x"][which]), float(stats["y"][which]), float(stats["major"][which]), float(stats["minor"][which]),
                          float(stats["peak"][which])))
    return found


def candidates_in(chart, mine, settings, floor, orphans=None, largest=math.inf):
    """Details of one search chart: raised, sunk and painted, each with its place, size and strength.

    The chart is read at its own pixel and at coarser ones, so that every detail is met at a
    level where it is a few pixels across. The chart answers for the triangles `mine` and for
    `orphans`, which have no chart of their own.
    """
    topology = chart.topology
    own = np.zeros(len(topology.tri) + 1, dtype=bool)
    own[mine] = True
    seen_area = float((chart.covered & own[chart.owner]).sum()) * chart.pixel ** 2
    if orphans is not None:
        own[orphans] = True
    answers = chart.covered & own[chart.owner]
    height, covered, lab, painted = chart.height, chart.covered, core.lab_from_srgb(chart.rgb).astype(np.float32), chart.painted
    found, scale = [], 1
    for level in range(LEVELS):
        if min(covered.shape) < 4 * REACH:
            break
        for kind, x, y, major, minor, strength in blobs(height, covered, lab, painted, chart.pixel * scale, settings, floor, level == 0):
            if major * scale * chart.pixel > largest:
                continue
            x, y = x * scale, y * scale
            reach = int(math.ceil(0.75 * major * scale)) + 1
            window = (slice(max(int(y) - reach, 0), int(y) + reach + 1), slice(max(int(x) - reach, 0), int(x) + reach + 1))
            if not answers[max(int(y) - 1, 0):int(y) + 2, max(int(x) - 1, 0):int(x) + 2].any():
                continue
            owners = chart.owner[window][chart.covered[window]]
            normal = topology.normal[owners].sum(axis=0)
            found.append({"kind": kind, "centre": chart.world(np.array(x), np.array(y)), "normal": normal / max(float(np.linalg.norm(normal)), 1e-300),
                          "width": minor * scale * chart.pixel, "length": major * scale * chart.pixel, "strength": strength})
        (height, covered), (lab, painted) = halve(height, covered), halve(lab, painted)
        scale *= 2
    return found, seen_area


def distinct(candidates):
    """The same detail seen in two charts or at two levels counts once: the stronger sighting stays."""
    kept = []
    for item in sorted(candidates, key=lambda item: -item["strength"]):
        family = "paint" if item["kind"] == "paint" else "relief"
        for other in kept:
            if other["family"] == family and float(np.linalg.norm(other["centre"] - item["centre"])) <= 0.5 * max(other["length"], item["length"]):
                break
        else:
            kept.append(dict(item, family=family))
    return kept


# ------------------------------------------------------------------------------ measure

def _shape(mask, chart):
    """Middle, size and area of one region of a measuring chart, in world units."""
    rows, columns = np.nonzero(mask)
    x, y = float(columns.mean() + 0.5), float(rows.mean() + 0.5)
    dx, dy = columns + 0.5 - x, rows + 0.5 - y
    xx, yy, xy = float((dx * dx).mean()) + 1.0 / 12.0, float((dy * dy).mean()) + 1.0 / 12.0, float((dx * dy).mean())
    turn = math.sqrt((0.5 * (xx - yy)) ** 2 + xy * xy)
    return {"x": x, "y": y, "area": float(len(rows)) * chart.pixel ** 2, "pixels": int(len(rows)),
            "length": 4.0 * math.sqrt(0.5 * (xx + yy) + turn) * chart.pixel, "width": 4.0 * math.sqrt(max(0.5 * (xx + yy) - turn, 1e-12)) * chart.pixel}


def _touches_edge(mask):
    return bool(mask[0].any() or mask[-1].any() or mask[:, 0].any() or mask[:, -1].any())


def _nearest(stats, keep, x, y, reach):
    """The kept region whose middle is nearest (x, y) and within `reach`, or None."""
    which = np.flatnonzero(keep)
    if not len(which):
        return None
    distance = np.hypot(stats["x"][which] - x, stats["y"][which] - y)
    best = int(np.argmin(distance))
    return int(which[best]) if distance[best] <= reach else None


def _outline_at_half(response, seed, seen):
    """The region around `seed` where `response` is above half of its level there; None when it runs off the chart."""
    level = float(np.percentile(response[seed], 90))
    labels, _ = label((response > 0.5 * level) & seen)
    names = labels[seed]
    names = names[names > 0]
    if not len(names):
        return None, level
    mask = labels == np.bincount(names).argmax()
    return (None if _touches_edge(mask) else mask), level


def measure(topology, finder, tri_uv, image, tri_image, candidate, settings, step, floor):
    """One candidate in a chart of its own: the outline of its relief, the outline of its paint and how they lie.

    Returns None when a closer look does not confirm the candidate.
    """
    across_world = max(candidate["length"], 6.0 * step)
    half = 2.0 * across_world
    pixel = max(step, 2.0 * half / MEASURE_PIXELS)
    normal = candidate["normal"]
    for attempt in range(2):
        chart = Chart.around(topology, finder, candidate["centre"], normal, half, half, pixel)
        size, across = chart.size, across_world / pixel
        grid = np.arange(size) + 0.5 - size / 2.0
        distance = np.hypot(*np.meshgrid(grid, grid))
        fitted = smooth_surface(chart, chart.covered & (distance > 0.75 * across), 0.25 * floor)
        if fitted is None:
            return None
        surface, noise = fitted
        # The chart must look at the detail square-on: turn it once if the surface under the detail leans.
        at = size // 2
        lean_right = (surface[at, at + 1] - surface[at, at - 1]) / (2.0 * pixel)
        lean_up = (surface[at - 1, at] - surface[at + 1, at]) / (2.0 * pixel)
        if attempt or math.hypot(lean_right, lean_up) < math.tan(math.radians(8.0)):
            break
        normal = chart.normal - lean_right * chart.right - lean_up * chart.up
    middle = size / 2.0
    flat, _ = blur(np.where(chart.covered, chart.height - surface, 0.0), chart.covered, 1)
    flat = np.where(chart.covered, flat, 0.0)
    limit_height = max(floor, 3.0 * noise)

    def relief_near(x, y, reach, signs, area=None):
        best = None
        for sign in signs:
            labels, stats = regions((sign * flat > limit_height) & chart.covered, sign * flat)
            keep = compact(stats, settings["max_aspect"])
            if area is not None:
                keep &= (stats["area"] >= 0.2 * area) & (stats["area"] <= 5.0 * area)
            which = _nearest(stats, keep, x, y, reach)
            if which is None:
                continue
            reached = math.hypot(stats["x"][which] - x, stats["y"][which] - y)
            if best is None or reached < best[0]:
                best = (reached, sign, labels == which + 1)
        if best is None:
            return None
        _, sign, seed = best
        outline, _ = _outline_at_half(sign * flat, seed, chart.covered)
        if outline is None:
            return None
        shape = _shape(outline, chart)
        tall = float((sign * flat)[outline].max())
        if tall > shape["width"]:
            return None  # deeper than it is wide: a gap between two parts, not a detail
        # A detail has faces of its own. Where large flat faces meet in a corner, the corner is not one.
        owners = chart.owner[outline]
        if float((topology.area[owners] <= shape["area"]).mean()) < 0.5:
            return None
        # The surface must go on around the detail at its own level: most of a ring round it lies near the smooth surface.
        ring = grow(outline, max(int(round(0.5 * shape["length"] / pixel)), 3)) & ~grow(outline, 1)
        level = (np.abs(flat) <= max(limit_height, 0.35 * tall)) & chart.covered
        if float((ring & level).sum()) < 0.6 * float(ring.sum()):
            return None
        return {"mask": outline, "sign": sign, "height": sign * tall, **shape}

    relief = None
    if candidate["kind"] != "paint":  # most candidates end here, before any colour is read
        relief = relief_near(middle, middle, 0.5 * across, (1.0 if candidate["kind"] == "raised" else -1.0,))
        if relief is None:
            return None
    chart.colours(tri_uv, image, tri_image)
    lab = core.lab_from_srgb(chart.rgb)
    apart, _, limit_colour = paint_response(lab, chart.painted, 1, max(int(round(across)), 4), settings["min_delta_e"])
    magnitude = np.linalg.norm(apart, axis=-1)
    paint_mask = fill_holes((magnitude > limit_colour) & chart.painted) & chart.covered
    paint_labels, paint_stats = regions(paint_mask, magnitude)
    paint_keep = compact(paint_stats, settings["max_aspect"], min_fill=0.4)
    near_lab, _ = blur(lab, chart.painted, 1)

    def paint_near(x, y, reach, area=None):
        keep = paint_keep if area is None else paint_keep & (paint_stats["area"] >= 0.2 * area) & (paint_stats["area"] <= 5.0 * area)
        which = _nearest(paint_stats, keep, x, y, reach)
        if which is None:
            return None
        seed = paint_labels == which + 1
        wide = grow(seed, max(int(round(0.5 * paint_stats["major"][which])), 3))
        ring = wide & ~grow(seed, 2) & chart.painted
        calm = ring & ~paint_mask
        ring = calm if int(calm.sum()) >= 8 else ring
        if int(ring.sum()) < 8:
            return None
        around_lab = np.median(lab[ring], axis=0)
        differs = np.where(chart.painted, np.linalg.norm(near_lab - around_lab, axis=-1), 0.0)
        outline, level = _outline_at_half(differs, seed, chart.painted)
        outline = seed if outline is None else fill_holes(outline) & chart.covered
        inside_rgb, around_rgb = chart.rgb[outline].mean(axis=0), chart.rgb[ring].mean(axis=0)
        inside_lab = lab[outline].mean(axis=0)
        # A printed patch changes colour within a pixel or two; a shadow fades over a good part of its size.
        loose = float(((differs > 0.25 * level) & wide).sum())
        tight = float(((differs > 0.75 * level) & wide).sum())
        edge = (math.sqrt(loose / math.pi) - math.sqrt(tight / math.pi)) * pixel
        kind, brighter = colour_kind(inside_rgb, around_rgb)
        return {"mask": outline, "ring": ring, "delta_e": float(np.linalg.norm(inside_lab - around_lab)), "lighter": bool(inside_lab[0] > around_lab[0]),
                "kind": kind, "brightness_ratio": brighter, "colour": [float(v) for v in inside_rgb], "around": [float(v) for v in around_rgb],
                "edge_width": float(edge), **_shape(outline, chart)}

    if candidate["kind"] == "paint":
        paint = paint_near(middle, middle, 0.5 * across)
        if paint is None:
            return None
        relief = relief_near(paint["x"], paint["y"], max(paint["length"] / pixel, 4.0), (1.0, -1.0), paint["pixels"])
    else:
        paint = paint_near(relief["x"], relief["y"], max(relief["length"] / pixel, 4.0), relief["pixels"])
    record = {"chart": chart, "flat": flat, "noise": float(noise), "limit_height": float(limit_height), "relief": relief, "paint": paint, "pixel": pixel}
    if relief is not None and paint is not None:
        # From the middle of the relief to the middle of the paint, both taken on the surface without its details.
        dx, dy = paint["x"] - relief["x"], paint["y"] - relief["y"]
        rise = surface[int(paint["y"]), int(paint["x"])] - surface[int(relief["y"]), int(relief["x"])]
        moved = pixel * (dx * chart.right - dy * chart.up) + rise * chart.normal
        both = relief["mask"] | paint["mask"]
        best = 0.0
        for shift_y in range(-2, 3):
            for shift_x in range(-2, 3):
                back = np.roll(paint["mask"], (-int(round(dy)) + shift_y, -int(round(dx)) + shift_x), axis=(0, 1))
                best = max(best, float((relief["mask"] & back).sum()) / max(float((relief["mask"] | back).sum()), 1.0))
        tolerance = settings["tolerance"] or max(1.5 * pixel, 0.1 * relief["width"])
        length = float(np.linalg.norm(moved))
        shared = float((relief["mask"] & paint["mask"]).sum())
        record["pair"] = {
            "distance": length, "vector": [float(v) for v in moved], "relative": length / max(relief["width"], 1e-300), "tolerance": float(tolerance),
            "overlap": shared / max(float(both.sum()), 1.0), "overlap_when_moved_back": best,
            "paint_off_relief": 1.0 - shared / paint["pixels"], "relief_without_paint": 1.0 - shared / relief["pixels"],
            "area_ratio": paint["pixels"] / relief["pixels"],
        }
        record["relation"] = "in_place" if length <= tolerance else ("shifted" if best >= 0.4 else "different_shape")
        record["class"] = "relief_with_paint"
    elif relief is not None:
        record["class"] = "relief_only"
        ring = grow(relief["mask"], max(int(round(0.5 * relief["length"] / pixel)), 3)) & ~grow(relief["mask"], 2) & chart.painted
        inside = relief["mask"] & chart.painted
        record["colour_on_relief"] = (float(np.linalg.norm(lab[inside].mean(axis=0) - np.median(lab[ring], axis=0)))
                                      if int(ring.sum()) >= 8 and inside.any() else None)
    else:
        record["class"] = "paint_only"
        under = np.abs(flat[paint["mask"]])
        beside = flat[paint["ring"] & chart.covered]
        step_beside = float(np.percentile(beside, 95) - np.percentile(beside, 5)) if len(beside) else 0.0
        soft = paint["edge_width"] > max(2.5 * pixel, 0.2 * paint["width"])
        record["form"] = {"height_under_paint": float(under.max()) if len(under) else 0.0, "step_beside": step_beside,
                          "cause": "step_beside" if step_beside >= 2.0 * limit_height else "none"}
        record["edge"] = "soft" if soft else "sharp"
        if paint["kind"] == "shade" and soft:
            record["reading"] = "shade_beside_a_step" if record["form"]["cause"] == "step_beside" else "shade_without_cause_in_form"
        else:
            record["reading"] = "patch_without_relief"
    return record


# ------------------------------------------------------------------------------ analyse

def analyse(co, tri, tri_poly, tri_uv, image, options=None, clock=None, deadline=None, tri_image=None, triangle_mask=None, topology=None):
    """Find raised, sunk and painted details of a surface and how each relief lies against its paint.

    Arguments are those of `core.analyse`. `triangle_mask` limits where details are looked for;
    the surface around them is still read. `clock` and `deadline` stop early: what was found by
    then is still reported.
    """
    settings = dict(OPTIONS)
    settings.update({key: value for key, value in (options or {}).items() if value is not None})
    topology = topology or core.Topology(co, tri, tri_poly)
    tri_uv = np.asarray(tri_uv, dtype=np.float64)
    tri_image = None if tri_image is None else np.asarray(tri_image, dtype=np.int64)
    diagonal = topology.diagonal
    texel = core.texel_size(topology, tri_uv, image, tri_image)
    step = settings["step"] or max(2.0 * (texel or 0.0), diagonal / 2500.0)
    detail = settings["detail_size"] or 0.03 * diagonal
    floor = settings["min_height"] or max(0.5 * step, diagonal / 4000.0)
    eligible = topology.valid if triangle_mask is None else topology.valid & np.asarray(triangle_mask, dtype=bool)
    finder = Finder(topology, topology.valid)
    late = (lambda: False) if deadline is None else (lambda: clock() > deadline)
    pixel = max(detail / WIDEST, step)
    found, charts, area, timed_out = [], 0, 0.0, False
    groups = tiles(topology, eligible, CELL * pixel)
    # A handful of faces that lean their own way (the side of a button) is read in the charts of its neighbours.
    small = [float(topology.area[mine].sum()) < SMALLEST_TILE * pixel ** 2 for mine in groups]
    orphans = np.concatenate([mine for mine, tiny in zip(groups, small) if tiny] + [np.zeros(0, dtype=np.int64)])
    groups = [mine for mine, tiny in zip(groups, small) if not tiny]
    for mine in groups:
        if late():
            timed_out = True
            break
        chart = search_chart(topology, finder, mine, pixel)
        if chart is None:
            continue
        chart.colours(tri_uv, image, tri_image)
        seen, answered = candidates_in(chart, mine, settings, floor, orphans, 1.25 * detail)
        found += seen
        area += answered
        charts += 1
    candidates = distinct(found)
    measured, unconfirmed, left = [], 0, 0

    def taken(point, family, reach):
        # What lies on the skirt of a measured detail belongs to it.
        return any(family in item and float(np.linalg.norm(item[family]["point"] - point)) <= max(reach, 0.75 * item[family]["length"]) for item in measured)

    for candidate in sorted(candidates, key=lambda item: (item["family"] != "relief", -item["strength"])):
        if len(measured) >= settings["max_measured"] or late():
            timed_out = timed_out or late()
            left += 1
            continue
        if candidate["family"] == "paint" and taken(candidate["centre"], "paint", 0.5 * candidate["length"]):
            continue
        record = measure(topology, finder, tri_uv, image, tri_image, candidate, settings, step, floor)
        if record is None:
            unconfirmed += 1
            continue
        chart = record["chart"]
        for family in ("relief", "paint"):
            if record[family] is not None:
                record[family]["point"] = chart.world(np.array(record[family]["x"]), np.array(record[family]["y"]))
        if any(record[family] is not None and taken(record[family]["point"], family, 0.5 * record[family]["length"]) for family in ("relief", "paint")):
            continue
        measured.append({key: value for key, value in record.items() if value is not None})
    order = {"shifted": 0, "different_shape": 1, "in_place": 4}

    def rank(item):
        if item["class"] == "relief_with_paint":
            return (order[item["relation"]], -item["pair"]["relative"])
        if item["class"] == "paint_only":
            return (2, item["reading"] != "shade_without_cause_in_form", -item["paint"]["delta_e"] * item["paint"]["area"])
        return (3, -abs(item["relief"]["height"]))

    measured.sort(key=rank)
    return {
        "settings": {"step": step, "detail_size": detail, "min_height": floor, "min_delta_e": settings["min_delta_e"], "texel_size": texel,
                     "pixel": pixel, "seen_area": area, "surface_area": float(topology.area[eligible].sum())},
        "details": measured, "candidates": len(candidates), "unconfirmed": unconfirmed, "not_measured": left,
        "charts": charts, "charts_total": len(groups), "timed_out": timed_out, "topology": topology, "tri_uv": tri_uv,
    }


# ------------------------------------------------------------------------------- report

def _hex(colour):
    return "#" + "".join(f"{int(round(min(max(float(v), 0.0), 1.0) * 255)):02x}" for v in colour)


def class_name(item):
    """One word for what a detail is: the class, with the relation or the reading where it has one."""
    if item["class"] == "relief_with_paint":
        return "relief_with_paint_" + item["relation"]
    return "paint_only_" + item["reading"] if item["class"] == "paint_only" else item["class"]


def summarise(result, max_details=12):
    """JSON-ready report of `analyse`: numbers and addresses, no arrays."""
    listed, counts = [], {}
    for number, item in enumerate(result["details"]):
        counts[class_name(item)] = counts.get(class_name(item), 0) + 1
        if number >= max_details:
            continue
        chart = item["chart"]
        record = {"id": number, "class": item["class"]}
        if "relief" in item:
            relief = item["relief"]
            record["relief"] = {"kind": "raised" if relief["sign"] > 0 else "sunk", "height": abs(relief["height"]), "width": relief["width"],
                                "length": relief["length"], "area": relief["area"], "at": chart.address(relief["x"], relief["y"])}
        if "paint" in item:
            paint = item["paint"]
            record["paint"] = {"kind": paint["kind"], "lighter": paint["lighter"], "brightness_ratio": paint["brightness_ratio"],
                               "delta_e": paint["delta_e"], "colour": _hex(paint["colour"]),
                               "colour_around": _hex(paint["around"]), "width": paint["width"], "length": paint["length"], "area": paint["area"],
                               "edge_width": paint["edge_width"], "at": chart.address(paint["x"], paint["y"])}
        if "pair" in item:
            record["relation"] = item["relation"]
            record["shift"] = {key: item["pair"][key] for key in ("distance", "vector", "relative", "tolerance")}
            record["overlap"] = {key: item["pair"][key] for key in ("overlap", "overlap_when_moved_back", "paint_off_relief", "relief_without_paint", "area_ratio")}
        if item["class"] == "relief_only":
            record["colour_on_relief"] = item.get("colour_on_relief")
        if item["class"] == "paint_only":
            record.update(reading=item["reading"], edge=item["edge"], form=item["form"])
        record["noise"] = {"height": item["noise"], "smallest_height_counted": item["limit_height"], "pixel": item["pixel"]}
        listed.append(record)
    settings = result["settings"]
    return {
        "complete": not result["timed_out"] and not result["not_measured"], "stopped_by_time_limit": bool(result["timed_out"]),
        "settings": {key: settings[key] for key in ("step", "detail_size", "min_height", "min_delta_e", "texel_size")},
        "searched": {"detail_sizes": [3.0 * settings["pixel"], WIDEST * settings["pixel"]], "charts": result["charts"], "charts_total": result["charts_total"],
                     "surface_seen_square_on": min(settings["seen_area"] / max(settings["surface_area"], 1e-300), 1.0),
                     "candidates": result["candidates"], "not_confirmed": result["unconfirmed"], "not_measured": result["not_measured"]},
        "count": len(result["details"]), "by_class": counts, "listed": listed,
    }

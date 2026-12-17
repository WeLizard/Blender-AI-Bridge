# SPDX-License-Identifier: GPL-3.0-or-later
"""Where a texture boundary sits relative to a form edge: numpy only, no bpy.

Three stages that keep their own candidates so a miss can be attributed:

1. form     - feature rails from the mesh alone (signed creases linked into chains);
2. texture  - boundaries of colour or pattern, searched in a strip of surface that is
              unrolled along a rail into a straight picture, without preferring the rail;
3. pairing  - signed distance along the surface between a form line and a texture line,
              station by station, with unsupported stations left unmeasured.

Units are scene units of the supplied coordinates. Nothing here writes to a mesh.
"""
from __future__ import annotations

import math

import numpy as np


# ----------------------------------------------------------------------------- topology


class Topology:
    """Triangle adjacency through vertices welded by position, with signed creases."""

    def __init__(self, co, tri, tri_poly=None, weld_tolerance=None):
        self.co = np.asarray(co, dtype=np.float64)
        self.tri = np.asarray(tri, dtype=np.int64)
        count = len(self.tri)
        self.tri_poly = np.arange(count) if tri_poly is None else np.asarray(tri_poly, dtype=np.int64)
        self.diagonal = float(np.linalg.norm(self.co.max(axis=0) - self.co.min(axis=0))) if len(self.co) else 0.0
        tolerance = weld_tolerance or max(self.diagonal * 1e-6, 1e-12)
        keys = np.round(self.co / tolerance).astype(np.int64)
        _, inverse = np.unique(keys, axis=0, return_inverse=True)
        self.weld = inverse.reshape(-1)
        self.welded_count = int(self.weld.max()) + 1 if len(self.weld) else 0
        corners = self.co[self.tri]
        cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        double_area = np.linalg.norm(cross, axis=1)
        welded = self.weld[self.tri]
        distinct = (welded[:, 0] != welded[:, 1]) & (welded[:, 1] != welded[:, 2]) & (welded[:, 0] != welded[:, 2])
        self.valid = distinct & (double_area > (self.diagonal ** 2) * 1e-14)
        self.normal = cross / np.maximum(double_area, 1e-300)[:, None]
        self.area = 0.5 * double_area
        start = welded
        end = np.roll(welded, -1, axis=1)
        key = np.minimum(start, end) * np.int64(self.welded_count + 1) + np.maximum(start, end)
        flat = key.reshape(-1).copy()
        invalid = np.repeat(~self.valid, 3)
        flat[invalid] = -1 - np.arange(count * 3)[invalid]
        order = np.argsort(flat, kind="stable")
        ordered = flat[order]
        first = np.concatenate(([True], ordered[1:] != ordered[:-1]))
        starts = np.flatnonzero(first)
        sizes = np.diff(np.concatenate((starts, [len(ordered)])))
        self.twin = np.full(count * 3, -1, dtype=np.int64)
        pair = starts[sizes == 2]
        left, right = order[pair], order[pair + 1]
        self.twin[left] = right
        self.twin[right] = left
        self.nonmanifold_edges = int((sizes > 2).sum())
        self.border = np.zeros(count * 3, dtype=bool)
        self.border[order[starts[sizes == 1]]] = True
        self.border &= ~invalid
        # Signed crease angle per half-edge: positive is a ridge seen from the normal side.
        self.crease = np.zeros(count * 3, dtype=np.float64)
        self.consistent = np.zeros(count * 3, dtype=bool)
        tri_a, corner_a = left // 3, left % 3
        tri_b, corner_b = right // 3, right % 3
        from_a = self.co[self.tri[tri_a, corner_a]]
        to_a = self.co[self.tri[tri_a, (corner_a + 1) % 3]]
        axis = to_a - from_a
        axis /= np.maximum(np.linalg.norm(axis, axis=1), 1e-300)[:, None]
        normal_a, normal_b = self.normal[tri_a], self.normal[tri_b]
        angle = np.arctan2(np.einsum("ij,ij->i", np.cross(normal_a, normal_b), axis), np.einsum("ij,ij->i", normal_a, normal_b))
        same_direction = welded[tri_a, corner_a] == welded[tri_b, corner_b]
        self.crease[left] = angle
        self.crease[right] = angle
        self.consistent[left] = ~same_direction
        self.consistent[right] = ~same_direction
        self.flipped_pairs = int(same_direction.sum())
        self.polygon_diagonal = np.zeros(count * 3, dtype=bool)
        inner = self.tri_poly[tri_a] == self.tri_poly[tri_b]
        self.polygon_diagonal[left] = inner
        self.polygon_diagonal[right] = inner

    def half_edge_points(self, half_edge):
        tri, corner = half_edge // 3, half_edge % 3
        return self.co[self.tri[tri, corner]], self.co[self.tri[tri, (corner + 1) % 3]]

    def half_edge_welded(self, half_edge):
        tri, corner = half_edge // 3, half_edge % 3
        return self.weld[self.tri[tri, corner]], self.weld[self.tri[tri, (corner + 1) % 3]]


# -------------------------------------------------------------------------------- rails


class Rail:
    """A chain of form edges. `half_edges[i]` runs along the chain; its triangle is the + side."""

    def __init__(self, topology, half_edges, closed, angle, width, middle=None):
        self.half_edges = np.asarray(half_edges, dtype=np.int64)
        # Where the middle of a soft fold lies from the chain, signed toward the + side; 0 for a sharp edge.
        self.middle = np.zeros(len(self.half_edges)) if middle is None else np.asarray(middle, dtype=np.float64)
        self.closed = bool(closed)
        start, end = topology.half_edge_points(self.half_edges)
        self.points = np.vstack((start, end[-1:]))
        self.lengths = np.linalg.norm(end - start, axis=1)
        self.length = float(self.lengths.sum())
        self.angle = np.asarray(angle, dtype=np.float64)  # signed turning of the whole band, radians
        self.width = np.asarray(width, dtype=np.float64)  # band width across the rail, 0 for a single crease
        self.sign = 1 if float(np.median(self.angle)) >= 0 else -1
        self.index = -1

    def describe(self):
        degrees = np.degrees(np.abs(self.angle))
        return {
            "edges": int(len(self.half_edges)), "closed": self.closed, "length": self.length,
            "kind": "ridge" if self.sign > 0 else "valley",
            "angle_degrees": {"min": float(degrees.min()), "median": float(np.median(degrees)), "max": float(degrees.max())},
            "band_width": float(np.median(self.width)), "middle_offset": float(np.median(self.middle)),
        }


FACET_MAX_DEGREES = 50.0
FACET_MAX_PITCH_RATIO = 3.0


def _crossings(probe, topology, rows, side, limit):
    """Creases met on one side of every probed edge, nearest first: distances and signed angles, padded."""
    picked = np.sign(probe.event_distance) == side
    row, distance = probe.event_row[picked], np.abs(probe.event_distance[picked])
    angle = topology.crease[probe.event_half_edge[picked]]
    order = np.lexsort((distance, row))
    row, distance, angle = row[order], distance[order], angle[order]
    rank = np.arange(len(row)) - np.searchsorted(row, row, side="left")
    keep = rank < limit
    distances = np.full((rows, limit), np.inf)
    angles = np.zeros((rows, limit))
    distances[row[keep], rank[keep]] = distance[keep]
    angles[row[keep], rank[keep]] = angle[keep]
    return distances, angles


def crease_bands(topology, reach, min_step_degrees=2.0, max_crossings=12, triangle_mask=None):
    """Group each crease with the same-sign creases beside it and say what kind of line it is.

    A sharp edge is a band of one crease. A soft fold is several weak creases within `reach`.
    Facets of a round tube are a band that goes on past `reach` on both sides at an even pitch.
    Returns per candidate half-edge: its own angle, the band's signed total angle and width,
    whether the band ends on both sides, whether the edge is the band's middle, and whether it
    is one of the even facets of a curved surface.
    """
    twin = topology.twin
    one_of_pair = np.arange(len(twin)) < twin
    floor = math.radians(min_step_degrees)
    wanted = (twin >= 0) & topology.consistent & ~topology.polygon_diagonal & one_of_pair & (np.abs(topology.crease) >= floor)
    if triangle_mask is not None:  # an edge belongs to the region when a face on either side does
        triangle_mask = np.asarray(triangle_mask, dtype=bool)
        wanted &= triangle_mask[np.arange(len(twin)) // 3] | triangle_mask[np.maximum(twin, 0) // 3]
    candidates = np.flatnonzero(wanted)
    names = ("own", "angle", "width")
    if not len(candidates):
        result = {name: np.zeros(0) for name in names}
        result.update({"half_edges": candidates, "centre": np.zeros(0), "closed": np.zeros(0, dtype=bool), "is_centre": np.zeros(0, dtype=bool), "facet": np.zeros(0, dtype=bool)})
        return result
    probe = _blank_strip(len(candidates), reach, 0)
    a, b = topology.half_edge_points(candidates)
    _launch(topology, probe, candidates, 0.5 * (a + b), None, reach=math.inf, max_steps=max_crossings, fill=False)
    own = topology.crease[candidates]
    sign = np.sign(own)
    total, moment, peak = own.copy(), np.zeros(len(own)), np.abs(own)
    closed, nearest, extent, pitch = [], [], [], []
    for side in (1, -1):
        distances, angles = _crossings(probe, topology, len(candidates), side, max_crossings)
        stopped = np.zeros(len(own), dtype=bool)
        goes_on = np.zeros(len(own), dtype=bool)
        first = np.full(len(own), np.inf)
        last = np.zeros(len(own))
        next_same = np.full(len(own), np.inf)
        for k in range(max_crossings):
            value, distance = angles[:, k], distances[:, k]
            size = np.abs(value)
            notable = np.isfinite(distance) & (size >= floor)
            alike = ~stopped & notable & (np.sign(value) == sign) & (size >= 0.5 * peak)
            inside = alike & (distance <= reach)
            beyond = alike & ~inside
            similar = alike & (size <= 2.0 * np.abs(own)) & (size >= 0.5 * np.abs(own))
            next_same = np.where(similar & np.isinf(next_same), distance, next_same)
            total[inside] += value[inside]
            moment[inside] += side * value[inside] * distance[inside]
            peak[inside] = np.maximum(peak[inside], size[inside])
            first = np.where(inside & np.isinf(first), distance, first)
            last = np.where(inside, distance, last)
            goes_on |= beyond
            stopped |= beyond | (~stopped & notable & ~alike)
        closed.append(~goes_on)
        nearest.append(first)
        extent.append(last)
        pitch.append(next_same)
    centre = moment / np.where(np.abs(total) > 1e-12, total, 1.0)  # of the turning, signed toward the + side
    with np.errstate(invalid="ignore"):
        is_centre = (centre <= 0.55 * nearest[0]) & (centre >= -0.55 * nearest[1])
        tied = (np.abs(centre - 0.5 * nearest[0]) <= 0.05 * nearest[0]) | (np.abs(centre + 0.5 * nearest[1]) <= 0.05 * nearest[1])
    # The middle of a band can fall half way between two creases. Both are equally good, so the
    # choice must not depend on how the faces happen to be triangulated: take the one whose
    # middle lies toward the larger world coordinate.
    inward = np.cross(topology.normal[candidates // 3], b - a)
    dominant = inward[np.arange(len(candidates)), np.abs(inward).argmax(axis=1)]
    is_centre &= ~tied | (dominant * centre > 0)
    both = np.isfinite(pitch[0]) & np.isfinite(pitch[1])
    with np.errstate(invalid="ignore"):
        ratio = np.maximum(pitch[0], pitch[1]) / np.maximum(np.minimum(pitch[0], pitch[1]), 1e-300)
    facet = both & ~closed[0] & ~closed[1] & (np.abs(own) <= math.radians(FACET_MAX_DEGREES)) & (ratio <= FACET_MAX_PITCH_RATIO)
    return {"half_edges": candidates, "own": own, "angle": total, "width": extent[0] + extent[1], "centre": centre,
            "closed": closed[0] & closed[1], "is_centre": is_centre, "facet": facet}


def find_rails(topology, reach, min_angle_degrees=12.0, max_turn_degrees=50.0, min_edges=2, min_length=0.0, triangle_mask=None):
    """Link line-like crease bands into chains by mutual straightest continuation of the same sign."""
    bands = crease_bands(topology, reach, triangle_mask=triangle_mask)
    limit = math.radians(min_angle_degrees)
    # A crease that is sharp on its own is a line unless it is an even facet of a curved surface.
    # A soft band is one line, at its middle, and only if it ends on both sides.
    sharp = np.abs(bands["own"]) >= limit
    keep = (sharp & ~bands["facet"]) | (~sharp & bands["closed"] & bands["is_centre"] & (np.abs(bands["angle"]) >= limit))
    half_edges, width = bands["half_edges"][keep], np.where(sharp, 0.0, bands["width"])[keep]
    angle = np.where(sharp, bands["own"], bands["angle"])[keep]
    middle = np.where(sharp, 0.0, bands["centre"])[keep]
    if not len(half_edges):
        return []
    twin = topology.twin
    start, end = topology.half_edge_points(half_edges)
    direction = end - start
    direction /= np.maximum(np.linalg.norm(direction, axis=1), 1e-300)[:, None]
    weld_a, weld_b = topology.half_edge_welded(half_edges)
    sign = np.sign(angle)
    incident = {}
    for index in range(len(half_edges)):
        incident.setdefault(int(weld_a[index]), []).append((index, 0))
        incident.setdefault(int(weld_b[index]), []).append((index, 1))
    limit = math.cos(math.radians(max_turn_degrees))
    link = np.full((len(half_edges), 2), -1, dtype=np.int64)  # partner edge at each end
    for ends in incident.values():
        if len(ends) < 2:
            continue
        best = {}
        for i, (edge_i, end_i) in enumerate(ends):
            arriving = direction[edge_i] if end_i == 1 else -direction[edge_i]
            choice, score = -1, limit
            for j, (edge_j, end_j) in enumerate(ends):
                if i == j or sign[edge_i] != sign[edge_j]:
                    continue
                leaving = direction[edge_j] if end_j == 0 else -direction[edge_j]
                straight = float(arriving @ leaving)
                if straight > score:
                    choice, score = j, straight
            best[i] = choice
        for i, j in best.items():
            if j >= 0 and best.get(j) == i and i < j:
                link[ends[i][0], ends[i][1]] = ends[j][0]
                link[ends[j][0], ends[j][1]] = ends[i][0]
    rails, used = [], np.zeros(len(half_edges), dtype=bool)

    def trace(seed, leave):
        chain, edge = [(seed, leave)], seed
        used[seed] = True
        while True:
            following = link[edge, leave]
            if following < 0:
                return chain, False
            if following == seed:
                return chain, True
            if used[following]:
                return chain, False
            shared = weld_b[edge] if leave == 1 else weld_a[edge]
            leave = 0 if weld_b[following] == shared else 1
            edge = following
            used[edge] = True
            chain.append((edge, leave))

    for seed in range(len(half_edges)):
        if used[seed]:
            continue
        chain, closed = trace(seed, 1)
        if not closed:
            backward, _ = trace(seed, 0)
            chain = [(edge, 1 - leave) for edge, leave in reversed(backward[1:])] + chain
        picked = [edge for edge, _ in chain]
        oriented = [half_edges[edge] if leave == 1 else twin[half_edges[edge]] for edge, leave in chain]
        shift = [middle[edge] if leave == 1 else -middle[edge] for edge, leave in chain]
        rail = Rail(topology, oriented, closed, angle[picked], width[picked], shift)
        if len(oriented) >= min_edges and rail.length >= min_length:
            rails.append(rail)
    # Closed loops are openings and trims, the lines people ask about first.
    rails.sort(key=lambda rail: -rail.length * float(np.median(np.abs(rail.angle))) * (3.0 if rail.closed else 1.0))
    for index, rail in enumerate(rails):
        rail.index = index
    return rails


# -------------------------------------------------------------------------------- strip


class Strip:
    """Surface unrolled along a rail: axis 0 is arclength, axis 1 is signed distance across.

    Column c holds the sample at (c - side_samples + 0.5) * step from the rail. Boundary b
    lies between columns b - 1 and b, at (b - side_samples) * step.
    """

    def distance_at(self, boundary):
        return (np.asarray(boundary, dtype=np.float64) - self.side_samples) * self.step

    def point_at(self, rows, boundary):
        column = np.asarray(boundary, dtype=np.float64) - 0.5
        low = np.clip(np.floor(column).astype(np.int64), 0, self.tri.shape[1] - 2)
        part = np.clip(column - low, 0.0, 1.0)[:, None]
        first, second = self.point[rows, low], self.point[rows, low + 1]
        first = np.where(np.isnan(first), second, first)
        second = np.where(np.isnan(second), first, second)
        return first * (1.0 - part) + second * part

    def address_at(self, rows, boundary):
        column = np.clip(np.round(np.asarray(boundary, dtype=np.float64) - 0.5).astype(np.int64), 0, self.tri.shape[1] - 1)
        return self.tri[rows, column], self.point[rows, column]


def _blank_strip(rows, step, side_samples):
    strip = Strip()
    strip.step, strip.side_samples = float(step), int(side_samples)
    strip.half_width = strip.side_samples * strip.step
    width = 2 * strip.side_samples
    strip.tri = np.full((rows, width), -1, dtype=np.int64)
    strip.point = np.full((rows, width, 3), np.nan)
    strip.border_hit = np.zeros((rows, 2), dtype=bool)
    strip.events = []
    strip.distance = (np.arange(width) - strip.side_samples + 0.5) * strip.step
    return strip


def _stations(rail, step):
    count = max(int(round(rail.length / step)), 2)
    spacing = rail.length / count
    arc = (np.arange(count) + 0.5) * spacing
    cumulative = np.concatenate(([0.0], np.cumsum(rail.lengths)))
    edge = np.clip(np.searchsorted(cumulative, arc, side="right") - 1, 0, len(rail.lengths) - 1)
    fraction = (arc - cumulative[edge]) / np.maximum(rail.lengths[edge], 1e-300)
    return arc, edge, fraction, spacing


def _smooth_tangent(rail, arc, window):
    cumulative = np.concatenate(([0.0], np.cumsum(rail.lengths)))

    def at(position):
        if rail.closed:
            position = np.mod(position, rail.length)
        else:
            position = np.clip(position, 0.0, rail.length)
        edge = np.clip(np.searchsorted(cumulative, position, side="right") - 1, 0, len(rail.lengths) - 1)
        fraction = (position - cumulative[edge]) / np.maximum(rail.lengths[edge], 1e-300)
        return rail.points[edge] + (rail.points[edge + 1] - rail.points[edge]) * fraction[:, None]

    tangent = at(arc + window) - at(arc - window)
    return tangent / np.maximum(np.linalg.norm(tangent, axis=1), 1e-300)[:, None]


def _walk(topology, strip, side, tri, entry_corner, point, direction, lead, reach, max_steps, fill):
    """Advance straightest geodesics from the rail. Records creases crossed and, with `fill`, the strip samples.

    `lead` is how far behind the rail the walk starts, so distances are reported from the rail.
    """
    step, samples = strip.step, strip.side_samples
    travelled = np.zeros(len(tri))
    active = np.arange(len(tri))

    def column(index):
        return samples + index - 1 if side > 0 else samples - index

    for _ in range(max_steps):
        if not len(active):
            break
        t, entry, p, d, s0 = tri[active], entry_corner[active], point[active], direction[active], travelled[active]
        corners = topology.co[topology.tri[t]]
        normal = topology.normal[t]
        best = np.full(len(active), np.inf)
        exit_corner = np.full(len(active), -1)
        for corner in range(3):
            a, b = corners[:, corner], corners[:, (corner + 1) % 3]
            outward = np.cross(b - a, normal)
            speed = np.einsum("ij,ij->i", d, outward)
            gap = np.einsum("ij,ij->i", a - p, outward)
            with np.errstate(divide="ignore", invalid="ignore"):
                distance = gap / speed
            usable = (speed > 1e-12) & (corner != entry) & np.isfinite(distance)
            distance = np.where(usable, np.maximum(distance, 0.0), np.inf)
            closer = distance < best
            best = np.where(closer, distance, best)
            exit_corner = np.where(closer, corner, exit_corner)
        stuck = exit_corner < 0
        s1 = np.where(stuck, s0, s0 + best)
        if fill:
            first = np.maximum(np.ceil(s0 / step - 1e-9).astype(np.int64), 1)
            last = np.minimum(np.ceil(s1 / step - 1e-9).astype(np.int64), samples + 1)
            for offset in range(int(max((last - first).max(), 0))):
                index = first + offset
                inside = index < last
                if not inside.any():
                    continue
                ray, where = active[inside], column(index[inside])
                strip.tri[ray, where] = t[inside]
                strip.point[ray, where] = p[inside] + d[inside] * (index[inside] * step - s0[inside])[:, None]
        half_edge = t * 3 + np.maximum(exit_corner, 0)
        twin = topology.twin[half_edge]
        alive = ~stuck & (s1 < reach) & (twin >= 0)
        strip.border_hit[active[~stuck & (twin < 0) & (s1 < reach)], 0 if side < 0 else 1] = True
        crossed = alive & topology.consistent[half_edge]
        if crossed.any():
            strip.events.append((active[crossed], side * (s1[crossed] - lead), half_edge[crossed]))
        if not alive.any():
            break
        ray = active[alive]
        exit_point = p[alive] + d[alive] * best[alive, None]
        old_t, old_corner = t[alive], exit_corner[alive]
        a = topology.co[topology.tri[old_t, old_corner]]
        b = topology.co[topology.tri[old_t, (old_corner + 1) % 3]]
        axis = b - a
        axis /= np.maximum(np.linalg.norm(axis, axis=1), 1e-300)[:, None]
        outward = np.cross(axis, topology.normal[old_t])
        along_axis = np.einsum("ij,ij->i", d[alive], axis)
        across = np.einsum("ij,ij->i", d[alive], outward)
        new_half = twin[alive]
        new_t, new_corner = new_half // 3, new_half % 3
        opposite = topology.co[topology.tri[new_t, (new_corner + 2) % 3]]
        inward = opposite - a
        inward -= axis * np.einsum("ij,ij->i", inward, axis)[:, None]
        inward /= np.maximum(np.linalg.norm(inward, axis=1), 1e-300)[:, None]
        heading = axis * along_axis[:, None] + inward * across[:, None]
        heading /= np.maximum(np.linalg.norm(heading, axis=1), 1e-300)[:, None]
        tri[ray], entry_corner[ray], point[ray], direction[ray], travelled[ray] = new_t, new_corner, exit_point, heading, s1[alive]
        active = ray


def _launch(topology, strip, half_edge, start, tangent, reach=None, max_steps=4096, fill=True):
    """Walk both sides of the strip from `start` points lying on `half_edge`."""
    # Samples sit at (k - 0.5) * step from the rail, so a filling walk starts half a step behind it.
    lead = 0.5 * strip.step if fill else 0.0
    reach = (strip.side_samples + 1) * strip.step if reach is None else reach
    for side in (1, -1):
        current = half_edge if side > 0 else topology.twin[half_edge]
        tri, corner = current // 3, current % 3
        a, b = topology.half_edge_points(current)
        axis = b - a
        axis /= np.maximum(np.linalg.norm(axis, axis=1), 1e-300)[:, None]
        inward = topology.co[topology.tri[tri, (corner + 2) % 3]] - a
        inward -= axis * np.einsum("ij,ij->i", inward, axis)[:, None]
        inward /= np.maximum(np.linalg.norm(inward, axis=1), 1e-300)[:, None]
        heading = inward
        if tangent is not None:
            heading = np.cross(topology.normal[tri], tangent) * side
            heading[np.einsum("ij,ij->i", heading, inward) < 0] *= -1  # winding disagrees with the rail side
            heading = np.where((np.einsum("ij,ij->i", heading, inward) < 0.2)[:, None], inward, heading)
            heading /= np.maximum(np.linalg.norm(heading, axis=1), 1e-300)[:, None]
        _walk(topology, strip, side, tri.copy(), corner.copy(), start - heading * lead, heading.copy(), lead, reach, max_steps, fill)
    strip.valid = strip.tri >= 0
    if strip.events:
        strip.event_row = np.concatenate([event[0] for event in strip.events])
        strip.event_distance = np.concatenate([event[1] for event in strip.events])
        strip.event_half_edge = np.concatenate([event[2] for event in strip.events])
    else:
        strip.event_row = strip.event_half_edge = np.zeros(0, dtype=np.int64)
        strip.event_distance = np.zeros(0)
    strip.events = None


def build_strip(topology, rail, step, half_width, tangent_window=None):
    """Sample the surface on a grid of (arclength, signed distance) around a rail."""
    arc, edge, fraction, spacing = _stations(rail, step)
    window = tangent_window or max(0.5 * float(np.median(rail.lengths)), 4.0 * step)
    tangent = _smooth_tangent(rail, arc, window)
    start = rail.points[edge] + (rail.points[edge + 1] - rail.points[edge]) * fraction[:, None]
    strip = _blank_strip(len(arc), step, max(int(round(half_width / step)), 2))
    strip.rail, strip.closed = rail, rail.closed
    strip.station_spacing, strip.arc, strip.origin, strip.edge = spacing, arc, start, edge
    _launch(topology, strip, rail.half_edges[edge], start, tangent)
    side = np.cross(topology.normal[rail.half_edges[edge] // 3], tangent)
    strip.plus_direction = side.mean(axis=0) / max(float(np.linalg.norm(side.mean(axis=0))), 1e-300)
    return strip


def rasterise(x, y, depth, size, limit=1500000):
    """Nearest triangle under every pixel of a `size` x `size` picture.

    `x`, `y`, `depth` hold the three corners of each triangle: pixel coordinates (pixel centres at .5)
    and a depth in any unit, the smallest depth winning. Returns per pixel the row of the winning
    triangle (-1 where none), its barycentric weights and the depth there (inf where none).
    """
    owner = np.full(size * size, -1, dtype=np.int64)
    weights = np.zeros((size * size, 3))
    nearest = np.full(size * size, np.inf)
    if len(x):
        rows = np.flatnonzero((x.max(axis=1) >= 0) & (y.max(axis=1) >= 0) & (x.min(axis=1) < size) & (y.min(axis=1) < size))
    else:
        rows = np.zeros(0, dtype=np.int64)
    x0 = np.clip(np.floor(x[rows].min(axis=1)).astype(np.int64), 0, size - 1)
    x1 = np.clip(np.ceil(x[rows].max(axis=1)).astype(np.int64), 0, size - 1)
    y0 = np.clip(np.floor(y[rows].min(axis=1)).astype(np.int64), 0, size - 1)
    y1 = np.clip(np.ceil(y[rows].max(axis=1)).astype(np.int64), 0, size - 1)
    wide = x1 - x0 + 1
    count = wide * (y1 - y0 + 1)
    # Work through the triangles in batches, so a few large ones cannot ask for all the memory at once.
    batch = (np.cumsum(count) - count) // limit
    edges = np.concatenate(([0], np.flatnonzero(np.diff(batch)) + 1, [len(rows)])) if len(rows) else np.zeros(1, dtype=np.int64)
    for start, stop in zip(edges[:-1], edges[1:]):
        part = count[start:stop]
        which = np.repeat(np.arange(start, stop), part)
        inside = np.arange(int(part.sum())) - np.repeat(np.cumsum(part) - part, part)
        px = x0[which] + inside % wide[which]
        py = y0[which] + inside // wide[which]
        tri = rows[which]
        ax, ay, bx, by, cx, cy = x[tri, 0], y[tri, 0], x[tri, 1], y[tri, 1], x[tri, 2], y[tri, 2]
        sx, sy = px + 0.5, py + 0.5
        denominator = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        denominator = np.where(np.abs(denominator) < 1e-12, np.nan, denominator)
        first = ((by - cy) * (sx - cx) + (cx - bx) * (sy - cy)) / denominator
        second = ((cy - ay) * (sx - cx) + (ax - cx) * (sy - cy)) / denominator
        third = 1.0 - first - second
        hit = (first >= -1e-6) & (second >= -1e-6) & (third >= -1e-6)
        tri, first, second, third = tri[hit], first[hit], second[hit], third[hit]
        z = first * depth[tri, 0] + second * depth[tri, 1] + third * depth[tri, 2]
        flat = (py * size + px)[hit]
        order = np.lexsort((z, flat))
        if not len(order):
            continue
        pick = order[np.concatenate(([True], flat[order][1:] != flat[order][:-1]))]
        pick = pick[z[pick] < nearest[flat[pick]]]
        nearest[flat[pick]] = z[pick]
        owner[flat[pick]] = tri[pick]
        weights[flat[pick]] = np.stack((first[pick], second[pick], third[pick]), axis=1)
    return owner.reshape(size, size), weights.reshape(size, size, 3), nearest.reshape(size, size)


def barycentric(topology, tri, point):
    corners = topology.co[topology.tri[tri]]
    v0, v1, v2 = corners[..., 1, :] - corners[..., 0, :], corners[..., 2, :] - corners[..., 0, :], point - corners[..., 0, :]
    d00, d01, d11 = (v0 * v0).sum(-1), (v0 * v1).sum(-1), (v1 * v1).sum(-1)
    d20, d21 = (v2 * v0).sum(-1), (v2 * v1).sum(-1)
    denominator = np.maximum(d00 * d11 - d01 * d01, 1e-300)
    v = (d11 * d20 - d01 * d21) / denominator
    w = (d00 * d21 - d01 * d20) / denominator
    return np.stack((1.0 - v - w, v, w), axis=-1)


def sample_image(image, uv):
    """Bilinear lookup with repeat. Row 0 of `image` is v = 0."""
    height, width = image.shape[:2]
    x = uv[..., 0] * width - 0.5
    y = uv[..., 1] * height - 0.5
    x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = (x - x0)[..., None], (y - y0)[..., None]
    x1, y1 = (x0 + 1) % width, (y0 + 1) % height
    x0, y0 = x0 % width, y0 % height
    return (image[y0, x0] * (1 - fx) + image[y0, x1] * fx) * (1 - fy) + (image[y1, x0] * (1 - fx) + image[y1, x1] * fx) * fy


def strip_colors(topology, strip, tri_uv, image, tri_image=None):
    """Colour of every strip sample. `image` is one picture, or a list with `tri_image` naming one per triangle (-1: none)."""
    tri = np.where(strip.valid, strip.tri, 0)
    point = np.where(strip.valid[..., None], strip.point, 0.0)
    weights = barycentric(topology, tri, point)
    strip.bary = weights
    strip.uv = (tri_uv[tri] * weights[..., None]).sum(axis=-2)
    if tri_image is None:
        rgb = sample_image(image, strip.uv)
    else:
        which = np.where(strip.valid, tri_image[tri], -1)
        rgb = np.zeros(strip.uv.shape[:-1] + (3,))
        for index in np.unique(which[which >= 0]):
            picked = which == index
            rgb[picked] = sample_image(image[index], strip.uv[picked])
        strip.valid = strip.valid & (which >= 0)  # a face without a picture cannot be compared
    strip.rgb = np.where(strip.valid[..., None], rgb, 0.0).astype(np.float32)
    return strip.rgb


# ---------------------------------------------------------------------- texture boundary


def _filter(values, kernel, axis, wrap):
    radius = len(kernel) // 2
    pad = [(0, 0)] * values.ndim
    pad[axis] = (radius, radius)
    padded = np.pad(values, pad, mode="wrap" if wrap else "edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, len(kernel), axis=axis)
    return windows @ kernel


def _gauss(values, sigma, wrap_rows):
    radius = max(int(math.ceil(3.0 * sigma)), 1)
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    return _filter(_filter(values, kernel, 0, wrap_rows), kernel, 1, False)


FEATURE_REACH = 12  # samples over which the widest pattern measurement smears a boundary
FEATURE_NAMES = ("lightness", "red_green", "yellow_blue", "along_energy", "across_energy", "diagonal_energy", "fine_detail", "medium_detail", "coarse_detail")
OPPONENT = np.array(((0.2126, 0.7152, 0.0722), (0.5, -0.5, 0.0), (0.25, 0.25, -0.5)))


def strip_features(rgb, valid, closed):
    """Per-sample colour and pattern measurements. Axis 0 runs along the rail, axis 1 across it.

    Colour is lightness and two opponent axes of the encoded image values: cheap, and close
    enough to perceptual for comparing two sides of the same strip.
    """
    colour = np.asarray(rgb, dtype=np.float64) @ OPPONENT.T
    weight = valid.astype(np.float64)
    if not valid.all():
        fill = _gauss(colour * weight[..., None], 3.0, closed) / np.maximum(_gauss(weight, 3.0, closed), 1e-6)[..., None]
        colour = np.where(valid[..., None], colour, fill)
    light = colour[..., 0]
    soft = _gauss(light, 1.0, closed)
    along = (np.roll(soft, -1, axis=0) - np.roll(soft, 1, axis=0)) * 0.5
    if not closed:
        along[0], along[-1] = soft[1] - soft[0], soft[-1] - soft[-2]
    across = np.gradient(soft, axis=1)
    levels = [light, soft] + [_gauss(light, sigma, closed) for sigma in (2.0, 4.0)]
    bands = [np.abs(levels[i] - levels[i + 1]) for i in range(3)]
    return np.stack((colour[..., 0], colour[..., 1], colour[..., 2], along * along, across * across, along * across, *bands), axis=-1)


class Windows:
    """Sums of every feature and the valid count over any row window, cumulative across columns."""

    def __init__(self, features, valid, max_half_along, closed):
        weight = valid.astype(np.float64)[..., None]
        stacked = np.concatenate((features * weight, weight), axis=-1)
        self.rows, self.columns, self.count = features.shape
        self.pad = int(max_half_along)
        # Beyond an open end there is nothing: zero weight, so a window there is simply smaller.
        padded = np.pad(stacked, ((self.pad, self.pad), (0, 0), (0, 0)), mode="wrap" if closed else "constant")
        self.integral = np.zeros((padded.shape[0] + 1, self.columns + 1, stacked.shape[-1]))
        np.cumsum(padded, axis=0, out=self.integral[1:, 1:])
        np.cumsum(self.integral[1:, 1:], axis=1, out=self.integral[1:, 1:])

    def response(self, half_across, half_along):
        """Difference of window means across each column boundary: (rows, columns + 1, features), and its support.

        Value k at boundary b is the mean of feature k over the `half_across` columns after b
        minus the mean over the same number before it, both `2 * half_along + 1` rows long.
        """
        rows, columns, count = self.rows, self.columns, self.count
        response = np.zeros((rows, columns + 1, count))
        support = np.zeros((rows, columns + 1), dtype=bool)
        if columns < 2 * half_across:
            return response, support
        top = self.pad - half_along
        band = self.integral[top + 2 * half_along + 1:top + 2 * half_along + 1 + rows] - self.integral[top:top + rows]
        middle = band[:, half_across:columns - half_across + 1]
        before = middle - band[:, :columns - 2 * half_across + 1]
        after = band[:, 2 * half_across:] - middle
        full = (2 * half_along + 1) * half_across
        inner = slice(half_across, columns - half_across + 1)
        smaller = np.minimum(before[..., -1], after[..., -1])
        support[:, inner] = smaller >= 0.5 * full
        difference = after[..., :count] / np.maximum(after[..., -1:], 1.0) - before[..., :count] / np.maximum(before[..., -1:], 1.0)
        # A window with fewer samples is noisier by sqrt(full / samples); scale it back to the common noise.
        difference *= np.sqrt(smaller / full)[..., None]
        response[:, inner] = np.where(support[:, inner, None], difference, 0.0)
        return response, support


    def line_response(self, width, half_along, features):
        """Mean of a band `width` columns wide centred on each boundary minus the mean of the two bands beside it.

        This is what a thin line gives (a stitch, a piping, an outline): the two sides look the
        same and only the band between them differs. Only the listed features are measured.
        """
        rows, columns, count = self.rows, self.columns, len(features)
        half = max(width // 2, 1)
        response = np.zeros((rows, columns + 1, count))
        support = np.zeros((rows, columns + 1), dtype=bool)
        if columns < 6 * half:
            return response, support
        top = self.pad - half_along
        band = self.integral[top + 2 * half_along + 1:top + 2 * half_along + 1 + rows] - self.integral[top:top + rows]
        band = band[..., list(features) + [-1]]
        total = columns - 6 * half + 1
        edges = [band[:, k * 2 * half:k * 2 * half + total] for k in range(4)]
        left, centre, right = edges[1] - edges[0], edges[2] - edges[1], edges[3] - edges[2]
        beside = left + right
        full = (2 * half_along + 1) * 2 * half
        smaller = np.minimum(centre[..., -1], 0.5 * beside[..., -1])
        inner = slice(3 * half, columns - 3 * half + 1)
        support[:, inner] = (smaller >= 0.5 * full) & (np.minimum(left[..., -1], right[..., -1]) >= 0.25 * full)
        difference = centre[..., :count] / np.maximum(centre[..., -1:], 1.0) - beside[..., :count] / np.maximum(beside[..., -1:], 1.0)
        difference *= np.sqrt(smaller / full)[..., None]
        response[:, inner] = np.where(support[:, inner, None], difference, 0.0)
        return response, support


def _spread(values, limit=20000):
    """Typical size of background fluctuation per feature, from a thinned sample."""
    thin = values[::max(len(values) // limit, 1)]
    return 1.4826 * np.median(np.abs(thin - np.median(thin, axis=0)), axis=0)


def _spread_where(values, seen, limit=20000):
    """`_spread` over the cells of a (rows, columns, features) array that `seen` marks, without copying them all."""
    cells = np.flatnonzero(seen)
    return _spread(values.reshape(-1, values.shape[-1])[cells[::max(len(cells) // limit, 1)]], limit)


LINE_WIDTHS = (2, 4)  # samples across a thin line
LINE_FEATURES = (0, 1, 2, 4)  # a thin line shows in colour and as a burst of change across the rail


def texture_score(features, valid, closed, scales, line_widths=LINE_WIDTHS):
    """How clearly the texture changes at each column boundary, in units of the strip's own background.

    Two kinds of change are looked for: the two sides differ (a boundary), or a thin band
    differs from both sides (a thin line). Every measurement is divided by its typical size
    in this strip and the clearest one counts: one cue that changes plainly is a boundary
    even if eight others do not move. Returns the score and where it is defined.
    """
    usable = [(across, along) for across, along in scales if 2 * across + 2 <= features.shape[1] and (closed or 2 * along + 1 <= features.shape[0])]
    empty = np.zeros((features.shape[0], features.shape[1] + 1))
    if not usable or not valid.any():
        return empty, empty.astype(bool)
    windows = Windows(features, valid, max(along for _, along in usable), closed)
    # No feature may be judged against a background quieter than what an 8-bit image can show.
    floor = 1e-4 * np.abs(features[valid]).mean(axis=0) + 1e-9
    floor[:min(3, len(floor))] = np.maximum(floor[:3], 0.25 / 255.0)
    best, support = empty.copy(), np.ones(empty.shape, dtype=bool)
    for half_across, half_along in usable:
        response, seen = windows.response(half_across, half_along)
        if not seen.any():
            return empty, empty.astype(bool)
        scale = np.maximum(_spread_where(response, seen), floor)
        np.abs(response, out=response)
        response /= scale
        np.maximum(best, response.max(axis=-1), out=best)
        support &= seen
    half_along = max(along for _, along in usable)
    for width in line_widths:
        response, seen = windows.line_response(width, half_along, LINE_FEATURES)
        if not seen.any():
            continue
        scale = np.maximum(_spread_where(response, seen), floor[list(LINE_FEATURES)])
        np.abs(response, out=response)
        response /= scale
        np.maximum(best, np.where(seen, response.max(axis=-1), 0.0), out=best)
    if not support.any():
        return empty, support
    picked = best[support]
    baseline = float(np.median(picked[::max(len(picked) // 20000, 1)]))
    spread = float(_spread(picked[:, None] - baseline)[0])
    return np.where(support, (best - baseline) / max(spread, 1e-9), 0.0), support


class Track:
    """A line found in a strip: one fractional column position per supported row."""

    def __init__(self, rows, positions, strengths, evidence):
        order = np.argsort(rows)
        self.rows = np.asarray(rows, dtype=np.int64)[order]
        self.positions = np.asarray(positions, dtype=np.float64)[order]
        self.strengths = np.asarray(strengths, dtype=np.float64)[order]
        self.evidence = float(evidence)

    def __len__(self):
        return len(self.rows)


_RESTART = -100
_BLOCKED = -1e9


def _best_paths(value):
    """Best running sum of `value` over paths that go down a row and at most one column sideways.

    A path may start anywhere, so a running sum never carries a loss forward. Returns the
    sums and, per cell, the column step back to the previous row (`_RESTART` where it began).
    """
    rows, columns = value.shape
    total = np.empty_like(value)
    back = np.empty(value.shape, dtype=np.int8)
    steps = np.array((0, -1, 1), dtype=np.int8)  # straight on wins ties
    padded = np.full(columns + 2, -np.inf)
    index = np.arange(columns)
    previous = np.zeros(columns)
    for row in range(rows):
        padded[1:-1] = previous
        stack = np.stack((padded[1:-1], padded[:-2], padded[2:]))
        choice = stack.argmax(axis=0)
        best = stack[choice, index]
        fresh = best <= 0.0
        total[row] = value[row] + np.where(fresh, 0.0, best)
        back[row] = np.where(fresh, _RESTART, steps[choice])
        previous = total[row]
    return total, back


def trace_lines(score, support, closed, drift, evidence, block, window, shadow, max_lines=6):
    """Lines of `score` that run along axis 0, strongest first.

    One row says little: a weak boundary shows only because it stays in place for a long way.
    So evidence is summed along a path. Each row adds `score - drift`, measured in windows of
    `window` rows (rows closer than that are not independent looks). A line is kept when its
    sum reaches `evidence`: a crisp edge needs about one window, a faint one many.
    Rows are grouped in blocks of `block` to keep the search short.
    """
    rows, columns = score.shape
    starts = np.arange(0, rows, block)
    size = np.diff(np.append(starts, rows))[:, None].astype(np.float64)
    count = np.add.reduceat(support.astype(np.float64), starts, axis=0)
    mean = np.add.reduceat(np.where(support, score, 0.0), starts, axis=0) / np.maximum(count, 1.0)
    usable = count >= 0.5 * size
    value = np.where(usable, (mean - drift) * size / float(window), _BLOCKED)
    blocks = len(starts)
    tiled = np.concatenate((value, value)) if closed else value
    first_seen = np.argmax(usable, axis=1)
    last_seen = columns - 1 - np.argmax(usable[:, ::-1], axis=1)
    tracks = []
    for _ in range(max_lines):
        total, back = _best_paths(tiled)
        row, column = np.unravel_index(int(np.argmax(total)), total.shape)
        if total[row, column] < evidence:
            break
        path_rows, path_columns = [row], [column]
        while back[row, column] != _RESTART:
            column += int(back[row, column])
            row -= 1
            path_rows.append(row)
            path_columns.append(column)
        path_rows, path_columns = np.array(path_rows[::-1]), np.array(path_columns[::-1])
        if len(path_rows) > blocks:  # went round a closed strip more than once: keep its best single turn
            gain = np.concatenate(([0.0], np.cumsum(tiled[path_rows, path_columns])))
            first = int(np.argmax(gain[blocks:] - gain[:-blocks]))
            path_rows, path_columns = path_rows[first:first + blocks], path_columns[first:first + blocks]
        own = path_rows % blocks
        gain = tiled[path_rows, path_columns].copy()
        level = mean[own, path_columns]
        at_edge = (path_columns <= first_seen[own] + 1) | (path_columns >= last_seen[own] - 1)
        for offset in range(-shadow, shadow + 1):
            near = np.clip(path_columns + offset, 0, columns - 1)
            tiled[own, near] = _BLOCKED
            if closed:
                tiled[own + blocks, near] = _BLOCKED
        # Position inside the block: the peak of a parabola through the three block means around it.
        left = mean[own, np.maximum(path_columns - 1, 0)]
        right = mean[own, np.minimum(path_columns + 1, columns - 1)]
        bend = left - 2.0 * level + right
        shift = np.where(bend < -1e-12, 0.5 * (left - right) / np.where(bend < -1e-12, bend, 1.0), 0.0)
        position = path_columns + np.clip(shift, -0.5, 0.5)
        # A stretch where the line is not there on its own is not reported, even if the path bridged it.
        span = max(int(round(window / block)), 1)
        padded = np.pad(level, (span // 2, span - 1 - span // 2), mode="edge")
        local = np.convolve(padded, np.ones(span) / span, mode="valid")
        kept = (local >= 0.5 * drift) & ~at_edge
        gained = float(gain[kept].sum())
        if gained < evidence:
            continue
        unrolled = path_rows * block + 0.5 * (size[own, 0] - 1.0)  # block centres in rows, counted without wrapping
        row_list, position_list = [], []
        for k in np.flatnonzero(kept):
            first_row = int(path_rows[k] * block)
            inside = np.arange(first_row, first_row + int(size[own[k], 0]))
            row_list.append(inside)
            position_list.append(np.interp(inside, unrolled, position))
        track_rows = np.concatenate(row_list) % rows
        track_positions = np.concatenate(position_list)
        nearest = np.clip(np.rint(track_positions).astype(np.int64), 0, columns - 1)
        seen = support[track_rows, nearest]
        if not seen.any():
            continue
        tracks.append(Track(track_rows[seen], track_positions[seen], score[track_rows[seen], nearest[seen]], gained))
    return tracks


def lab_from_srgb(rgb):
    rgb = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    matrix = np.array(((0.4124564, 0.3575761, 0.1804375), (0.2126729, 0.7151522, 0.0721750), (0.0193339, 0.1191920, 0.9503041)))
    xyz = linear @ matrix.T / np.array((0.95047, 1.0, 1.08883))
    f = np.where(xyz > 216 / 24389, np.cbrt(xyz), (24389 / 27 * xyz + 16) / 116)
    return np.stack((116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])), axis=-1)


def side_contrast(strip, features, track, half_across, line_half=2):
    """Mean colour and pattern on the two sides of a track (minus side first) and in the thin band on it."""
    base = np.floor(track.positions).astype(np.int64)
    offsets = np.arange(1, half_across + 1)
    columns = features.shape[1]
    before = np.clip(base[:, None] - offsets, 0, columns - 1)
    after = np.clip(base[:, None] + offsets - 1, 0, columns - 1)
    on = np.clip(np.rint(track.positions).astype(np.int64)[:, None] + np.arange(-line_half, line_half), 0, columns - 1)
    rows = track.rows[:, None]
    minus, plus = features[rows, before].mean(axis=(0, 1)), features[rows, after].mean(axis=(0, 1))
    lab_minus = lab_from_srgb(strip.rgb[rows, before].mean(axis=(0, 1)))
    lab_plus = lab_from_srgb(strip.rgb[rows, after].mean(axis=(0, 1)))
    lab_on = lab_from_srgb(strip.rgb[rows, on].mean(axis=(0, 1)))
    pattern = {}
    for name, index in (("along_rail", 3), ("across_rail", 4), ("fine", 6), ("medium", 7), ("coarse", 8)):
        pattern[name] = float(math.log((plus[index] + 1e-9) / (minus[index] + 1e-9)))
    return {
        "delta_e": float(np.linalg.norm(lab_plus - lab_minus)),
        "line_delta_e": float(np.linalg.norm(lab_on - 0.5 * (lab_minus + lab_plus))),
        "lab_minus_side": [float(v) for v in lab_minus], "lab_plus_side": [float(v) for v in lab_plus], "lab_on_line": [float(v) for v in lab_on],
        "pattern_log_ratio": pattern, "pattern_change": float(max(abs(v) for v in pattern.values())),
    }


def _running(values, half, reducer):
    """`reducer` over a window of `2 * half + 1` neighbours along axis 0, shrinking at the two ends."""
    padded = np.concatenate((np.repeat(values[:1], half, axis=0), values, np.repeat(values[-1:], half, axis=0)))
    return reducer(np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1, axis=0), axis=-1)


def thin_line_middle(strip, track, half_across, half_along):
    """Positions of a track moved onto the middle of the thin line it may be following.

    The tracer scores a change between two windows, and a thin line has two of them, one on each
    flank: the path it returns hops between the flanks. The middle is where the colour, averaged
    along the line, is farthest from the colour of the two sides.
    """
    if len(track) < 3:
        return track.positions
    guide = np.rint(_running(track.positions, half_along, np.median)).astype(np.int64)
    offsets = np.arange(-half_across, half_across + 1)
    columns = np.clip(guide[:, None] + offsets, 0, strip.rgb.shape[1] - 1)
    rows = track.rows[:, None]
    seen = strip.valid[rows, columns]
    lab = _running(np.where(seen[..., None], lab_from_srgb(strip.rgb[rows, columns]), 0.0), half_along, np.mean)
    cover = _running(seen.astype(np.float64), half_along, np.mean)
    lab = lab / np.maximum(cover, 1e-9)[..., None]
    sides = 0.5 * (lab[:, :2].mean(axis=1) + lab[:, -2:].mean(axis=1))
    apart = np.where(cover > 0.5, np.linalg.norm(lab - sides[:, None], axis=2), 0.0)
    weight = np.maximum(apart - 0.5 * apart.max(axis=1, keepdims=True), 0.0)
    total = weight.sum(axis=1)
    found = total > 0
    return np.where(found, guide + (weight * offsets).sum(axis=1) / np.maximum(total, 1e-300) + 0.5, track.positions)


# ----------------------------------------------------------------------------- pipeline

SCALES = ((2, 6), (4, 12), (8, 24))  # (samples across, samples along) of each comparison window
OPTIONS = {
    "min_angle_degrees": 12.0,   # weakest form line, total turning of its band
    "step": None,                # sample spacing; default max(2 texels, diagonal / 2500)
    "corridor": None,            # half width searched around a form line; default 50 steps
    "feature_width": None,       # widest soft fold still treated as one line; default 0.6 corridor
    "min_rail_length": None,     # default 1.25 corridor
    "tolerance": None,           # offsets inside it count as coincident; default 3 steps
    "max_strips": 200,
    "drift": 1.5,                # a texture line must beat the strip's background by this much on average
    "evidence": 12.0,            # and collect this much over its length, counted in comparison windows
    "min_delta_e": 1.0, "min_pattern_change": 0.4,
}


def texel_size(topology, tri_uv, image, tri_image=None):
    """Median size of one image pixel on the surface, or None when no face has both area and a picture."""
    edge_a, edge_b = tri_uv[:, 1] - tri_uv[:, 0], tri_uv[:, 2] - tri_uv[:, 0]
    uv_area = 0.5 * np.abs(edge_a[:, 0] * edge_b[:, 1] - edge_a[:, 1] * edge_b[:, 0])
    usable = topology.valid & (uv_area > 1e-14)
    if tri_image is None:
        pixels = np.full(len(uv_area), float(image.shape[0] * image.shape[1]))
    else:
        sizes = np.array([float(item.shape[0] * item.shape[1]) for item in image] + [1.0])
        pixels = sizes[tri_image]
        usable &= tri_image >= 0
    if not usable.any():
        return None
    return float(np.median(np.sqrt(topology.area[usable] / (uv_area[usable] * pixels[usable]))))


def uv_seam_edges(topology, tri_uv, tri_image=None, tolerance=1e-6):
    """Per half-edge: the two faces that share it disagree about its UV coordinates (or use different pictures)."""
    half_edge = np.arange(len(topology.twin))
    twin = np.maximum(topology.twin, 0)
    start = tri_uv[half_edge // 3, half_edge % 3]
    end = tri_uv[half_edge // 3, (half_edge + 1) % 3]
    other_start = tri_uv[twin // 3, twin % 3]
    other_end = tri_uv[twin // 3, (twin + 1) % 3]
    split = (np.abs(start - other_end).max(axis=1) > tolerance) | (np.abs(end - other_start).max(axis=1) > tolerance)
    if tri_image is not None:
        split |= tri_image[half_edge // 3] != tri_image[twin // 3]
    return split & (topology.twin >= 0)


def find_tracks(strip, settings, scales=SCALES):
    """Texture boundaries in a coloured strip, strongest first, with the contrast across each."""
    features = strip_features(strip.rgb, strip.valid, strip.closed)
    score, support = texture_score(features, strip.valid, strip.closed, scales)
    strip.score = score
    smallest_along = min(along for _, along in scales)
    largest_along = max(along for _, along in scales)
    largest_across = max(across for across, _ in scales)
    tracks = trace_lines(score, support, strip.closed, settings["drift"], settings["evidence"],
                         block=max(2 * smallest_along // 3, 1), window=2 * largest_along + 1, shadow=largest_across + FEATURE_REACH)
    accepted = []
    for track in tracks:
        # A thin line: seen from its middle, the band on the track stands out and the two sides are alike.
        traced = track.positions
        track.positions = thin_line_middle(strip, track, largest_across, smallest_along)
        contrast = side_contrast(strip, features, track, largest_across)
        thin = contrast["line_delta_e"] >= max(2.0 * contrast["delta_e"], settings["min_delta_e"]) and contrast["pattern_change"] < settings["min_pattern_change"]
        if not thin:
            track.positions = traced
            contrast = side_contrast(strip, features, track, largest_across)
        track.contrast = contrast
        track.kind = "thin_line" if thin else "boundary"
        if thin or contrast["delta_e"] >= settings["min_delta_e"] or contrast["pattern_change"] >= settings["min_pattern_change"]:
            accepted.append(track)
    strip.rejected_tracks = len(tracks) - len(accepted)
    return accepted


def crossed_rails(strip, rail_of_half_edge, own_index):
    """Other rails met by the strip: rail index -> (rows, signed distance, half-edges), one hit per row."""
    lines = {}
    if not len(strip.event_row):
        return lines
    rail = rail_of_half_edge[strip.event_half_edge]
    for index in np.unique(rail[(rail >= 0) & (rail != own_index)]):
        picked = rail == index
        rows, distance, half_edge = strip.event_row[picked], strip.event_distance[picked], strip.event_half_edge[picked]
        order = np.lexsort((np.abs(distance), rows))
        rows, distance, half_edge = rows[order], distance[order], half_edge[order]
        first = np.concatenate(([True], rows[1:] != rows[:-1]))
        lines[int(index)] = (rows[first], distance[first], half_edge[first])
    return lines


def _segments(rows, total, closed, spacing, offset, tolerance):
    """Runs of stations by state. Unsupported stations are their own state, never bridged."""
    state = np.zeros(total, dtype=np.int8)
    value = np.full(total, np.nan)
    value[rows] = offset
    state[rows] = np.where(np.abs(offset) <= tolerance, 1, np.where(offset > 0, 2, 3))
    names = ("no_texture_line", "coincident", "texture_toward_plus", "texture_toward_minus")
    bounds = np.concatenate(([0], np.flatnonzero(np.diff(state)) + 1, [total]))
    result = []
    for start, end in zip(bounds[:-1], bounds[1:]):
        item = {"state": names[state[start]], "arc": [float(start * spacing), float(end * spacing)], "length": float((end - start) * spacing)}
        if state[start]:
            item["offset"] = [float(np.nanmin(value[start:end])), float(np.nanmax(value[start:end]))]
        result.append(item)
    if closed and len(result) > 1 and result[0]["state"] == result[-1]["state"]:
        tail = result.pop()
        result[0]["arc"] = [tail["arc"][0] - total * spacing, result[0]["arc"][1]]
        result[0]["length"] += tail["length"]
        if "offset" in tail:
            result[0]["offset"] = [min(result[0]["offset"][0], tail["offset"][0]), max(result[0]["offset"][1], tail["offset"][1])]
    return result


def measure(strip, track, tolerance, form_rows=None, form_distance=None):
    """Signed distance from a form line to a texture track at every station both have."""
    rows, texture = track.rows, strip.distance_at(track.positions)
    total = strip.tri.shape[0]
    if form_rows is None:
        form, form_total = strip.rail.middle[strip.edge[rows]], total
    else:
        lookup = np.full(total, np.nan)
        lookup[form_rows] = form_distance
        form, form_total = lookup[rows], len(form_rows)
    keep = ~np.isnan(form)
    rows, offset = rows[keep], (texture - form)[keep]
    if not len(rows):
        return None
    return {
        "rows": rows, "offset": offset, "form_distance": form[keep],
        "stations": int(len(rows)), "covered_length": float(len(rows) * strip.station_spacing),
        "form_fraction": float(len(rows) / max(form_total, 1)), "texture_fraction": float(len(rows) / len(track)),
        "min": float(offset.min()), "max": float(offset.max()), "median": float(np.median(offset)),
        "coincident_fraction": float((np.abs(offset) <= tolerance).mean()),
        "segments": _segments(rows, total, strip.closed, strip.station_spacing, offset, tolerance) if form_rows is None else None,
    }


def mesh_facts(topology):
    """What the scans know about the mesh they read."""
    return {"triangles": int(len(topology.tri)), "welded_vertices": topology.welded_count, "open_border_edges": int(topology.border.sum()),
            "nonmanifold_edges": topology.nonmanifold_edges, "flipped_neighbour_pairs": topology.flipped_pairs, "diagonal": topology.diagonal}


def analyse(co, tri, tri_poly, tri_uv, image, options=None, clock=None, deadline=None, rail_filter=None, tri_image=None, triangle_mask=None,
            topology=None):
    """Find form lines, texture boundaries beside them and the signed surface distance between the two.

    `image` is one RGB picture (row 0 at v = 0), or a list with `tri_image` naming one per
    triangle. `triangle_mask` limits the form lines to a region. `rail_filter` chooses which
    of them get a strip of their own; the rest stay known, so a texture line beside a chosen
    form line is still given to the form line it runs nearest to.
    `clock` and `deadline` stop the search early: what was examined by then is still reported.
    A `topology` built from the same arrays may be handed in to save building it again.
    """
    settings = dict(OPTIONS)
    settings.update({key: value for key, value in (options or {}).items() if value is not None})
    topology = topology or Topology(co, tri, tri_poly)
    diagonal = topology.diagonal
    tri_uv = np.asarray(tri_uv, dtype=np.float64)
    tri_image = None if tri_image is None else np.asarray(tri_image, dtype=np.int64)
    texel = texel_size(topology, tri_uv, image, tri_image)
    step = settings["step"] or max(2.0 * (texel or 0.0), diagonal / 2500.0)
    corridor = settings["corridor"] or 50.0 * step
    reach = settings["feature_width"] or 0.6 * corridor
    tolerance = settings["tolerance"] or 3.0 * step
    min_length = settings["min_rail_length"] or 1.25 * corridor
    rails = find_rails(topology, reach, settings["min_angle_degrees"], min_length=min_length, triangle_mask=triangle_mask)
    seam = uv_seam_edges(topology, tri_uv, tri_image)
    for rail in rails:
        rail.uv_seam_fraction = float(rail.lengths[seam[rail.half_edges]].sum() / max(rail.length, 1e-300))
    for rail in rails:
        rail.chosen = rail_filter is None or bool(rail_filter(rail))
    rail_of_half_edge = np.full(len(topology.twin), -1, dtype=np.int64)
    edge_length = np.zeros(len(topology.twin))
    for rail in rails:
        for half_edges in (rail.half_edges, topology.twin[rail.half_edges]):
            rail_of_half_edge[half_edges] = rail.index
            edge_length[half_edges] = rail.lengths
        rail.seen = np.zeros(len(rail.half_edges), dtype=bool)
        rail.strip = None
    position_in_rail = np.zeros(len(topology.twin), dtype=np.int64)
    for rail in rails:
        position_in_rail[rail.half_edges] = np.arange(len(rail.half_edges))
        position_in_rail[topology.twin[rail.half_edges]] = np.arange(len(rail.half_edges))
    pairs, strips, timed_out = [], 0, False
    for rail in rails:
        if not rail.chosen:
            continue
        if rail_filter is None and float(rail.lengths[rail.seen].sum()) >= 0.8 * rail.length:
            continue  # a strip of a longer rail already shows the surface on both sides of this one
        if strips >= settings["max_strips"] or (deadline is not None and clock() > deadline):
            timed_out = deadline is not None and clock() > deadline
            break
        strip = build_strip(topology, rail, step, corridor)
        strip_colors(topology, strip, tri_uv, image, tri_image)
        rail.strip = strip
        strips += 1
        others = crossed_rails(strip, rail_of_half_edge, rail.index)
        for index, (rows, distance, half_edge) in others.items():
            near = np.abs(distance) <= 0.5 * corridor
            edges, counts = np.unique(half_edge[near], return_counts=True)
            covered = counts * strip.station_spacing >= 0.5 * edge_length[edges]
            rails[index].seen[position_in_rail[edges[covered]]] = True
        for track in find_tracks(strip, settings):
            track.points = strip.point_at(track.rows, track.positions)
            own = measure(strip, track, tolerance)
            pairs.append({"rail": rail, "strip": strip, "track": track, "measure": own, "seed": True})
            for index, (rows, distance, _) in others.items():
                beside = measure(strip, track, tolerance, rows, distance)
                if beside is not None and beside["stations"] >= 0.25 * len(track):
                    pairs.append({"rail": rails[index], "strip": strip, "track": track, "measure": beside, "seed": False})
    # One texture line can be seen from several strips. Group what is the same line in space,
    # then pair it with the form line that accompanies it the longest; ties go to the nearest.
    radius = 3.0 * step
    groups = []
    for pair in pairs:
        track = pair["track"]
        if not hasattr(track, "group"):
            points = track.points[~np.isnan(track.points).any(axis=1)]
            keys = np.floor(points / radius).astype(np.int64)
            for group in groups:
                if len(points) and sum(1 for key in map(tuple, keys) if key in group["cells"]) >= 0.5 * len(points):
                    track.group = group
                    break
            else:
                cells = set()
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            cells.update(map(tuple, keys + (dx, dy, dz)))
                track.group = {"cells": cells, "pairs": []}
                groups.append(track.group)
        track.group["pairs"].append(pair)
    findings = []
    for group in groups:
        # One view per form line: its own strip measures it directly, another strip only where it crosses.
        views = {}
        for pair in group["pairs"]:
            held = views.get(pair["rail"].index)
            if held is None or (pair["seed"], pair["measure"]["stations"]) > (held["seed"], held["measure"]["stations"]):
                views[pair["rail"].index] = pair
        fullest = max(pair["measure"]["texture_fraction"] for pair in views.values())
        ranked = sorted(views.values(), key=lambda pair: (pair["measure"]["texture_fraction"] < 0.8 * fullest, abs(pair["measure"]["median"])))
        findings.append(dict(ranked[0], alternates=ranked[1:]))
    findings.sort(key=lambda item: -item["measure"]["covered_length"] * (1.0 + (item["measure"]["max"] - item["measure"]["min"]) / tolerance))
    return {
        "settings": {"step": step, "corridor": corridor, "feature_width": reach, "tolerance": tolerance, "min_rail_length": min_length,
                     "min_angle_degrees": settings["min_angle_degrees"], "texel_size": texel},
        "mesh": mesh_facts(topology),
        "rails": rails, "strips": strips, "timed_out": timed_out, "findings": findings, "topology": topology, "tri_uv": tri_uv,
        "rails_without_strip": sum(1 for rail in rails if rail.chosen and rail.strip is None),
    }


# ------------------------------------------------------------------------------- report


def relation(measure, track_rows, tolerance):
    """Plain description of how the two lines run. Facts only: no judgement about which one is right."""
    spread = measure["max"] - measure["min"]
    if measure["coincident_fraction"] >= 0.9:
        return "coincident"
    if spread <= 2.0 * tolerance:
        return "parallel_offset"
    if measure["coincident_fraction"] >= 0.1:
        return "meets_and_departs"
    return "varying_offset"


def line_points(strip, rows, boundary, limit=400):
    """World points of a line given as one column boundary per row, thinned to at most `limit`."""
    order = np.argsort(rows)
    rows, boundary = np.asarray(rows)[order], np.asarray(boundary, dtype=np.float64)[order]
    keep = np.unique(np.linspace(0, len(rows) - 1, min(limit, len(rows))).astype(np.int64)) if len(rows) else np.zeros(0, dtype=np.int64)
    points = strip.point_at(rows[keep], boundary[keep])
    good = ~np.isnan(points).any(axis=1)
    return rows[keep][good], points[good]


def form_boundary(strip, measure):
    """Column boundary of the form line at the measured rows."""
    return strip.side_samples + measure["form_distance"] / strip.step


def summarise(result, max_findings=12, max_stations=12):
    """JSON-ready description of what `analyse` found. Lengths stay in the units of the coordinates."""
    topology, tri_uv = result["topology"], result["tri_uv"]
    tolerance = result["settings"]["tolerance"]
    rails = result["rails"]
    with_line, beside_line = {}, {}
    findings = []
    for number, item in enumerate(result["findings"]):
        rail, strip, track, measure = item["rail"], item["strip"], item["track"], item["measure"]
        with_line.setdefault(rail.index, []).append(number)
        for other in item["alternates"]:
            beside_line.setdefault(other["rail"].index, []).append(number)
        if number >= max_findings:
            continue
        rows, offset = measure["rows"], measure["offset"]
        position = dict(zip(track.rows.tolist(), track.positions.tolist()))
        texture_at = np.array([position[int(row)] for row in rows])
        form_at = form_boundary(strip, measure)
        picked = np.unique(np.linspace(0, len(rows) - 1, min(max_stations, len(rows))).astype(np.int64))
        # Always include the stations where the two lines are farthest apart and closest.
        picked = np.unique(np.concatenate((picked, [int(np.argmax(np.abs(offset))), int(np.argmin(np.abs(offset)))])))
        triangle, point = strip.address_at(rows[picked], texture_at[picked])
        weights = barycentric(topology, np.maximum(triangle, 0), np.nan_to_num(point))
        uv = (tri_uv[np.maximum(triangle, 0)] * weights[..., None]).sum(axis=-2)
        form_point = strip.point_at(rows[picked], form_at[picked])
        texture_point = strip.point_at(rows[picked], texture_at[picked])
        stations = []
        for k, index in enumerate(picked):
            if triangle[k] < 0:
                continue
            stations.append({
                "arc": float(strip.arc[rows[index]]), "offset": float(offset[index]),
                "form_point": [float(v) for v in form_point[k]], "texture_point": [float(v) for v in texture_point[k]],
                "triangle": int(triangle[k]), "polygon": int(topology.tri_poly[triangle[k]]),
                "barycentric": [float(v) for v in weights[k]], "uv": [float(v) for v in uv[k]],
            })
        described = rail.describe()
        contrast = track.contrast
        segments = _segments(rows, strip.tri.shape[0], strip.closed, strip.station_spacing, offset, tolerance)
        if not item["seed"]:  # stations of another line's strip where this form line is absent say nothing about the texture
            segments = [segment for segment in segments if segment["state"] != "no_texture_line"]
        findings.append({
            "id": number,
            "relation": relation(measure, track.rows, tolerance),
            "form_line": {"index": rail.index, "kind": described["kind"], "closed": described["closed"], "length": described["length"],
                          "angle_degrees": described["angle_degrees"]["median"], "soft_fold_width": described["band_width"],
                          "uv_seam_fraction": getattr(rail, "uv_seam_fraction", 0.0)},
            "texture_line": {"kind": track.kind, "evidence": track.evidence, "strength": float(np.median(track.strengths)),
                             "delta_e": contrast["delta_e"], "line_delta_e": contrast["line_delta_e"], "pattern_change": contrast["pattern_change"],
                             "lab_minus_side": contrast["lab_minus_side"], "lab_plus_side": contrast["lab_plus_side"]},
            "offset": {"min": measure["min"], "median": measure["median"], "max": measure["max"], "tolerance": tolerance,
                       "coincident_fraction": measure["coincident_fraction"], "measured_length": measure["covered_length"],
                       "form_line_fraction": measure["form_fraction"], "plus_side": [float(v) for v in strip.plus_direction],
                       "measured_along_form_line": strip.rail.index},
            "segments": segments,
            "stations": stations,
            "other_form_lines": [{"index": other["rail"].index, "kind": other["rail"].describe()["kind"],
                                  "offset_median": other["measure"]["median"], "offset_min": other["measure"]["min"], "offset_max": other["measure"]["max"],
                                  "measured_length": other["measure"]["covered_length"]} for other in item["alternates"][:4]],
        })
    form_lines = []
    for rail in rails:
        described = rail.describe()
        if rail.index in with_line:
            state = "texture_line_found"
        elif rail.index in beside_line:
            state = "texture_line_nearer_another_form_line"
        elif not rail.chosen:
            state = "not_chosen"
        elif rail.strip is not None:
            state = "no_texture_line_in_corridor"
        elif float(rail.lengths[rail.seen].sum()) >= 0.8 * rail.length:
            state = "seen_beside_a_longer_line_no_texture_line"
        else:
            state = "not_examined"
        form_lines.append({"index": rail.index, "kind": described["kind"], "closed": described["closed"], "length": described["length"],
                           "angle_degrees": described["angle_degrees"]["median"], "soft_fold_width": described["band_width"],
                           "uv_seam_fraction": getattr(rail, "uv_seam_fraction", 0.0),
                           "middle": [float(v) for v in rail.points[len(rail.points) // 2]], "state": state, "findings": with_line.get(rail.index, beside_line.get(rail.index, []))})
    states = {}
    for line in form_lines:
        states[line["state"]] = states.get(line["state"], 0) + 1
    return {
        "settings": result["settings"], "mesh": result["mesh"],
        "form_lines": {"count": len(rails), "by_state": states, "listed": form_lines},
        "findings": findings, "findings_total": len(result["findings"]),
        "complete": not result["timed_out"] and states.get("not_examined", 0) == 0,
        "stopped_by_time_limit": bool(result["timed_out"]),
    }

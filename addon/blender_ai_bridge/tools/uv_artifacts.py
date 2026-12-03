# SPDX-License-Identifier: GPL-3.0-or-later
"""CPU PNG diagnostics for an explicitly named authored UV layer."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import struct
import zlib

import numpy as np

from .contract import _error, _request, _result
from .uv_metrics import READ_ONLY, _authored_uv_source, _triangle_areas
from .vision_contract import envelope

MAX_TRIANGLES = 20000
MAX_RASTER_SAMPLES = 24000000
BACKGROUND = (23, 28, 38)
UNIT_FRAME = (66, 79, 100)
UV_EDGE = (230, 238, 251)
COLOR_STOPS = ((0.5, (59, 130, 246)), (1.0, (232, 237, 241)), (1.5, (249, 115, 22)))
UNDEFINED = (107, 114, 128)
OVERLAP = (214, 75, 190)
METRIC = "Relative UV area stretch per island"


def _uv_snapshot(mesh, layer):
    """Assign polygons to islands via real mesh edges with matching UV endpoints."""
    uv = [tuple(item.uv) for item in layer.data]
    if any(not math.isfinite(value) for point in uv for value in point):
        raise ValueError("The requested UV layer contains non-finite coordinates")
    parents = list(range(len(mesh.polygons)))
    edge_faces = {}
    segments = set()

    def find(index):
        while index != parents[index]:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for polygon in mesh.polygons:
        indices = tuple(polygon.loop_indices)
        for first, second in zip(indices, (*indices[1:], indices[0])):
            a, b = mesh.loops[first], mesh.loops[second]
            start, end = uv[first], uv[second]
            segments.add(tuple(sorted((start, end))))
            # Order by mesh endpoint, so reversed UVs along a seam do not join.
            endpoints = (start, end) if a.vertex_index < b.vertex_index else (end, start)
            neighbor = edge_faces.setdefault((a.edge_index, endpoints), polygon.index)
            root, other = find(polygon.index), find(neighbor)
            parents[max(root, other)] = min(root, other)
    islands = {}
    face_islands = [islands.setdefault(find(face), len(islands)) for face in range(len(parents))]
    return uv, segments, face_islands


def _measure(obj, mesh, uv, face_islands):
    # The authored tessellation handles concave n-gons and nonplanar faces.
    # Both areas use the same triangles and the existing world-area primitive.
    triangles = []
    faces = [{"face": index, "island": island, "uv_area": 0.0, "world_area": 0.0}
             for index, island in enumerate(face_islands)]
    world = {}
    matrix_world = obj.matrix_world
    vertices = mesh.vertices
    for tri in mesh.loop_triangles:
        for index in tri.vertices:
            if index not in world:
                world[index] = matrix_world @ vertices[index].co
        points = tuple(uv[index] for index in tri.loops)
        uv_area, world_area = _triangle_areas(points, tuple(world[index] for index in tri.vertices))
        if not math.isfinite(uv_area) or not math.isfinite(world_area):
            raise ValueError("The requested mesh has a non-finite triangle area")
        face = faces[tri.polygon_index]
        face["uv_area"] += uv_area
        face["world_area"] += world_area
        triangles.append((tri.polygon_index, points))

    islands = [{"island": index, "face_count": 0, "uv_area": 0.0, "world_area": 0.0}
               for index in range(max(face_islands) + 1)]
    for face in faces:
        island = islands[face["island"]]
        island["face_count"] += 1
        # A zero-world-area face has no finite local scale and contributes no
        # reference area. A face collapsed in UV still contributes world area.
        if face["world_area"] > 0:
            island["world_area"] += face["world_area"]
            island["uv_area"] += face["uv_area"]
    for island in islands:
        island["uv_per_world_area"] = (island["uv_area"] / island["world_area"]
                                       if island["world_area"] else None)
    for face in faces:
        world_area = face["world_area"]
        island_scale = islands[face["island"]]["uv_per_world_area"]
        face["relative_area_stretch"] = ((face["uv_area"] / world_area) / island_scale
                                         if world_area > 0 and island_scale else None)
    return triangles, faces, islands


def _layout_transform(uv, resolution):
    points = np.asarray(uv)
    low = np.minimum(points.min(axis=0), 0)
    high = np.maximum(points.max(axis=0), 1)
    center = (low + high) * 0.5
    span = float(max(high - low)) * 1.08
    return {"u_left": float(center[0] - span / 2),
            "v_top": float(center[1] + span / 2),
            "pixels_per_uv_unit": resolution / span,
            "pixel_coordinates": "top_left_pixel_edges_xy"}


def _project(uv, transform):
    u, v = np.asarray(uv, dtype=np.float64).T
    scale = transform["pixels_per_uv_unit"]
    return np.column_stack(((u - transform["u_left"]) * scale, (transform["v_top"] - v) * scale))


def _edge(a, b, x, y):
    return (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])


def _inside(a, b, x, y):
    edge = _edge(a, b, x, y)
    top_left = b[1] < a[1] or (b[1] == a[1] and b[0] > a[0])
    return (edge > 1e-10) | ((np.abs(edge) <= 1e-10) & top_left)


def _draw_segment(image, first, last, color):
    samples = max(1, math.ceil(max(abs(last - first)))) + 1
    x, y = np.floor(np.linspace(first, last, samples)).astype(int).T
    image[y, x] = color


def _stretch_color(ratio):
    if ratio is None:
        return UNDEFINED
    x, colors = zip(*COLOR_STOPS)
    return tuple(int(round(np.interp(ratio, x, channel))) for channel in zip(*colors))


def _rasterize(segments, triangles, faces, transform, resolution):
    layout = np.full((resolution, resolution, 3), BACKGROUND, dtype=np.uint8)
    heatmap = layout.copy()
    frame = _project(((0, 0), (1, 0), (1, 1), (0, 1)), transform)
    for index in range(4):
        _draw_segment(layout, frame[index], frame[(index + 1) % 4], UNIT_FRAME)
    for segment in sorted(segments):
        start, end = _project(segment, transform)
        _draw_segment(layout, start, end, UV_EDGE)

    claimed = np.zeros((resolution, resolution), dtype=bool)
    colors = [_stretch_color(face["relative_area_stretch"]) for face in faces]
    raster_samples = 0
    for index, points in triangles:
        screen = _project(points, transform)
        a, b, c = screen
        area = _edge(a, b, *c)
        if abs(area) <= 1e-10:
            continue
        if area < 0:
            b, c = c, b
        x0, y0 = np.ceil(screen.min(axis=0) - 0.5).astype(int)
        x1, y1 = np.floor(screen.max(axis=0) - 0.5).astype(int) + 1
        if x0 >= x1 or y0 >= y1:
            continue
        raster_samples += (x1 - x0) * (y1 - y0)
        if raster_samples > MAX_RASTER_SAMPLES:
            raise ValueError("UV raster work limit exceeded; request a lower resolution")
        x = np.arange(x0, x1)[None, :] + 0.5
        y = np.arange(y0, y1)[:, None] + 0.5
        inside = _inside(a, b, x, y) & _inside(b, c, x, y) & _inside(c, a, x, y)
        tiles = heatmap[y0:y1, x0:x1]
        occupied = claimed[y0:y1, x0:x1]
        tiles[inside & ~occupied] = colors[index]
        tiles[inside & occupied] = OVERLAP
        occupied |= inside
    return layout, heatmap


def _png(image, title, description):
    """Encode RGB8 with standard PNG chunks, without a Blender image datablock."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    height, width = image.shape[:2]
    rows = b"".join(b"\0" + row.tobytes() for row in image)
    return b"".join((
        b"\x89PNG\r\n\x1a\n",
        chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
        chunk(b"tEXt", b"Title\0" + title.encode("ascii")),
        chunk(b"tEXt", b"Description\0" + description.encode("ascii")),
        chunk(b"IDAT", zlib.compress(rows)),
        chunk(b"IEND", b""),
    ))


def inspect_uv_artifacts(object_id, uv_set, resolution=512):
    request_id = _request()
    source, failure = _authored_uv_source(object_id, uv_set, request_id)
    if failure is not None:
        return failure
    obj, mesh, layer = source
    triangle_count = len(mesh.loops) - 2 * len(mesh.polygons)
    if triangle_count > MAX_TRIANGLES:
        return _error("CAPABILITY_UNAVAILABLE", "Authored UV triangle work limit exceeded",
                      {"triangle_count": triangle_count, "max_triangles": MAX_TRIANGLES}, request_id)
    try:
        uv, segments, face_islands = _uv_snapshot(mesh, layer)
        mesh.calc_loop_triangles()
        triangles, faces, islands = _measure(obj, mesh, uv, face_islands)
        transform = _layout_transform(uv, resolution)
        layout, heatmap = _rasterize(segments, triangles, faces, transform, resolution)
    except ValueError as exc:
        return _error("CAPABILITY_UNAVAILABLE", str(exc), {}, request_id)

    description = "Face UV area / world area, divided by the island UV area / world area."
    data = {
        "object": obj.name,
        "mesh": mesh.name,
        "uv_layer": layer.name,
        "source": "authored_mesh",
        "island_method": "shared_mesh_edge_and_exact_uv_endpoints",
        "triangle_count": len(triangles),
        "faces": faces,
        "islands": islands,
        "metric": {"title": METRIC, "definition": description, "units": "ratio",
                   "scope": "area; independent of angular distortion and absolute texel density",
                   "world_area_units": "world_units_squared",
                   "colors": [{"ratio": ratio, "rgb": color} for ratio, color in COLOR_STOPS],
                   "colors_outside_stops": "clamped",
                   "undefined_rgb": UNDEFINED, "overlap_rgb": OVERLAP},
        "uv_to_pixel": transform,
        "images": [],
    }
    content = []
    for role, title, image, label in (
        ("uv_layout", "Authored UV layout", layout, "Authored polygon edges and UV 0-1 tile."),
        ("relative_area_stretch", METRIC, heatmap, description),
    ):
        png = _png(image, title, label)
        data["images"].append({"role": role, "title": title, "mime_type": "image/png",
                               "width": resolution, "height": resolution,
                               "content_index": len(content) + 1,
                               "sha256": hashlib.sha256(png).hexdigest()})
        content.append({"type": "image", "data": base64.b64encode(png).decode("ascii"), "mimeType": "image/png"})
    # Keep PNG bytes at the MCP content boundary. The envelope references each
    # image by its content index and SHA-256 without duplicating the encoded bytes.
    summary = {"uv_layer": layer.name, "images": data["images"], "metric": data["metric"]}
    content.insert(0, {"type": "text", "text": json.dumps(summary)})
    return _result(envelope(request_id, "complete", data, []), content)


TOOLS = {
    "inspect_uv_artifacts": {
        "fn": inspect_uv_artifacts,
        "description": "Return two inline PNGs from one explicitly named authored UV layer: polygon layout and relative area stretch per island. Scene read only; Edit Mode is refused.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "uv_set": {"type": "string", "minLength": 1},
                "resolution": {"type": "integer", "minimum": 64, "maximum": 1024, "default": 512},
            },
            "required": ["object_id", "uv_set"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

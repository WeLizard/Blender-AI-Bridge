# SPDX-License-Identifier: GPL-3.0-or-later
"""Local terrain heightmap assets and grid import.

Terrain assets are plain local images. Import builds a displaced grid mesh from
image luminance; there is no cloud terrain catalog or remote asset service.
"""

from __future__ import annotations

import math
from pathlib import Path

import bpy
import numpy as np

from .color_management import set_image_colorspace
from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

TERRAIN_ROOT = Path.home() / ".blender-ai-bridge" / "terrain"
TERRAIN_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr", ".bmp"}
MAX_ASSETS = 100
MAX_SUBDIVISIONS = 256
MAX_HEIGHT = 1000.0


def _safe_name(value, fallback):
    name = "".join(character if (character.isalnum() or character in "._ -") else "_" for character in str(value or "")).strip(" .")
    return (name or fallback)[:64]


def _image_size(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = (int(value) for value in image.size)
        channels = int(image.channels)
    finally:
        bpy.data.images.remove(image)
    return width, height, channels


def list_terrain_assets(directory="", limit=100):
    request_id = _request()
    root = Path(str(directory or TERRAIN_ROOT)).expanduser().resolve()
    limit = max(1, min(int(limit or 100), MAX_ASSETS))
    if not root.is_dir():
        data = {
            "directory": str(root),
            "exists": False,
            "count": 0,
            "total": 0,
            "assets": [],
            "errors": [],
            "local_only": True,
            "note": "Terrain assets are local heightmap images; no cloud terrain catalog is queried.",
        }
        return _result(envelope(request_id, "complete", data, []))
    assets = []
    errors = []
    paths = sorted(path for path in root.iterdir() if path.is_file() and path.suffix.lower() in TERRAIN_SUFFIXES)
    for path in paths[:limit]:
        try:
            width, height, channels = _image_size(path)
        except Exception as exc:
            errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
            continue
        assets.append(
            {
                "name": path.stem,
                "path": str(path),
                "size_bytes": path.stat().st_size,
                "width": width,
                "height": height,
                "channels": channels,
            }
        )
    data = {
        "directory": str(root),
        "exists": True,
        "count": len(assets),
        "total": len(paths),
        "assets": assets,
        "errors": errors[:20],
        "local_only": True,
        "note": "Terrain assets are local heightmap images; no cloud terrain catalog is queried.",
    }
    return _result(envelope(request_id, "partial" if errors else "complete", data, []))


def import_terrain_asset(heightmap_path, name="", size=10.0, subdivisions=64, height_scale=1.0):
    request_id = _request()
    path = Path(str(heightmap_path or "")).expanduser().resolve()
    if path.suffix.lower() not in TERRAIN_SUFFIXES or not path.is_file():
        return _error("INVALID_INPUT", "heightmap_path must be an existing local heightmap image", {"heightmap_path": str(path)}, request_id)
    try:
        size = float(size)
        height_scale = float(height_scale)
        subdivisions = int(subdivisions)
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "size/height_scale must be numbers and subdivisions an integer", {}, request_id)
    if not math.isfinite(size) or size <= 0 or size > 100000:
        return _error("INVALID_INPUT", "size must be between 0 and 100000", {"size": size}, request_id)
    if not math.isfinite(height_scale) or abs(height_scale) > MAX_HEIGHT:
        return _error("INVALID_INPUT", f"height_scale must be between -{MAX_HEIGHT} and {MAX_HEIGHT}", {"height_scale": height_scale}, request_id)
    if subdivisions < 2 or subdivisions > MAX_SUBDIVISIONS:
        return _error("INVALID_INPUT", f"subdivisions must be between 2 and {MAX_SUBDIVISIONS}", {"subdivisions": subdivisions}, request_id)
    try:
        image = bpy.data.images.load(str(path), check_existing=False)
        try:
            set_image_colorspace(image, "data")
            width, height = (int(value) for value in image.size)
            channels = int(image.channels)
            if width < 2 or height < 2 or channels < 1:
                return _error("INVALID_INPUT", "heightmap image has no usable pixels", {"heightmap_path": str(path)}, request_id)
            pixels = np.empty(width * height * channels, dtype=np.float32)
            image.pixels.foreach_get(pixels)
            pixels = pixels.reshape(height, width, channels)
        finally:
            bpy.data.images.remove(image)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not read heightmap: {type(exc).__name__}: {exc}", {"heightmap_path": str(path)}, request_id)
    if channels >= 3:
        luminance = 0.2126 * pixels[:, :, 0] + 0.7152 * pixels[:, :, 1] + 0.0722 * pixels[:, :, 2]
    else:
        luminance = pixels[:, :, 0]
    grid = subdivisions + 1
    xs = np.rint(np.linspace(0, width - 1, grid)).astype(int)
    ys = np.rint(np.linspace(0, height - 1, grid)).astype(int)
    heights = luminance[np.ix_(ys, xs)] * height_scale
    step = size / subdivisions
    vertices = []
    for y in range(grid):
        for x in range(grid):
            vertices.append((x * step - size / 2.0, y * step - size / 2.0, float(heights[y, x])))
    faces = []
    for y in range(subdivisions):
        for x in range(subdivisions):
            base = y * grid + x
            faces.append((base, base + 1, base + 1 + grid, base + grid))
    mesh = bpy.data.meshes.new(f"{_safe_name(name, path.stem)}_Mesh")
    try:
        mesh.from_pydata(vertices, [], faces)
        mesh.validate()
        mesh.update()
        obj = bpy.data.objects.new(_safe_name(name, path.stem), mesh)
        bpy.context.collection.objects.link(obj)
        material = bpy.data.materials.new(f"{obj.name}_Terrain")
        material.use_nodes = True
        principled = next((node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED"), None)
        if principled is not None:
            principled.inputs["Base Color"].default_value = (0.35, 0.3, 0.22, 1.0)
            principled.inputs["Roughness"].default_value = 0.8
        mesh.materials.append(material)
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
    except Exception as exc:
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
        return _error("CAPABILITY_UNAVAILABLE", f"Could not build terrain mesh: {type(exc).__name__}: {exc}", {"heightmap_path": str(path)}, request_id)
    try:
        bpy.ops.ed.undo_push(message="Import terrain asset")
    except Exception:
        pass
    z_values = [vertex[2] for vertex in vertices]
    data = {
        "object": obj.name,
        "mesh": mesh.name,
        "heightmap_path": str(path),
        "image_size": [width, height],
        "subdivisions": subdivisions,
        "size": size,
        "height_scale": height_scale,
        "counts": {"vertices": len(mesh.vertices), "polygons": len(mesh.polygons)},
        "bounds": {
            "min": [round(-size / 2.0, 6), round(-size / 2.0, 6), round(min(z_values), 6)],
            "max": [round(size / 2.0, 6), round(size / 2.0, 6), round(max(z_values), 6)],
        },
        "material": material.name,
        "saved": False,
        "scene_revision": _scene_revision(),
        "note": "Local heightmap displacement; no cloud terrain catalog or remote asset was used.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "list_terrain_assets": {
        "fn": list_terrain_assets,
        "description": "List local terrain heightmap images (png/jpg/tif/exr/bmp) in a directory with dimensions and size. Read-only; no cloud terrain catalog.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ASSETS, "default": 100},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "import_terrain_asset": {
        "fn": import_terrain_asset,
        "description": "Create a displaced grid mesh from a local heightmap image's luminance, with a simple material. Does not save the current file or use cloud terrain assets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "heightmap_path": {"type": "string", "minLength": 1},
                "name": {"type": "string", "default": ""},
                "size": {"type": "number", "minimum": 0.001, "maximum": 100000, "default": 10},
                "subdivisions": {"type": "integer", "minimum": 2, "maximum": MAX_SUBDIVISIONS, "default": 64},
                "height_scale": {"type": "number", "minimum": -MAX_HEIGHT, "maximum": MAX_HEIGHT, "default": 1},
            },
            "required": ["heightmap_path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

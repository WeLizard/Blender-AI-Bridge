# SPDX-License-Identifier: GPL-3.0-or-later
"""Contact-sheet inspection with a scene-revision freshness check."""

from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import numpy as np

from .errors import ToolError
from .render import (
    VIEW_DIRECTIONS,
    _drop_preview_camera,
    _engine_ids,
    _frame_objects,
    _image_result,
    _place_preview_camera,
    _render_final,
    _scene_revision,
    _unique_path,
)

PURPOSES = ("final_lighting", "materials", "geometry")
MAX_SHEET = 1536
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


def _purpose_engine(scene, purpose):
    original = {
        "engine": scene.render.engine,
        "light": None,
        "color_type": None,
    }
    engines = _engine_ids()
    if purpose == "geometry":
        if "BLENDER_WORKBENCH" in engines:
            scene.render.engine = "BLENDER_WORKBENCH"
            shading = scene.display.shading
            original["light"] = shading.light
            original["color_type"] = shading.color_type
            shading.light = "STUDIO"
            shading.color_type = "MATERIAL"
            return "BLENDER_WORKBENCH", original, "Workbench studio; shape only."
    elif purpose == "materials":
        for candidate in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
            if candidate in engines:
                scene.render.engine = candidate
                return candidate, original, "EEVEE with the scene's lights; a material preview, not final lighting."
    return scene.render.engine, original, "The scene's engine and lights."


def _restore_purpose(scene, original):
    try:
        scene.render.engine = original["engine"]
    except Exception:
        pass
    if original["light"] is not None:
        try:
            scene.display.shading.light = original["light"]
            scene.display.shading.color_type = original["color_type"]
        except Exception:
            pass


def _resolve_cameras(names):
    scene = bpy.context.scene
    cameras = []
    for name in names:
        obj = scene.objects.get(name)
        if obj is None or obj.type != "CAMERA":
            raise ToolError(f"Camera '{name}' not found")
        cameras.append(obj)
    return cameras


def _shots(views, cameras, frames, max_views):
    scene = bpy.context.scene
    frames = [int(frame) for frame in (frames or [scene.frame_current])]
    if not frames or len(frames) > 12:
        raise ToolError("frames must contain 1-12 frame numbers")
    if cameras:
        if views:
            raise ToolError("Use either views or cameras, not both")
        resolved = _resolve_cameras(cameras)
        shots = [
            {"camera": camera.name, "view": None, "frame": frame}
            for camera in resolved for frame in frames
        ]
    else:
        views = views or ["three_quarter"]
        for view in views:
            if view not in VIEW_DIRECTIONS:
                raise ToolError(f"Unknown view '{view}'; use one of {sorted(VIEW_DIRECTIONS)}")
        shots = [
            {"camera": None, "view": view, "frame": frame}
            for view in views for frame in frames
        ]
    if len(shots) > max_views:
        raise ToolError(f"{len(shots)} shots exceed max_views={max_views}")
    return shots


def _load_tile(path, width, height):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        if tuple(image.size) != (width, height):
            raise ToolError(f"Tile size mismatch: expected {width}x{height}, got {tuple(image.size)}")
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        return pixels.reshape(height, width, 4).copy()
    finally:
        bpy.data.images.remove(image)


def _compose(tiles, cols, rows, tile_width, tile_height, path):
    sheet_width = cols * tile_width
    sheet_height = rows * tile_height
    canvas = np.full((sheet_height, sheet_width, 4), 0.08, dtype=np.float32)
    canvas[:, :, 3] = 1.0
    for index, (tile_path, _shot) in enumerate(tiles):
        row, column = divmod(index, cols)
        tile = _load_tile(tile_path, tile_width, tile_height)
        x = column * tile_width
        y = sheet_height - (row + 1) * tile_height
        canvas[y:y + tile_height, x:x + tile_width] = tile
    image = bpy.data.images.new("__BridgeContactSheet", width=sheet_width, height=sheet_height, alpha=True)
    try:
        image.pixels.foreach_set(canvas.ravel())
        image.filepath_raw = str(path)
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)
    return {"width": sheet_width, "height": sheet_height}


def inspect_scene(
    views=None,
    cameras=None,
    frames=None,
    focus_objects=None,
    purpose="final_lighting",
    width=384,
    height=384,
    samples=16,
    max_views=12,
):
    if purpose not in PURPOSES:
        raise ToolError(f"purpose must be one of {PURPOSES}")
    width = max(64, min(int(width), 1024))
    height = max(64, min(int(height), 1024))
    samples = max(1, min(int(samples), 256))
    max_views = max(1, min(int(max_views), 12))
    shots = _shots(views or [], cameras or [], frames, max_views)

    columns = min(4, max(1, math.ceil(math.sqrt(len(shots)))))
    rows = math.ceil(len(shots) / columns)
    scale = min(1.0, MAX_SHEET / (columns * width), MAX_SHEET / (rows * height))
    tile_width = max(64, int(width * scale))
    tile_height = max(64, int(height * scale))

    scene = bpy.context.scene
    original_camera = scene.camera
    original_frame = scene.frame_current
    engine, original_purpose, purpose_note = _purpose_engine(scene, purpose)
    before = _scene_revision()
    tiles = []
    temp_camera = None
    temp_created = False
    try:
        objects = _frame_objects(focus_objects or [])
        for index, shot in enumerate(shots):
            scene.frame_set(shot["frame"])
            if shot["camera"]:
                scene.camera = scene.objects[shot["camera"]]
            else:
                camera, created, _saved, _names = _place_preview_camera(shot["view"], objects)
                temp_camera = camera
                temp_created = temp_created or created
            path = _unique_path(f"sheet-{index:02d}")
            _render_final(path, tile_width, tile_height, engine, samples)
            tiles.append((path, shot))
    finally:
        scene.camera = original_camera
        scene.frame_set(original_frame)
        if temp_camera is not None:
            _drop_preview_camera(temp_camera, temp_created, original_camera)
        _restore_purpose(scene, original_purpose)

    after = _scene_revision()
    tile_meta = [
        {"index": index, **shot}
        for index, (_path, shot) in enumerate(tiles)
    ]
    if before != after:
        for path, _shot in tiles:
            Path(path).unlink(missing_ok=True)
        payload = {
            "error": "Scene changed during inspection; no image returned",
            "stale": True,
            "scene_revision_before": before,
            "scene_revision_after": after,
            "shots": tile_meta,
        }
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "structuredContent": payload,
            "isError": True,
        }

    sheet_path = _unique_path("contact-sheet")
    size = _compose(tiles, columns, rows, tile_width, tile_height, sheet_path)
    for path, _shot in tiles:
        Path(path).unlink(missing_ok=True)
    payload = {
        "purpose": purpose,
        "engine": engine,
        "note": purpose_note,
        "shots": tile_meta,
        "columns": columns,
        "rows": rows,
        "tile_size": [tile_width, tile_height],
        "sheet_size": [size["width"], size["height"]],
        "samples": samples,
        "scene_revision_before": before,
        "scene_revision_after": after,
        "stale": False,
    }
    return _image_result(sheet_path, payload)


TOOLS = {
    "inspect_scene": {
        "fn": inspect_scene,
        "description": (
            "Render a labelled contact sheet from named cameras or view presets (front/back/left/right/top/"
            "bottom/three_quarter/hero) across frames. purpose='geometry' uses Workbench, 'materials' uses EEVEE "
            "with the scene's lights, 'final_lighting' uses the scene engine. The result is rejected when the scene "
            "revision changes during capture; metadata lists tile order, sizes and revisions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "views": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(VIEW_DIRECTIONS)},
                    "default": [],
                },
                "cameras": {"type": "array", "items": {"type": "string"}, "default": []},
                "frames": {"type": "array", "items": {"type": "integer"}, "default": []},
                "focus_objects": {"type": "array", "items": {"type": "string"}, "default": []},
                "purpose": {"type": "string", "enum": list(PURPOSES), "default": "final_lighting"},
                "width": {"type": "integer", "default": 384, "minimum": 64, "maximum": 1024},
                "height": {"type": "integer", "default": 384, "minimum": 64, "maximum": 1024},
                "samples": {"type": "integer", "default": 16, "minimum": 1, "maximum": 256},
                "max_views": {"type": "integer", "default": 12, "minimum": 1, "maximum": 12},
            },
        },
        "annotations": READ_ONLY,
    },
}

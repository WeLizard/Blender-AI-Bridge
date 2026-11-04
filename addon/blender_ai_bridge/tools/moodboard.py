# SPDX-License-Identifier: GPL-3.0-or-later
"""Local reference moodboard: image copies, metadata, crops and contact sheets.

Images live in a bridge-managed folder under the user config directory. No cloud
moodboard, generation or video decoding is involved.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import bpy
import numpy as np

from . import vision
from .contract import _error, _request, _result
from .observation_transform import _resize
from .vision_contract import envelope

MOODBOARD_ROOT = Path.home() / ".blender-ai-bridge" / "moodboard"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mkv"}
MAX_IMAGES = 500
MAX_GRID = 24


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _index_path():
    return MOODBOARD_ROOT / "index.json"


def _read_index():
    path = _index_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("images") if isinstance(data, dict) else None
    return entries if isinstance(entries, list) else []


def _write_index(entries):
    MOODBOARD_ROOT.mkdir(parents=True, exist_ok=True)
    path = _index_path()
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"version": 1, "images": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def _sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entry(image_id):
    return next((item for item in _read_index() if item.get("image_id") == str(image_id)), None)


def _public(entry):
    path = Path(entry.get("path", ""))
    return {
        **{key: entry.get(key) for key in (
            "image_id", "name", "path", "width", "height", "sha256", "created_at", "source",
            "parent_id", "tags", "kind", "grid",
        )},
        "exists": path.is_file(),
        "size_bytes": path.stat().st_size if path.is_file() else None,
    }


def _tags(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("tags must be an array of strings")
    result = []
    for item in value:
        tag = str(item).strip()[:40]
        if tag and tag not in result:
            result.append(tag)
    return result[:20]


def _add_entry(path, name, source, tags, width, height, parent_id=None, kind="image", grid=None):
    entries = _read_index()
    image_id = uuid.uuid4().hex[:12]
    entry = {
        "image_id": image_id,
        "name": str(name or path.stem)[:80],
        "path": str(path),
        "width": int(width),
        "height": int(height),
        "sha256": _sha(path),
        "created_at": _now(),
        "source": source,
        "parent_id": parent_id,
        "tags": tags,
        "kind": kind,
        "grid": grid,
    }
    entries.append(entry)
    _write_index(entries[-MAX_IMAGES:])
    return entry


def add_moodboard_image(source, name="", tags=None):
    request_id = _request()
    try:
        tags = _tags(tags)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    source = str(source or "").strip()
    if not source:
        return _error("INVALID_INPUT", "source (observation id or image path) is required", {}, request_id)
    source_label = source
    if not source.lower().endswith(tuple(IMAGE_SUFFIXES)):
        try:
            record = vision._load(source)
            source_path = Path(record["image_path"])
            source_label = f"observation:{source}"
        except Exception:
            return _error("INVALID_INPUT", "source must be an observation id or an existing image path", {"source": source}, request_id)
    else:
        source_path = Path(source).expanduser()
    if not source_path.is_file() or source_path.suffix.lower() not in IMAGE_SUFFIXES:
        return _error("INVALID_INPUT", "source image does not exist or has an unsupported suffix", {"source": str(source_path)}, request_id)
    if len(_read_index()) >= MAX_IMAGES:
        return _error("CAPABILITY_UNAVAILABLE", f"Moodboard is limited to {MAX_IMAGES} images", {}, request_id)
    pixels = vision._load_pixels(source_path)
    height, width = pixels.shape[:2]
    MOODBOARD_ROOT.mkdir(parents=True, exist_ok=True)
    destination = MOODBOARD_ROOT / f"{uuid.uuid4().hex[:12]}{source_path.suffix.lower()}"
    try:
        shutil.copy2(source_path, destination)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not copy image: {type(exc).__name__}: {exc}", {}, request_id)
    try:
        entry = _add_entry(destination, name or source_path.stem, source_label, tags, width, height)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write moodboard index: {type(exc).__name__}: {exc}", {}, request_id)
    return _result(envelope(request_id, "complete", {"image": _public(entry), "count": len(_read_index()), "root": str(MOODBOARD_ROOT)}, []))


def list_moodboard_images(limit=50, tag=""):
    request_id = _request()
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "limit must be an integer", {}, request_id)
    tag = str(tag or "").strip()
    entries = [item for item in _read_index() if not tag or tag in (item.get("tags") or [])]
    entries.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    data = {
        "count": len(entries[:limit]),
        "total": len(entries),
        "truncated": len(entries) > limit,
        "images": [_public(item) for item in entries[:limit]],
        "root": str(MOODBOARD_ROOT),
    }
    return _result(envelope(request_id, "complete", data, []))


def inspect_moodboard_image(image_id):
    request_id = _request()
    entry = _entry(image_id)
    if entry is None:
        return _error("MOODBOARD_IMAGE_NOT_FOUND", f"Moodboard image '{image_id}' not found", {}, request_id)
    path = Path(entry.get("path", ""))
    if not path.is_file():
        return _error("MOODBOARD_IMAGE_NOT_FOUND", f"Moodboard image file is missing: {path}", {}, request_id)
    pixels = vision._load_pixels(path)
    height, width = pixels.shape[:2]
    rgba = pixels.reshape(-1, 4)
    step = max(1, len(rgba) // 65536)
    sample = rgba[::step]
    mean = sample.mean(axis=0)
    alpha = sample[:, 3]
    quantized = np.clip((sample[:, :3] * 3.999).astype(np.int16), 0, 3)
    counts = {}
    for row in quantized:
        key = tuple(int(value) for value in row)
        counts[key] = counts.get(key, 0) + 1
    palette = sorted(counts.items(), key=lambda item: -item[1])[:5]
    data = {
        "image": _public(entry),
        "mean_rgba": [round(float(value), 6) for value in mean],
        "alpha": {
            "min": round(float(alpha.min()), 6),
            "max": round(float(alpha.max()), 6),
            "transparent_fraction": round(float((alpha < 0.999).mean()), 6),
        },
        "palette": [
            {"rgb": [round((component + 0.5) / 4.0, 4) for component in key], "fraction": round(count / len(sample), 6)}
            for key, count in palette
        ],
        "sampled_pixels": len(sample),
        "note": "Palette is a 4x4x4 RGB histogram of a bounded sample; alpha is sampled too.",
    }
    return _result(envelope(request_id, "complete", data, []))


def crop_moodboard_image(image_id, x, y, width, height, name=""):
    request_id = _request()
    entry = _entry(image_id)
    if entry is None:
        return _error("MOODBOARD_IMAGE_NOT_FOUND", f"Moodboard image '{image_id}' not found", {}, request_id)
    source = Path(entry.get("path", ""))
    if not source.is_file():
        return _error("MOODBOARD_IMAGE_NOT_FOUND", f"Moodboard image file is missing: {source}", {}, request_id)
    try:
        x, y, width, height = int(x), int(y), int(width), int(height)
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "x, y, width and height must be integers", {}, request_id)
    pixels = vision._load_pixels(source)
    source_height, source_width = pixels.shape[:2]
    if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > source_width or y + height > source_height:
        return _error(
            "OUT_OF_BOUNDS",
            "Crop rectangle is outside the moodboard image",
            {"rectangle": [x, y, width, height], "size": [source_width, source_height]},
            request_id,
        )
    top = source_height - (y + height)
    bottom = source_height - y
    crop = pixels[top:bottom, x:x + width].copy()
    MOODBOARD_ROOT.mkdir(parents=True, exist_ok=True)
    destination = MOODBOARD_ROOT / f"{uuid.uuid4().hex[:12]}.png"
    vision._save_array_png(crop, destination)
    try:
        new_entry = _add_entry(destination, name or f"{entry.get('name')} crop", f"crop:{image_id}", list(entry.get("tags") or []), width, height, parent_id=image_id)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write moodboard index: {type(exc).__name__}: {exc}", {}, request_id)
    return _result(envelope(request_id, "complete", {"image": _public(new_entry), "source": _public(entry), "count": len(_read_index())}, []))


def arrange_moodboard_grid(image_ids=None, columns=3, cell_width=256, gap=4, background=None, name=""):
    request_id = _request()
    try:
        columns = max(1, min(int(columns), 8))
        cell_width = max(32, min(int(cell_width), 1024))
        gap = max(0, min(int(gap), 64))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "columns, cell_width and gap must be integers", {}, request_id)
    try:
        color = [max(0.0, min(1.0, float(value))) for value in (background or [0.08, 0.08, 0.08, 1.0])]
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "background must contain RGBA numbers", {}, request_id)
    if len(color) == 3:
        color.append(1.0)
    if len(color) != 4:
        return _error("INVALID_INPUT", "background must contain RGBA numbers", {}, request_id)
    if image_ids:
        entries = []
        for image_id in image_ids[:MAX_GRID]:
            entry = _entry(image_id)
            if entry is None:
                return _error("MOODBOARD_IMAGE_NOT_FOUND", f"Moodboard image '{image_id}' not found", {}, request_id)
            entries.append(entry)
    else:
        entries = sorted(_read_index(), key=lambda item: item.get("created_at") or "", reverse=True)[:MAX_GRID]
    if not entries:
        return _error("INVALID_INPUT", "The moodboard has no images", {}, request_id)
    rows = (len(entries) + columns - 1) // columns
    cell_height = cell_width
    grid_width = columns * cell_width + (columns + 1) * gap
    grid_height = rows * cell_height + (rows + 1) * gap
    canvas = np.empty((grid_height, grid_width, 4), dtype=np.float32)
    canvas[:, :] = color
    used = []
    for index, entry in enumerate(entries):
        path = Path(entry.get("path", ""))
        if not path.is_file():
            continue
        image = vision._load_pixels(path)[::-1].copy()
        source_height, source_width = image.shape[:2]
        scale = min((cell_width - gap) / source_width, (cell_height - gap) / source_height)
        target_width = max(1, int(round(source_width * scale)))
        target_height = max(1, int(round(source_height * scale)))
        image = _resize(image, target_width, target_height, "bilinear")
        row, column = divmod(index, columns)
        x = gap + column * (cell_width + gap) + (cell_width - target_width) // 2
        y = gap + row * (cell_height + gap) + (cell_height - target_height) // 2
        canvas[y:y + target_height, x:x + target_width] = image
        used.append(entry.get("image_id"))
    MOODBOARD_ROOT.mkdir(parents=True, exist_ok=True)
    destination = MOODBOARD_ROOT / f"{uuid.uuid4().hex[:12]}.png"
    vision._save_array_png(canvas[::-1].copy(), destination)
    grid = {"columns": columns, "rows": rows, "cell_width": cell_width, "cell_height": cell_height, "gap": gap, "sources": used}
    try:
        new_entry = _add_entry(destination, name or "Moodboard grid", "grid", [], grid_width, grid_height, kind="grid", grid=grid)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write moodboard index: {type(exc).__name__}: {exc}", {}, request_id)
    return _result(envelope(request_id, "complete", {"image": _public(new_entry), "grid": grid, "count": len(_read_index())}, []))


def view_moodboard_video(video_path, include_frame=False, frame=0, frames=None, max_size=768, contact_sheet=False, columns=3, gap=4, timeout_seconds=60):
    request_id = _request()
    path = Path(str(video_path or "")).expanduser().resolve()
    if path.suffix.lower() not in VIDEO_SUFFIXES or not path.is_file():
        return _error("INVALID_INPUT", "video_path must be an existing mp4/webm/mov/mkv file", {"video_path": str(path)}, request_id)
    if frames is not None:
        if not isinstance(frames, list) or not frames or len(frames) > 8:
            return _error("INVALID_INPUT", "frames must be a non-empty array of at most 8 frame indices", {}, request_id)
        try:
            requested_frames = [max(0, int(item)) for item in frames]
        except (TypeError, ValueError):
            return _error("INVALID_INPUT", "frames must contain integers", {}, request_id)
        include_frame = True
    else:
        requested_frames = [max(0, int(frame or 0))]
    data = {
        "video_path": str(path),
        "sha256": _sha(path),
        "size_bytes": path.stat().st_size,
        "mime_type": {"mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime", "mkv": "video/x-matroska"}[path.suffix.lower().lstrip(".")],
        "playback": "client_local_path",
    }
    if not include_frame:
        data["decoded"] = False
        data["note"] = "The bridge validated the video file and returns its local path; pass include_frame=true or frames=[...] to decode poster frames."
        return _result(envelope(request_id, "complete", data, []))
    max_size = max(64, min(int(max_size or 768), 2048))
    columns = max(1, min(int(columns or 3), 8))
    gap = max(0, min(int(gap or 0), 32))
    timeout_seconds = max(5, min(int(timeout_seconds or 60), 300))
    frame_dir = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "moodboard_video_frames"
    frame_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{path.stem[:32]}-{uuid.uuid4().hex[:10]}"
    job_dir = Path(tempfile.mkdtemp(prefix="bridge-video-frame-"))
    result_path = job_dir / "result.json"
    script = job_dir / "extract_frame.py"
    config = {
        "video_path": str(path),
        "frames": requested_frames,
        "max_size": max_size,
        "output_dir": str(frame_dir),
        "stem": stem,
        "contact_sheet": bool(contact_sheet),
        "columns": columns,
        "gap": gap,
        "result_output": str(result_path),
    }
    script.write_text("CONFIG_JSON = " + repr(json.dumps(config)) + "\n" + VIDEO_FRAME_SCRIPT, encoding="utf-8")
    command = [bpy.app.binary_path, "--background", "--factory-startup", "--python", str(script)]
    started = time.perf_counter()
    tail = ""
    try:
        try:
            completed = subprocess.run(
                command,
                cwd=str(job_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout_seconds,
                creationflags=CREATE_NO_WINDOW,
            )
            tail = (completed.stdout or "")[-2000:]
        except subprocess.TimeoutExpired:
            return _error("CAPABILITY_UNAVAILABLE", f"Video frame extraction exceeded {timeout_seconds} seconds", {"video_path": str(path)}, request_id)
        if not result_path.is_file():
            return _error("CAPABILITY_UNAVAILABLE", "Blender did not write a video frame result", {"video_path": str(path), "output_tail": tail}, request_id)
        try:
            decoded = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _error("CAPABILITY_UNAVAILABLE", f"Could not read video frame result: {type(exc).__name__}: {exc}", {"video_path": str(path)}, request_id)
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
    frame_results = decoded.get("frames") if isinstance(decoded.get("frames"), list) else []
    missing = [str(item.get("path")) for item in frame_results if not Path(str(item.get("path") or "")).is_file()]
    if not decoded.get("ok") or not frame_results or missing:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            f"Could not decode video frames: {decoded.get('error') or 'no output written'}",
            {"video_path": str(path), "output_tail": tail, "requested_frames": requested_frames, "missing_paths": missing},
            request_id,
        )
    data["decoded"] = True
    data["frames"] = frame_results
    data["frame"] = frame_results[0]
    data["requested_frame_count"] = len(requested_frames)
    if decoded.get("sheet") is not None:
        data["sheet"] = decoded.get("sheet")
    if decoded.get("sheet_error"):
        data["sheet_error"] = decoded["sheet_error"]
    data["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    data["note"] = f"A child Blender decoded {len(frame_results)} poster frame(s) with the VSE; the active scene is untouched. Video is not streamed."
    return _result(envelope(request_id, "complete", data, []))


VIDEO_FRAME_SCRIPT = r'''import bpy, hashlib, json
from pathlib import Path

config = json.loads(CONFIG_JSON)
result = {"ok": False, "error": None}
try:
    clip = bpy.data.movieclips.load(config["video_path"])
    width, height = (int(value) for value in clip.size)
    fps = float(clip.fps or 0.0)
    frame_count = int(clip.frame_duration)
    if width <= 0 or height <= 0 or frame_count <= 0:
        raise ValueError("movie clip has no decodable frames")
except Exception as exc:
    result["error"] = f"movieclip_unavailable: {type(exc).__name__}: {exc}"
    Path(config["result_output"]).write_text(json.dumps(result), encoding="utf-8")
    raise SystemExit(0)
try:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.sequence_editor_create()
    editor = scene.sequence_editor
    strips = editor.strips if hasattr(editor, "strips") else editor.sequences
    strip = strips.new_movie("VideoRef", config["video_path"], channel=1, frame_start=1)
    duration = int(strip.frame_final_duration)
    width = width or int(strip.elements[0].orig_width)
    height = height or int(strip.elements[0].orig_height)
    frame_count = frame_count or duration
    max_size = max(1, int(config["max_size"]))
    percentage = min(100, max(1, int(max_size * 100 / max(width, height))))
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = percentage
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_sequencer = True
    frames = []
    duration_seconds = round(frame_count / fps, 6) if fps else None
    for index, requested in enumerate(config.get("frames") or [int(config.get("frame", 0))]):
        requested = int(requested)
        frame = max(0, min(requested, duration - 1))
        output = Path(config["output_dir"]) / f"{config['stem']}-{index}-{frame}.png"
        scene.render.filepath = str(output)
        scene.frame_set(int(strip.frame_start + frame))
        bpy.ops.render.render(write_still=True)
        if not output.is_file():
            result["error"] = f"render_missing_frame_{index}"
            break
        frames.append({
            "index": index,
            "width": width,
            "height": height,
            "fps": fps,
            "frame_count": frame_count,
            "duration_seconds": duration_seconds,
            "requested_frame": requested,
            "frame": frame,
            "clamped": requested != frame,
            "output_width": int(width * percentage / 100),
            "output_height": int(height * percentage / 100),
            "path": str(output),
            "bytes": output.stat().st_size,
            "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        })
    if result["error"] is None:
        result = {
            "ok": True,
            "error": None,
            "width": width,
            "height": height,
            "fps": fps,
            "frame_count": frame_count,
            "duration_seconds": duration_seconds,
            "frames": frames,
        }
        if config.get("contact_sheet") and len(frames) > 1:
            try:
                import numpy as np
                loaded = []
                for item in frames:
                    image = bpy.data.images.load(item["path"])
                    try:
                        image_width, image_height = (int(value) for value in image.size)
                        pixel_buffer = np.empty(image_width * image_height * 4, dtype=np.float32)
                        image.pixels.foreach_get(pixel_buffer)
                        loaded.append((image_width, image_height, pixel_buffer.reshape(image_height, image_width, 4)))
                    finally:
                        bpy.data.images.remove(image)
                cell_width = max(item[0] for item in loaded)
                cell_height = max(item[1] for item in loaded)
                columns = max(1, min(int(config.get("columns") or 3), len(loaded)))
                rows = (len(loaded) + columns - 1) // columns
                gap = max(0, int(config.get("gap") or 0))
                sheet_width = columns * cell_width + (columns - 1) * gap
                sheet_height = rows * cell_height + (rows - 1) * gap
                sheet_pixels = np.zeros((sheet_height, sheet_width, 4), dtype=np.float32)
                sheet_pixels[:, :, 3] = 1.0
                for index, (image_width, image_height, pixels) in enumerate(loaded):
                    column = index % columns
                    row = index // columns
                    x = column * (cell_width + gap)
                    y = sheet_height - (row + 1) * cell_height - row * gap
                    sheet_pixels[y:y + image_height, x:x + image_width, :] = pixels
                sheet_image = bpy.data.images.new("VideoContactSheet", sheet_width, sheet_height, alpha=True, float_buffer=True)
                try:
                    sheet_image.pixels.foreach_set(sheet_pixels.ravel())
                    sheet_path = Path(config["output_dir"]) / f"{config['stem']}-sheet.png"
                    sheet_image.filepath_raw = str(sheet_path)
                    sheet_image.file_format = "PNG"
                    sheet_image.save()
                finally:
                    bpy.data.images.remove(sheet_image)
                result["sheet"] = {
                    "path": str(sheet_path),
                    "width": sheet_width,
                    "height": sheet_height,
                    "columns": columns,
                    "rows": rows,
                    "gap": gap,
                    "bytes": sheet_path.stat().st_size,
                    "sha256": hashlib.sha256(sheet_path.read_bytes()).hexdigest(),
                }
            except Exception as exc:
                result["sheet_error"] = f"{type(exc).__name__}: {exc}"
except Exception as exc:
    result["error"] = f"{type(exc).__name__}: {exc}"
Path(config["result_output"]).write_text(json.dumps(result), encoding="utf-8")
'''
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "add_moodboard_image": {
        "fn": add_moodboard_image,
        "description": "Copy an observation image or local image file into the bridge-managed moodboard with optional tags.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "minLength": 1},
                "name": {"type": "string", "default": ""},
                "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 20, "default": []},
            },
            "required": ["source"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "list_moodboard_images": {
        "fn": list_moodboard_images,
        "description": "List moodboard images newest first with optional tag filter, dimensions, SHA-256 and existence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "tag": {"type": "string", "default": ""},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "inspect_moodboard_image": {
        "fn": inspect_moodboard_image,
        "description": "Inspect a moodboard image: dimensions, mean RGBA, sampled alpha and a bounded 4x4x4 palette.",
        "inputSchema": {
            "type": "object",
            "properties": {"image_id": {"type": "string", "minLength": 1}},
            "required": ["image_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "crop_moodboard_image": {
        "fn": crop_moodboard_image,
        "description": "Crop a moodboard image in top-left pixel coordinates and add the crop as a new moodboard image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_id": {"type": "string", "minLength": 1},
                "x": {"type": "integer", "minimum": 0},
                "y": {"type": "integer", "minimum": 0},
                "width": {"type": "integer", "minimum": 1},
                "height": {"type": "integer", "minimum": 1},
                "name": {"type": "string", "default": ""},
            },
            "required": ["image_id", "x", "y", "width", "height"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "arrange_moodboard_grid": {
        "fn": arrange_moodboard_grid,
        "description": "Compose selected/all moodboard images into a padded contact-sheet PNG and add it as a moodboard grid image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_ids": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_GRID, "default": []},
                "columns": {"type": "integer", "minimum": 1, "maximum": 8, "default": 3},
                "cell_width": {"type": "integer", "minimum": 32, "maximum": 1024, "default": 256},
                "gap": {"type": "integer", "minimum": 0, "maximum": 64, "default": 4},
                "background": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4, "default": [0.08, 0.08, 0.08, 1.0]},
                "name": {"type": "string", "default": ""},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "view_moodboard_video": {
        "fn": view_moodboard_video,
        "description": "Validate a local moodboard video and return path/SHA-256/size/mime type. With include_frame=true or frames=[...] a child Blender decodes up to 8 poster frames to bounded PNGs (frame metadata included) and can compose a contact sheet; video is not streamed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_path": {"type": "string", "minLength": 1},
                "include_frame": {"type": "boolean", "default": False},
                "frame": {"type": "integer", "minimum": 0, "default": 0},
                "frames": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": 8, "default": []},
                "max_size": {"type": "integer", "minimum": 64, "maximum": 2048, "default": 768},
                "contact_sheet": {"type": "boolean", "default": False},
                "columns": {"type": "integer", "minimum": 1, "maximum": 8, "default": 3},
                "gap": {"type": "integer", "minimum": 0, "maximum": 32, "default": 4},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 60},
            },
            "required": ["video_path"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

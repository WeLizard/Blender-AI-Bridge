# SPDX-License-Identifier: GPL-3.0-or-later
"""Observation store, visual modes, cropping and before/after comparison."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
import uuid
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
)
from .scene import scene_overview
from .state import capture_scene_state, restore_scene_state

MODES = ("rgb", "neutral", "object_id")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
STORE = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "observations"
_ID = re.compile(r"^[0-9a-f]{32}$")
_CACHE = {}
_CACHE_LIMIT = 128
_SESSIONS = {}
_SESSION_LIMIT = 64
_SESSION_TTL = 24 * 60 * 60


def register_session(session_id, client_profile_id=""):
    session_id = str(session_id or "").strip()
    if not session_id:
        raise ToolError("session_id must be a non-empty string")
    now = time.time()
    entry = _SESSIONS.get(session_id)
    if entry is None:
        entry = {
            "session_id": session_id,
            "client_profile_id": str(client_profile_id or ""),
            "created_at": now,
        }
        _SESSIONS[session_id] = entry
        if len(_SESSIONS) > _SESSION_LIMIT:
            oldest = min(_SESSIONS, key=lambda key: _SESSIONS[key].get("last_seen_at", 0))
            _SESSIONS.pop(oldest, None)
    elif client_profile_id:
        entry["client_profile_id"] = str(client_profile_id)
    entry["last_seen_at"] = now
    return dict(entry)


def require_session(session_id):
    session_id = str(session_id or "").strip()
    entry = _SESSIONS.get(session_id)
    if entry is None or time.time() - entry.get("last_seen_at", 0) > _SESSION_TTL:
        _SESSIONS.pop(session_id, None)
        raise ToolError(f"Session '{session_id}' was not registered through get_capabilities")
    entry["last_seen_at"] = time.time()
    return entry


def _ensure_store():
    STORE.mkdir(parents=True, exist_ok=True)


def _path(observation_id):
    if not _ID.match(str(observation_id)):
        raise ToolError("Invalid observation id")
    return STORE / f"{observation_id}.json"


def _load(observation_id):
    key = str(observation_id)
    if key in _CACHE:
        return _CACHE[key]
    path = _path(key)
    if not path.is_file():
        raise ToolError(f"Observation '{key}' not found")
    record = json.loads(path.read_text(encoding="utf-8"))
    _CACHE[key] = record
    while len(_CACHE) > _CACHE_LIMIT:
        _CACHE.pop(next(iter(_CACHE)))
    return record


def _save(record):
    _ensure_store()
    path = _path(record["observation_id"])
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)
    _CACHE[record["observation_id"]] = record
    return record


def _camera_params(camera, width, height):
    data = camera.data
    matrix = camera.matrix_world.copy()
    projection = camera.calc_matrix_camera(
        bpy.context.evaluated_depsgraph_get(), x=width, y=height, scale_x=1.0, scale_y=1.0
    )
    return {
        "camera_name": camera.name,
        "camera_type": data.type,
        "camera_matrix": [float(value) for row in matrix for value in row],
        "camera_to_world": [float(value) for row in matrix for value in row],
        "world_to_camera": [float(value) for row in matrix.inverted() for value in row],
        "projection_matrix": [float(value) for row in projection for value in row],
        "lens": float(data.lens),
        "sensor_width": float(data.sensor_width),
        "sensor_height": float(data.sensor_height),
        "sensor_fit": data.sensor_fit,
        "shift_x": float(data.shift_x),
        "shift_y": float(data.shift_y),
        "ortho_scale": float(data.ortho_scale),
        "clip_start": float(data.clip_start),
        "clip_end": float(data.clip_end),
    }


def _workbench():
    engines = _engine_ids()
    for candidate in ("BLENDER_WORKBENCH", "BLENDER_WORKBENCH_NEXT"):
        if candidate in engines:
            return candidate
    return None


def _set_mode(scene, mode):
    original = {"engine": scene.render.engine, "light": None, "color_type": None, "color": None, "colors": None}
    object_colors = None
    if mode == "rgb":
        return original, [], "The scene's engine, materials and lights.", None
    workbench = _workbench()
    if workbench:
        scene.render.engine = workbench
        shading = scene.display.shading
        original["light"] = shading.light
        original["color_type"] = shading.color_type
        shading.light = "STUDIO"
        if mode == "neutral":
            shading.color_type = "SINGLE"
            original["color"] = tuple(shading.single_color)
            shading.single_color = (0.5, 0.5, 0.5)
            return original, ["materials", "lighting"], "Workbench single colour; diagnostic, not the final material.", None
        shading.color_type = "OBJECT"
        colors = {}
        object_colors = {}
        for index, obj in enumerate(sorted(scene.objects, key=lambda item: item.name)):
            colors[obj.name] = tuple(obj.color)
            hue = (index * 0.61803398875) % 1.0
            color = (0.25 + 0.75 * hue, 0.25 + 0.75 * ((hue + 0.33) % 1.0), 0.25 + 0.75 * ((hue + 0.66) % 1.0), 1.0)
            obj.color = color
            object_colors[obj.name] = [round(float(value), 4) for value in color]
        original["colors"] = colors
        return original, ["materials", "lighting", "normals"], "Workbench object colours; object_colors maps each name to its colour.", object_colors
    if mode == "neutral":
        raise ToolError("neutral mode requires the Workbench engine")
    raise ToolError("object_id mode requires the Workbench engine")


def _restore_mode(scene, original):
    try:
        scene.render.engine = original["engine"]
        if original["light"] is not None:
            shading = scene.display.shading
            shading.light = original["light"]
            shading.color_type = original["color_type"]
            if original["color"] is not None:
                shading.single_color = original["color"]
        if original["colors"]:
            for name, color in original["colors"].items():
                obj = bpy.data.objects.get(name)
                if obj:
                    obj.color = color
    except Exception:
        pass


def _save_array_png(array, path):
    height, width = array.shape[:2]
    image = bpy.data.images.new("__BridgeObservation", width=width, height=height, alpha=True)
    try:
        image.pixels.foreach_set(np.ascontiguousarray(array, dtype=np.float32).ravel())
        image.filepath_raw = str(path)
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)


def _load_pixels(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        return pixels.reshape(height, width, 4).copy()
    finally:
        bpy.data.images.remove(image)


def _active_rule_list():
    try:
        from . import rules as rule_store
        return rule_store.active_rules(limit=20)
    except Exception:
        return []


def get_capabilities(session_id="blender", client_profile_id=""):
    from . import propbr_jobs
    engines = _engine_ids()
    gpu = {}
    try:
        import gpu as gpu_module

        gpu = {
            "vendor": gpu_module.platform.vendor_get(),
            "renderer": gpu_module.platform.renderer_get(),
            "backend": gpu_module.platform.backend_type_get(),
        }
    except Exception:
        pass
    session = register_session(session_id, client_profile_id)
    build_hash = getattr(bpy.app, "build_hash", "") or ""
    if isinstance(build_hash, bytes):
        build_hash = build_hash.decode("ascii", "replace")
    scene = bpy.context.scene
    background = bool(getattr(bpy.app, "background", False))
    supported = [
        {"name": "rgb", "source": "render", "limitations": []},
        {"name": "object_id", "source": "render", "limitations": ["Categorical palette; one object per pixel."]},
    ]
    conditional = [
        {
            "name": "depth",
            "source": "analyze_reference",
            "requires": ["local ComfyUI", "MoGe v2"],
            "limitations": ["Preview PNG is relative, not metric; raw MOGE_GEOMETRY is not exported yet."],
        },
        {
            "name": "geometric_normal",
            "source": "analyze_reference",
            "requires": ["local ComfyUI", "MoGe v2"],
            "limitations": ["Model-estimated camera/view-space normals; not mesh geometric normals."],
        },
        {
            "name": "shading_normal",
            "source": "analyze_reference",
            "requires": ["local ComfyUI", "MoGe v2"],
            "limitations": ["Not implemented as a separate observation channel."],
        },
        {
            "name": "uv",
            "source": "pick_surface",
            "requires": ["UV layer"],
            "limitations": ["Returned as hit metadata, not as an image channel."],
        },
    ]
    unsupported = [
        {"name": name, "reason": "No native channel implementation."}
        for name in ("world_position", "instance_id", "material_id", "wireframe", "rig_overlay", "weight_overlay")
    ]
    return {
        "blender_version": bpy.app.version_string,
        "online_access": bool(getattr(bpy.app, "online_access", True)),
        "engines": engines,
        "workbench": _workbench(),
        "image_modes": list(MODES),
        "modes": {
            "live_ui": not background,
            "headless": background,
            "render_fallback": True,
            "view_kinds": {"current_viewport": False, "scene_camera": True, "diagnostic": True},
            "projections": {"perspective": True, "orthographic": True, "panoramic": False},
        },
        "viewport": {
            "capture": bool(getattr(bpy.context, "window", None)) and not background,
            "navigation": True,
            "source": "Window.screenshot",
            "headless": background,
            "max_width": 1920,
            "limitations": ["GUI-only", "semantic navigation; arbitrary UI clicks are not implemented"],
        },
        "ui_control": {
            "available": bool(getattr(bpy.context, "window_manager", None) and getattr(bpy.context.window_manager, "windows", None)) and not background,
            "headless": background,
            "actions": [
                "workspace.set", "mode.set", "shading.set", "overlay.set", "gizmo.set",
                "region.set", "view.axis", "view.perspective", "view.frame_all",
                "area.type.set",
            ],
            "stale_token": "ui_token",
            "limitations": [
                "Semantic state changes only; native widget/menu/mouse automation is not implemented.",
                "workspace.set is deferred until the current UI handler returns and returns partial status.",
            ],
        },
        "channels": {"supported": supported, "conditional": conditional, "unsupported": unsupported},
        "delivery": {
            "image": {
                "inline_image": {"implemented": True, "tested": True},
                "verified_client_resource": {"implemented": False, "tested": False},
            },
            "numeric": {
                "inline_small_result": {"implemented": True},
                "artifact_reference": {"implemented": True},
            },
        },
        "coordinates": {
            "pixel_convention": "top_left_pixel_edges_xy",
            "source_pixels": "Observation source raster; no implicit DPI conversion.",
            "display_pixels": "Implemented for recorded affine transforms (resize, padding, quarter-turn) with the matching transform id; rotated crops are axis-aligned only.",
            "normalized": False,
            "world_axes": "Right-handed Blender world: +X right, +Y forward, +Z up.",
            "camera_axes": "Blender camera: +X right, +Y up, -Z forward.",
            "matrix_layout": "row_major",
            "vector_convention": "column_vectors",
            "length_units": "scene_unit",
            "unit_scale": float(scene.unit_settings.scale_length) if scene else 1.0,
        },
        "limits": {
            "max_image_bytes": {"value": MAX_IMAGE_BYTES, "provenance": "configured_and_tested"},
            "max_observation_size": {"value": 2048, "provenance": "configured"},
            "request_timeout_seconds": {"value": 600, "provenance": "configured"},
            "observation_cache_limit": {"value": _CACHE_LIMIT, "provenance": "configured"},
            "session_limit": {"value": _SESSION_LIMIT, "provenance": "configured"},
        },
        "observation_store": str(STORE),
        "max_image_bytes": MAX_IMAGE_BYTES,
        "units": scene.unit_settings.system if scene else "NONE",
        "unit_scale": float(scene.unit_settings.scale_length) if scene else 1.0,
        "gpu": gpu,
        "propbr": propbr_jobs.capability(),
        "scene": scene.name if scene else None,
        "scene_revision": _scene_revision(),
        "session": {
            "session_id": session["session_id"],
            "client_profile_id": session.get("client_profile_id") or None,
            "application": "Blender",
            "application_version": bpy.app.version_string,
            "build_hash": build_hash,
            "adapter_revision": "0.4.108",
            "backend": "localhost_http",
            "created_at": session["created_at"],
            "last_seen_at": session["last_seen_at"],
        },
        "tools": [
            "candidate_inspect", "candidate_translate", "candidate_status", "candidate_accept",
            "observe_scene", "crop_observation", "pick_surface", "compare_observations",
            "list_observations", "inspect_scene", "inspect_geometry",
        ],
        "contract_tools": [
            "get_capabilities", "observe_scene", "inspect_object", "inspect_rig",
            "capture_views", "crop_observation", "pick_surface", "measure_geometry",
            "analyze_reference", "plan_next_view", "compare_observations", "validate_task_result",
        ],
        "extension_tools": [
            "bridge_clients", "candidate_list", "candidate_cancel",
            "segment_reference",
            "viewport_state",
            "viewport_frame",
            "viewport_navigate",
            "ui_context",
            "ui_observe",
            "ui_act",
            "ui_call_status",
            "inspect_mesh_seams",
            "inspect_uv_map",
            "list_scenes",
            "create_scene",
            "switch_scene",
            "list_asset_libraries",
            "search_asset_library",
            "inspect_asset",
            "append_library_asset",
            "assign_asset_catalog",
            "list_terrain_assets",
            "import_terrain_asset",
            "create_checkpoint",
            "list_checkpoints",
            "restore_checkpoint",
            "transform_observation",
            "inspect_uv_overlap",
            "inspect_uv_metrics",
            "inspect_uv_artifacts",
            "inspect_texture_alignment",
            "inspect_evaluated_mesh",
            "comfy_queue",
            "submit_comfy_workflow",
            "get_comfy_job",
            "cancel_comfy_job",
            "list_comfy_templates",
            "submit_comfy_template",
            "add_rule",
            "list_rules",
            "update_rule",
            "remove_rule",
            "add_moodboard_image",
            "list_moodboard_images",
            "inspect_moodboard_image",
            "crop_moodboard_image",
            "arrange_moodboard_grid",
            "view_moodboard_video",
            "search_documentation",
            "submit_render_job",
            "submit_export_job",
            "describe_propbr_operation",
            "submit_propbr_job",
            "get_render_job",
            "list_render_jobs",
            "cancel_render_job",
            "inspect_material",
            "inspect_paint_channels",
            "inspect_paint_layer_stack",
            "inspect_assembly",
            "inspect_spatial_constraints",
            "measure_groups",
            "move_groups",
            "scene_graph_query",
            "list_recent_projects",
            "create_layered_material",
            "create_procedural_material",
            "set_paint_layer",
            "remove_paint_layer",
            "save_paint_project",
            "list_paint_projects",
            "load_paint_project",
            "remove_paint_project",
            "inspect_deformation",
            "inspect_animation",
            "inspect_node_tree",
            "list_asset_catalogs",
            "open_recent_project",
            "save_current_blend",
            "list_operations",
            "get_operation",
            "operations_for_object",
            "operation_history_summary",
            "set_operation_lease",
            "prune_operations",
            "clear_operations",
        ],
        "rules": _active_rule_list(),
    }

def observe_scene(
    mode="rgb",
    view="three_quarter",
    frame=None,
    focus_objects=None,
    width=1024,
    height=768,
    engine="auto",
    samples=16,
    consistency="live_revision_guarded",
    camera_id=None,
):
    if mode not in MODES:
        raise ToolError(f"mode must be one of {MODES}")
    if view not in VIEW_DIRECTIONS and view != "camera":
        raise ToolError(f"view must be 'camera' or one of {sorted(VIEW_DIRECTIONS)}")
    width = max(64, min(int(width), 2048))
    height = max(64, min(int(height), 2048))
    samples = max(1, min(int(samples), 256))
    scene = bpy.context.scene
    state = capture_scene_state(scene)
    restore_report = None
    original_frame = scene.frame_current
    original_camera = scene.camera
    frame = original_frame if frame is None else int(frame)
    observation_id = uuid.uuid4().hex
    path = STORE / f"{observation_id}.png"
    _ensure_store()
    snapshot_geometry = {"ok": False, "reason": "not requested"}
    temp_camera = None
    temp_created = False
    try:
        scene.frame_set(frame)
        if camera_id:
            camera_object = bpy.data.objects.get(camera_id)
            if camera_object is None or camera_object.type != "CAMERA":
                raise ToolError(f"Camera '{camera_id}' not found")
            scene.camera = camera_object
        if view == "camera":
            if scene.camera is None:
                raise ToolError("No active camera; use a view preset or place_camera first")
            camera = scene.camera
        else:
            objects = _frame_objects(focus_objects or [])
            camera, temp_created, _saved, _names = _place_preview_camera(view, objects)
            temp_camera = camera
        original_mode, missing, mode_note, object_colors = _set_mode(scene, mode)
        try:
            _render_final(path, width, height, engine, samples)
        finally:
            _restore_mode(scene, original_mode)
        camera_data = _camera_params(camera, width, height)
        if consistency == "immutable_snapshot":
            from . import geometry_snapshot
            try:
                snapshot_geometry = geometry_snapshot.capture(
                    STORE, observation_id, camera_data, width, height, scene, frame
                )
            except Exception as exc:
                snapshot_geometry = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        scene.camera = original_camera
        scene.frame_set(original_frame)
        if temp_camera is not None:
            _drop_preview_camera(temp_camera, temp_created, original_camera)
        restore_report = restore_scene_state(scene, state)

    if not path.is_file():
        raise ToolError("Observation image was not written")
    snapshot = scene_overview()
    snapshot_path = STORE / f"{observation_id}.snapshot.json"
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    record = {
        "observation_id": observation_id,
        "created_at": time.time(),
        "scene_revision": _scene_revision(),
        "scene_name": scene.name,
        "blender_version": bpy.app.version_string,
        "blend_file": bpy.path.basename(bpy.data.filepath) if bpy.data.filepath else None,
        "frame": frame,
        "frame_subframe": float(getattr(scene, "frame_subframe", 0.0) or 0.0),
        "mode": mode,
        "view": view,
        "consistency": consistency,
        "geometry_snapshot": bool(snapshot_geometry.get("ok")),
        "geometry_snapshot_uri": snapshot_geometry.get("path"),
        "geometry_snapshot_sha256": snapshot_geometry.get("sha256"),
        "geometry_snapshot_triangles": snapshot_geometry.get("triangles"),
        "geometry_snapshot_instances": snapshot_geometry.get("instances"),
        "geometry_snapshot_note": snapshot_geometry.get("reason"),
        "restore": restore_report,
        "width": width,
        "height": height,
        "image_path": str(path),
        "image_digest": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "snapshot_uri": str(snapshot_path),
        "snapshot_sha256": hashlib.sha256(snapshot_path.read_bytes()).hexdigest(),
        "missing_channels": missing,
        "mode_note": mode_note,
        "object_colors": object_colors,
        "provenance": {"origin": "scene_native", "data_status": "measured", "mode": mode},
        "snapshot": snapshot,
        "objects": [{"name": obj.name, "type": obj.type} for obj in scene.objects],
        **camera_data,
    }
    _save(record)
    return _image_result(
        path,
        {
            "observation_id": observation_id,
            "scene_revision": record["scene_revision"],
            "frame": frame,
            "mode": mode,
            "view": view,
            "camera": camera_data["camera_name"],
            "missing_channels": missing,
            "mode_note": mode_note,
            "object_colors": object_colors,
            "consistency": consistency,
            "geometry_snapshot": bool(snapshot_geometry.get("ok")),
            "geometry_snapshot_triangles": snapshot_geometry.get("triangles"),
            "geometry_snapshot_note": snapshot_geometry.get("reason"),
            "restore": restore_report,
            "snapshot": record["snapshot"],
        },
    )


def crop_observation(observation_id, x0, y0, x1, y1, padding=0):
    parent = _load(observation_id)
    source_path = parent.get("source_image_path") or parent["image_path"]
    source_sha = parent.get("source_image_sha256") or parent.get("image_sha256")
    pixels = _load_pixels(source_path)
    height, width = pixels.shape[:2]
    x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ToolError(f"Crop rectangle ({x0}, {y0})-({x1}, {y1}) is outside {width}x{height}")
    top = height - y1
    bottom = height - y0
    crop = pixels[top:bottom, x0:x1].copy()
    new_id = uuid.uuid4().hex
    path = STORE / f"{new_id}.png"
    _save_array_png(crop, path)
    record = {
        **parent,
        "observation_id": new_id,
        "created_at": time.time(),
        "parent_id": observation_id,
        "crop": {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "scale": 1.0, "source_width": width, "source_height": height},
        "source_image_path": source_path,
        "source_image_sha256": source_sha,
        "width": x1 - x0,
        "height": y1 - y0,
        "image_path": str(path),
        "image_digest": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "provenance": {**parent.get("provenance", {}), "derived_from": observation_id, "operation": "crop"},
    }
    _save(record)
    return _image_result(
        path,
        {
            "observation_id": new_id,
            "parent_id": observation_id,
            "crop": record["crop"],
            "coordinate_map": {"source_x": x0, "source_y": y0, "scale": 1.0},
            "scene_revision": parent["scene_revision"],
        },
    )


def list_observations(limit=20):
    _ensure_store()
    records = []
    for path in sorted(STORE.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        if not _ID.match(path.stem):
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        records.append(
            {
                key: record.get(key)
                for key in (
                    "observation_id", "created_at", "scene_revision", "scene_name", "frame",
                    "mode", "view", "width", "height", "parent_id", "missing_channels",
                )
            }
        )
        if len(records) >= max(1, min(int(limit), 100)):
            break
    return {"count": len(records), "observations": records}


def compare_observations(before_id, after_id, threshold=0.02):
    before = _load(before_id)
    after = _load(after_id)
    a = _load_pixels(before["image_path"])
    b = _load_pixels(after["image_path"])
    if a.shape != b.shape:
        raise ToolError(f"Image sizes differ: {a.shape[1]}x{a.shape[0]} vs {b.shape[1]}x{b.shape[0]}")
    threshold = max(0.0, min(float(threshold), 1.0))
    diff = np.abs(a[:, :, :3] - b[:, :, :3])
    changed = diff.max(axis=2) > threshold
    height, width = changed.shape
    rows = np.where(changed.any(axis=1))[0]
    columns = np.where(changed.any(axis=0))[0]
    bbox = None
    if rows.size:
        bbox = {
            "x0": int(columns.min()),
            "y0": int(height - 1 - rows.max()),
            "x1": int(columns.max()) + 1,
            "y1": int(height - rows.min()),
        }
    heat = np.empty((height, width, 4), dtype=np.float32)
    gray = (diff.mean(axis=2) * 2.0).clip(0.0, 1.0)
    heat[:, :, 0] = gray
    heat[:, :, 1] = 0.08
    heat[:, :, 2] = 0.08
    heat[:, :, 3] = 1.0
    new_id = uuid.uuid4().hex
    path = STORE / f"{new_id}.png"
    _save_array_png(heat, path)
    metrics = {
        "mean_abs": round(float(diff.mean()), 6),
        "max_abs": round(float(diff.max()), 6),
        "changed_pixels": int(changed.sum()),
        "changed_fraction": round(float(changed.mean()), 6),
        "bbox": bbox,
    }
    record = {
        "observation_id": new_id,
        "created_at": time.time(),
        "scene_revision": after["scene_revision"],
        "mode": "compare",
        "width": width,
        "height": height,
        "image_path": str(path),
        "image_digest": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "provenance": {"origin": "derived", "data_status": "measured", "operation": "compare"},
        "before_id": before_id,
        "after_id": after_id,
        "metrics": metrics,
    }
    _save(record)
    return _image_result(
        path,
        {
            "observation_id": new_id,
            "before_id": before_id,
            "after_id": after_id,
            "before_revision": before["scene_revision"],
            "after_revision": after["scene_revision"],
            "threshold": threshold,
            **metrics,
        },
    )


TOOLS = {
    "vision_get_capabilities": {
        "fn": get_capabilities,
        "description": "Runtime capabilities for vision: Blender version, render engines, Workbench, GPU, supported observation modes, units and the observation store.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "vision_observe_scene": {
        "fn": observe_scene,
        "description": (
            "Create an immutable observation: one coordinated image + scene snapshot + scene_revision + camera, "
            "frame and units. mode='rgb' uses scene materials, 'neutral' and 'object_id' use diagnostic Workbench "
            "modes. Use pick_surface or crop_observation on the returned observation_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": list(MODES), "default": "rgb"},
                "view": {"type": "string", "enum": ["camera", *VIEW_DIRECTIONS], "default": "three_quarter"},
                "frame": {"type": ["integer", "null"], "default": None},
                "focus_objects": {"type": "array", "items": {"type": "string"}, "default": []},
                "width": {"type": "integer", "default": 1024, "minimum": 64, "maximum": 2048},
                "height": {"type": "integer", "default": 768, "minimum": 64, "maximum": 2048},
                "engine": {"type": "string", "default": "auto"},
                "samples": {"type": "integer", "default": 16, "minimum": 1, "maximum": 256},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "vision_crop_observation": {
        "fn": crop_observation,
        "description": "Crop a full-resolution fragment from an observation and return a new observation with the source coordinate map.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string"},
                "x0": {"type": "integer"}, "y0": {"type": "integer"},
                "x1": {"type": "integer"}, "y1": {"type": "integer"},
                "padding": {"type": "integer", "default": 0, "minimum": 0, "maximum": 128},
            },
            "required": ["observation_id", "x0", "y0", "x1", "y1"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "vision_compare_observations": {
        "fn": compare_observations,
        "description": "Compare two observations pixel by pixel. Returns changed fraction, maximum/mean difference, changed bounding box and a heatmap image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_id": {"type": "string"},
                "after_id": {"type": "string"},
                "threshold": {"type": "number", "default": 0.02, "minimum": 0, "maximum": 1},
            },
            "required": ["before_id", "after_id"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "list_observations": {
        "fn": list_observations,
        "description": "List recent observations with ids, revisions, modes, sizes and missing channels.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100}},
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

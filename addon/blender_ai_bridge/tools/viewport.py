# SPDX-License-Identifier: GPL-3.0-or-later
"""GUI-only viewport capture and semantic viewport navigation."""

from __future__ import annotations

import json
import math
import tempfile
import time
import uuid
from pathlib import Path

import bpy
import numpy as np

from .contract import _error, _request, _result
from .render import _image_result, _scene_revision
from .vision import _save_array_png
from .vision_contract import envelope
from mathutils import Vector

VIEWPORT_DIR = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "viewport"
MAX_VIEWPORT_BYTES = 8 * 1024 * 1024
MAX_VIEWPORT_WIDTH = 1920
DEFAULT_VIEWPORT_WIDTH = 960
ACTIONS = {
    "orbit_left": "ORBITLEFT",
    "orbit_right": "ORBITRIGHT",
    "orbit_up": "ORBITUP",
    "orbit_down": "ORBITDOWN",
    "pan_left": "PANLEFT",
    "pan_right": "PANRIGHT",
    "pan_up": "PANUP",
    "pan_down": "PANDOWN",
    "zoom_in": "ZOOMIN",
    "zoom_out": "ZOOMOUT",
    "frame_selected": "FRAME_SELECTED",
    "center_cursor": "CENTER_CURSOR",
}


def _ensure_dir():
    VIEWPORT_DIR.mkdir(parents=True, exist_ok=True)


def _windows():
    return list(getattr(bpy.context.window_manager, "windows", []) or [])


# Focus: a POST_PIXEL draw callback records, per 3D area, when its view last changed (orbit,
# pan, zoom, camera toggle). Blender exposes no "active area" outside UI events, and the area
# whose view is being moved is the one in use (agent viewport_navigate counts too). Bounded;
# cleared on reload.
_FOCUS = {}
_FOCUS_HANDLE = []
MAX_FOCUS_AREAS = 64


def _focus_draw():
    area = getattr(bpy.context, "area", None)
    region_3d = getattr(bpy.context, "region_data", None)
    if area is None or region_3d is None:
        return
    try:
        view = (tuple(round(float(value), 4) for row in region_3d.view_matrix for value in row),
                region_3d.view_perspective)
    except Exception:
        return
    key = area.as_pointer()
    now = time.monotonic()
    row = _FOCUS.get(key)
    if row is None:
        if len(_FOCUS) >= MAX_FOCUS_AREAS:
            _FOCUS.clear()
        _FOCUS[key] = {"view": view, "navigated": 0.0, "drawn": now}
        return
    if row["view"] != view:
        row["view"] = view
        row["navigated"] = now
    row["drawn"] = now


def install_focus_tracking():
    if bpy.app.background or _FOCUS_HANDLE:
        return
    _FOCUS_HANDLE.append(bpy.types.SpaceView3D.draw_handler_add(_focus_draw, (), "WINDOW", "POST_PIXEL"))


def remove_focus_tracking():
    while _FOCUS_HANDLE:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_FOCUS_HANDLE.pop(), "WINDOW")
        except Exception:
            pass
    _FOCUS.clear()


def _usable(area):
    region = next((item for item in area.regions if item.type == "WINDOW"), None)
    if region is None or getattr(area.spaces.active, "region_3d", None) is None:
        return None
    return region


def select_view3d(window_index=-1, area_index=-1):
    """Pick the 3D Viewport to read or capture.

    window_index/area_index >= 0 select explicitly. window_index=-1 searches every window:
    the area whose view the owner changed most recently, else the largest 3D area.
    Returns window, window_index, area_index, area, region and selected_by."""
    if bpy.app.background:
        raise RuntimeError("headless")
    windows = _windows()
    if not windows:
        raise RuntimeError("headless")
    if window_index >= len(windows) or window_index < -1:
        raise ValueError(f"window_index {window_index} is outside -1..{len(windows) - 1}")
    if window_index < 0 and area_index >= 0:
        window_index = 0
    scope = [window_index] if window_index >= 0 else range(len(windows))
    candidates = []
    for index in scope:
        areas = list(windows[index].screen.areas)
        for position, area in enumerate(areas):
            if area.type != "VIEW_3D":
                continue
            region = _usable(area)
            if region is not None:
                candidates.append((windows[index], index, position, area, region))
    if area_index >= 0:
        areas = list(windows[window_index].screen.areas)
        if area_index >= len(areas) or areas[area_index].type != "VIEW_3D":
            raise ValueError(f"area_index {area_index} is not a VIEW_3D area")
        match = next((item for item in candidates if item[2] == area_index), None)
        if match is None:
            raise LookupError("VIEW_3D has no WINDOW region or RegionView3D")
        return (*match, "explicit")
    if not candidates:
        raise LookupError("This window has no VIEW_3D area" if window_index >= 0 else "No window has a VIEW_3D area")
    navigated = [item for item in candidates if _FOCUS.get(item[3].as_pointer(), {}).get("navigated", 0.0) > 0.0]
    if navigated:
        best = max(navigated, key=lambda item: _FOCUS[item[3].as_pointer()]["navigated"])
        return (*best, "last_navigated")
    best = max(candidates, key=lambda item: item[3].width * item[3].height)
    return (*best, "largest_in_window" if window_index >= 0 else "largest_3d_area")


def _view3d_target(window_index=-1, area_index=-1):
    window, window_index, area_index, area, region, _reason = select_view3d(window_index, area_index)
    return window, window_index, area_index, area, region


def target_description(window, window_index, area_index, area, region, selected_by):
    """What was captured, for responses: lets the agent and the owner check the right view."""
    from .. import server
    space = area.spaces.active
    windows = _windows()
    return {
        "window_index": window_index,
        "window_count": len(windows),
        "screen": window.screen.name,
        "workspace": getattr(window.workspace, "name", None),
        "area_index": area_index,
        "area_size": [int(area.width), int(area.height)],
        "region_size": [int(region.width), int(region.height)],
        "shading": getattr(space.shading, "type", None),
        "perspective": getattr(space.region_3d, "view_perspective", None),
        "selected_by": selected_by,
        "instance_id": server.STATE.get("instance_id"),
        "blend_file": bpy.path.basename(bpy.data.filepath) if bpy.data.filepath else None,
    }


def _region_3d(area):
    return area.spaces.active.region_3d


def _vector(values):
    return [round(float(value), 6) for value in values]


def _viewport_snapshot(window, window_index, area_index, area, region):
    rv = _region_3d(area)
    space = area.spaces.active
    return {
        "window_index": window_index,
        "window_size": [int(window.width), int(window.height)],
        "screen": window.screen.name,
        "area_index": area_index,
        "area": {
            "type": area.type,
            "x": int(area.x),
            "y": int(area.y),
            "width": int(area.width),
            "height": int(area.height),
        },
        "region": {
            "type": region.type,
            "x": int(region.x),
            "y": int(region.y),
            "width": int(region.width),
            "height": int(region.height),
        },
        "shading": {
            "type": getattr(space.shading, "type", None),
            "overlays": bool(getattr(getattr(space, "overlay", None), "show_overlays", False)),
            "gizmos": bool(getattr(space, "show_gizmo", False)),
        },
        "region_3d": {
            "is_perspective": bool(getattr(rv, "is_perspective", False)),
            "view_rotation": _vector(getattr(rv, "view_rotation", [])),
            "view_location": _vector(getattr(rv, "view_location", [])),
            "view_distance": round(float(getattr(rv, "view_distance", 0.0)), 6),
        },
    }


def _state_data(window, window_index, area_index, area, region):
    scene = bpy.context.scene
    view_layer = bpy.context.view_layer
    active = view_layer.objects.active if view_layer else None
    selected = sorted(obj.name for obj in view_layer.objects if obj.select_get()) if view_layer else []
    return {
        "headless": False,
        "window_count": len(_windows()),
        "viewport": _viewport_snapshot(window, window_index, area_index, area, region),
        "scene": scene.name if scene else None,
        "scene_revision": _scene_revision(),
        "frame": int(scene.frame_current) if scene else None,
        "mode": bpy.context.mode,
        "active": active.name if active else None,
        "selected": selected,
        "units": {
            "system": scene.unit_settings.system if scene else None,
            "scale_length": round(float(scene.unit_settings.scale_length), 6) if scene else None,
        },
        "ui_scale": round(float(getattr(bpy.context.preferences.system, "ui_scale", 1.0)), 3),
    }


def viewport_state(window_index=-1, area_index=-1):
    request_id = _request()
    try:
        window, window_index, area_index, area, region, selected_by = select_view3d(window_index, area_index)
    except RuntimeError:
        return _error(
            "HEADLESS_VIEWPORT_UNAVAILABLE",
            "Viewport state is unavailable in background mode or without a GUI window",
            {"headless": bool(bpy.app.background)},
            request_id,
        )
    except (ValueError, LookupError) as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    data = _state_data(window, window_index, area_index, area, region)
    data["target"] = target_description(window, window_index, area_index, area, region, selected_by)
    return _result(envelope(request_id, "complete", data, []))


def _capture(window, area, region, max_width, use_alpha):
    if max_width <= 0:
        max_width = DEFAULT_VIEWPORT_WIDTH
    max_width = min(int(max_width), MAX_VIEWPORT_WIDTH)
    x0, y0 = int(region.x), int(region.y)
    x1 = min(int(window.width), x0 + int(region.width))
    y1 = min(int(window.height), y0 + int(region.height))
    if x1 <= x0 or y1 <= y0:
        raise ValueError("Viewport region is empty")
    started = time.perf_counter()
    shot = window.screenshot(region=((x0, y0), (x1, y1)), use_alpha=bool(use_alpha))
    capture_seconds = time.perf_counter() - started
    height, width = int(shot.shape[0]), int(shot.shape[1])
    raw = shot.tobytes()
    array = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4))
    if width > max_width:
        target_width = max_width
        target_height = max(1, int(round(height * target_width / width)))
        rows = np.linspace(0, height - 1, target_height).astype(np.int32)
        columns = np.linspace(0, width - 1, target_width).astype(np.int32)
        array = array[rows][:, columns]
    height, width = array.shape[:2]
    pixels = np.ascontiguousarray(array, dtype=np.float32) / 255.0
    _ensure_dir()
    path = VIEWPORT_DIR / f"viewport-{uuid.uuid4().hex}.png"
    started = time.perf_counter()
    _save_array_png(pixels, path.as_posix())
    encode_seconds = time.perf_counter() - started
    return path, width, height, capture_seconds, encode_seconds


def viewport_frame(window_index=-1, area_index=-1, max_width=DEFAULT_VIEWPORT_WIDTH, use_alpha=False):
    request_id = _request()
    try:
        window, window_index, area_index, area, region, selected_by = select_view3d(window_index, area_index)
    except RuntimeError:
        return _error(
            "HEADLESS_VIEWPORT_UNAVAILABLE",
            "Viewport capture is unavailable in background mode or without a GUI window",
            {"headless": bool(bpy.app.background)},
            request_id,
        )
    except (ValueError, LookupError) as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    try:
        path, width, height, capture_seconds, encode_seconds = _capture(
            window, area, region, int(max_width), bool(use_alpha)
        )
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {}, request_id)
    result = _image_result(
        path,
        {
            "kind": "viewport_frame",
            "window_index": window_index,
            "area_index": area_index,
            "target": target_description(window, window_index, area_index, area, region, selected_by),
            "screen": window.screen.name,
            "region": {
                "x": int(region.x),
                "y": int(region.y),
                "width": int(region.width),
                "height": int(region.height),
            },
            "width": width,
            "height": height,
            "max_width": int(max_width),
            "use_alpha": bool(use_alpha),
            "capture_ms": round(capture_seconds * 1000, 2),
            "encode_ms": round(encode_seconds * 1000, 2),
            "scene_revision": _scene_revision(),
            "pixel_coordinate_convention": "viewport_top_left_after_png_encoding",
        },
    )
    return result


def viewport_navigate(
    action,
    window_index=-1,
    area_index=-1,
    amount=0.1,
    steps=1,
):
    request_id = _request()
    if action not in ACTIONS:
        return _error("INVALID_INPUT", f"Unknown viewport action: {action}", {"actions": sorted(ACTIONS)}, request_id)
    if steps < 1 or steps > 20:
        return _error("INVALID_INPUT", "steps must be between 1 and 20", {"steps": steps}, request_id)
    try:
        window, window_index, area_index, area, region = _view3d_target(window_index, area_index)
    except RuntimeError:
        return _error(
            "HEADLESS_VIEWPORT_UNAVAILABLE",
            "Viewport navigation is unavailable in background mode or without a GUI window",
            {"headless": bool(bpy.app.background)},
            request_id,
        )
    except (ValueError, LookupError) as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    before = _viewport_snapshot(window, window_index, area_index, area, region)
    result_set = set()
    try:
        with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
            if action.startswith("orbit_"):
                result_set = set(bpy.ops.view3d.view_orbit(type=ACTIONS[action], angle=float(amount)))
            elif action.startswith("pan_"):
                rv = _region_3d(area)
                distance = max(1e-6, float(rv.view_distance)) * max(0.01, float(amount)) * int(steps)
                right = rv.view_rotation @ Vector((1.0, 0.0, 0.0))
                up = rv.view_rotation @ Vector((0.0, 1.0, 0.0))
                if action == "pan_right":
                    rv.view_location = rv.view_location + right * distance
                elif action == "pan_left":
                    rv.view_location = rv.view_location - right * distance
                elif action == "pan_up":
                    rv.view_location = rv.view_location + up * distance
                elif action == "pan_down":
                    rv.view_location = rv.view_location - up * distance
                result_set = {"FINISHED"}
            elif action == "zoom_in":
                result_set = set(bpy.ops.view3d.zoom(delta=int(steps), use_cursor_init=False))
            elif action == "zoom_out":
                result_set = set(bpy.ops.view3d.zoom(delta=-int(steps), use_cursor_init=False))
            elif action == "frame_selected":
                result_set = set(bpy.ops.view3d.view_selected(use_all_regions=False))
            elif action == "center_cursor":
                result_set = set(bpy.ops.view3d.view_center_cursor())
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"action": action}, request_id)
    after = _viewport_snapshot(window, window_index, area_index, area, region)
    changed = before["region_3d"] != after["region_3d"]
    status = "complete" if "FINISHED" in result_set else "partial"
    data = {
        "action": action,
        "operator_result": sorted(result_set),
        "changed": changed,
        "before": before["region_3d"],
        "after": after["region_3d"],
        "steps": int(steps),
        "amount": float(amount),
        "scene_revision": _scene_revision(),
    }
    if result_set and "FINISHED" not in result_set:
        return _error("CAPABILITY_UNAVAILABLE", "Blender did not finish the viewport action", data, request_id)
    if action == "frame_selected" and not changed:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            "Blender finished the action but the view did not change; selected objects may be hidden or have no bounds",
            data,
            request_id,
        )
    return _result(envelope(request_id, status, data, []))


WINDOW_INDEX_HELP = ("-1 (default): search every window for the 3D Viewport whose view changed most recently, "
                     "else the largest one. >=0: that window (see target.window_count).")
AREA_INDEX_HELP = "-1 (default): pick automatically. >=0: that area of the window (must be a VIEW_3D)."

TOOLS = {
    "viewport_state": {
        "fn": viewport_state,
        "description": "Read GUI viewport state: windows, 3D Viewport area/region, shading, overlays, RegionView3D view transform, scene revision, mode and selection. GUI-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_index": {"type": "integer", "minimum": -1, "default": -1, "description": WINDOW_INDEX_HELP},
                "area_index": {"type": "integer", "minimum": -1, "default": -1, "description": AREA_INDEX_HELP},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "viewport_frame": {
        "fn": viewport_frame,
        "description": "Capture the 3D Viewport as a PNG using Window.screenshot. GUI-only; headless returns HEADLESS_VIEWPORT_UNAVAILABLE. max_width downscales the region.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_index": {"type": "integer", "minimum": -1, "default": -1, "description": WINDOW_INDEX_HELP},
                "area_index": {"type": "integer", "minimum": -1, "default": -1, "description": AREA_INDEX_HELP},
                "max_width": {"type": "integer", "minimum": 64, "maximum": 1920, "default": 960},
                "use_alpha": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "viewport_navigate": {
        "fn": viewport_navigate,
        "description": "Navigate the 3D Viewport semantically: orbit, pan, zoom, frame selected or center cursor. GUI-only; does not click arbitrary UI buttons.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": sorted(ACTIONS),
                },
                "window_index": {"type": "integer", "minimum": -1, "default": -1, "description": WINDOW_INDEX_HELP},
                "area_index": {"type": "integer", "minimum": -1, "default": -1, "description": AREA_INDEX_HELP},
                "amount": {"type": "number", "default": 0.1},
                "steps": {"type": "integer", "minimum": 1, "maximum": 20, "default": 1},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

# SPDX-License-Identifier: GPL-3.0-or-later
"""Semantic UI context, observation and actions for the live Blender window.

These tools address windows, screens, workspaces, areas and regions by stable
handles and perform explicit state changes. They never synthesize mouse clicks,
so they cannot claim native widget parity.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

import bpy

from .contract import _error, _request, _result
from .render import _image_result, _scene_revision
from .viewport import DEFAULT_VIEWPORT_WIDTH, _capture, _view3d_target
from .vision_contract import envelope
from . import viewport

SHADING_TYPES = ("WIREFRAME", "SOLID", "MATERIAL", "RENDERED")
VIEW_AXES = ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM")
VIEW_PERSPECTIVE = ("PERSP", "ORTHO")
REGION_OPTIONS = ("sidebar", "toolbar", "header")
MODE_MAP = {
    "MESH": ("OBJECT", "EDIT", "SCULPT", "VERTEX_PAINT", "WEIGHT_PAINT", "TEXTURE_PAINT"),
    "CURVE": ("OBJECT", "EDIT", "SCULPT"),
    "SURFACE": ("OBJECT", "EDIT", "SCULPT"),
    "META": ("OBJECT", "EDIT"),
    "FONT": ("OBJECT", "EDIT"),
    "ARMATURE": ("OBJECT", "EDIT", "POSE"),
    "LATTICE": ("OBJECT", "EDIT"),
    "GPENCIL": ("OBJECT", "EDIT", "SCULPT", "PAINT_WEIGHT", "PAINT_VERTEX"),
}
MODE_ALIASES = {
    "EDIT_MESH": "EDIT",
    "EDIT_CURVES": "EDIT",
    "EDIT_SURFACE": "EDIT",
    "EDIT_METABALL": "EDIT",
    "EDIT_FONT": "EDIT",
    "EDIT_ARMATURE": "EDIT",
    "EDIT_LATTICE": "EDIT",
    "EDIT_GPENCIL": "EDIT",
    "PAINT_WEIGHT": "WEIGHT_PAINT",
    "PAINT_VERTEX": "VERTEX_PAINT",
    "PAINT_TEXTURE": "TEXTURE_PAINT",
}
ACTION_NAMES = (
    "workspace.set",
    "mode.set",
    "shading.set",
    "overlay.set",
    "gizmo.set",
    "region.set",
    "view.axis",
    "view.perspective",
    "view.frame_all",
    "area.type.set",
)
MAX_RECEIPTS = 64
RECEIPTS = OrderedDict()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _store_receipt(receipt):
    from .. import client_context
    receipt["principal_id"]=client_context.owner_key()
    RECEIPTS[receipt["receipt_id"]] = receipt
    while len(RECEIPTS) > MAX_RECEIPTS:
        RECEIPTS.popitem(last=False)


def _windows():
    return list(getattr(bpy.context.window_manager, "windows", []) or [])


def _window(window_index):
    if bpy.app.background:
        raise RuntimeError("headless")
    windows = _windows()
    if not windows:
        raise RuntimeError("headless")
    if window_index < 0 or window_index >= len(windows):
        raise ValueError(f"window_index {window_index} is outside 0..{len(windows) - 1}")
    return windows[window_index]


def _active_indices(window):
    active_window = getattr(bpy.context, "window", None)
    active_area = getattr(bpy.context, "area", None)
    active_region = getattr(bpy.context, "region", None)
    areas = list(window.screen.areas)
    window_index = None
    for index, candidate in enumerate(_windows()):
        if candidate == active_window or (active_window is None and candidate == window):
            window_index = index
            break
    area_index = next((index for index, area in enumerate(areas) if area == active_area), None)
    region_type = active_region.type if active_region is not None else None
    return window_index, area_index, region_type


def _area_target(window, area_index):
    areas = list(window.screen.areas)
    if not areas:
        raise LookupError("Window has no areas")
    if area_index < 0:
        active_area = getattr(bpy.context, "area", None)
        if active_area in areas:
            selected = active_area
        else:
            viewports = [area for area in areas if area.type == "VIEW_3D"]
            selected = max(viewports or areas, key=lambda item: item.width * item.height)
        return areas.index(selected), selected
    if area_index >= len(areas):
        raise ValueError(f"area_index {area_index} is outside 0..{len(areas) - 1}")
    return area_index, areas[area_index]


def _area_id(area):
    return f"area-{area.as_pointer():x}"


def _space_summary(space):
    summary = {"type": space.type}
    if space.type == "VIEW_3D":
        shading = getattr(space, "shading", None)
        overlay = getattr(space, "overlay", None)
        rv = getattr(space, "region_3d", None)
        summary.update(
            {
                "shading": getattr(shading, "type", None),
                "overlays": bool(getattr(overlay, "show_overlays", False)),
                "gizmos": bool(getattr(space, "show_gizmo", False)),
                "sidebar": bool(getattr(space, "show_region_ui", False)),
                "toolbar": bool(getattr(space, "show_region_toolbar", False)),
                "header": bool(getattr(space, "show_region_header", True)),
                "perspective": bool(getattr(rv, "is_perspective", False)),
                "view_rotation": [round(float(value), 6) for value in getattr(rv, "view_rotation", [])],
                "view_location": [round(float(value), 6) for value in getattr(rv, "view_location", [])],
                "view_distance": round(float(getattr(rv, "view_distance", 0.0)), 6),
            }
        )
    return summary


def _area_summary(area, selected_id=None):
    return {
        "area_index": None,
        "area_id": _area_id(area),
        "type": area.type,
        "selected": _area_id(area) == selected_id,
        "x": int(area.x),
        "y": int(area.y),
        "width": int(area.width),
        "height": int(area.height),
        "active_space": _space_summary(area.spaces.active) if area.spaces.active else None,
        "spaces": [_space_summary(space) for space in area.spaces],
        "regions": [
            {
                "type": region.type,
                "x": int(region.x),
                "y": int(region.y),
                "width": int(region.width),
                "height": int(region.height),
            }
            for region in area.regions
        ],
    }


def _window_summary(window, window_index, selected_area_id=None):
    areas = []
    for index, area in enumerate(window.screen.areas):
        entry = _area_summary(area, selected_area_id)
        entry["area_index"] = index
        areas.append(entry)
    try:
        workspace = window.workspace.name
    except Exception:
        workspace = None
    return {
        "window_index": window_index,
        "screen": window.screen.name,
        "workspace": workspace,
        "width": int(window.width),
        "height": int(window.height),
        "areas": areas,
    }


def _active_object():
    view_layer = bpy.context.view_layer
    return getattr(view_layer, "objects", None).active if view_layer else None


def _supported_modes(obj):
    if obj is None:
        return ["OBJECT"]
    return list(MODE_MAP.get(obj.type, ("OBJECT",)))


def _context_snapshot(window, window_index, area_index, area, region_type, workspace_names, screen_names):
    active = _active_object()
    active_space = area.spaces.active if area else None
    snapshot = {
        "window_index": window_index,
        "screen": window.screen.name,
        "workspace": window.workspace.name if getattr(window, "workspace", None) else None,
        "area_id": _area_id(area) if area else None,
        "area_type": area.type if area else None,
        "active_space_type": active_space.type if active_space else None,
        "region_type": region_type,
        "active_object": active.name if active else None,
        "mode": bpy.context.mode,
        "scene_revision": _scene_revision(),
    }
    if active_space is not None and active_space.type == "VIEW_3D":
        snapshot["viewport"] = _space_summary(active_space)
    snapshot["workspace_count"] = len(workspace_names)
    snapshot["screen_count"] = len(screen_names)
    return snapshot


def _ui_token(snapshot):
    ui_state = {key: value for key, value in snapshot.items() if key != "scene_revision"}
    raw = json.dumps(ui_state, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return "ui-" + hashlib.sha256(raw).hexdigest()[:16]


def _context_data(window_index=-1, area_index=-1):
    if bpy.app.background:
        raise RuntimeError("headless")
    windows = _windows()
    if not windows:
        raise RuntimeError("headless")
    if window_index < 0:
        active_window = getattr(bpy.context, "window", None)
        try:
            window_index = windows.index(active_window) if active_window in windows else 0
        except ValueError:
            window_index = 0
    if window_index >= len(windows):
        raise ValueError(f"window_index {window_index} is outside 0..{len(windows) - 1}")
    window = windows[window_index]
    resolved_index, area = _area_target(window, area_index)
    active_region = getattr(bpy.context, "region", None)
    region_type = active_region.type if active_region is not None and getattr(bpy.context, "area", None) == area else None
    workspace_names = sorted(workspace.name for workspace in bpy.data.workspaces)
    screen_names = sorted(screen.name for screen in bpy.data.screens)
    snapshot = _context_snapshot(window, window_index, resolved_index, area, region_type, workspace_names, screen_names)
    active_index, _, _ = _active_indices(window)
    return {
        "headless": False,
        "ui_token": _ui_token(snapshot),
        "target": snapshot,
        "active": {
            "window_index": active_index,
            "area_id": _area_id(getattr(bpy.context, "area", None)) if getattr(bpy.context, "area", None) else None,
            "region_type": region_type,
        },
        "windows": [
            _window_summary(candidate, index, _area_id(area) if index == window_index else None)
            for index, candidate in enumerate(windows)
        ],
        "workspaces": workspace_names,
        "screens": screen_names,
        "modes": _supported_modes(_active_object()),
        "actions": list(ACTION_NAMES),
    }


def ui_context(window_index=-1, area_index=-1):
    request_id = _request()
    try:
        data = _context_data(window_index, area_index)
    except RuntimeError:
        return _error(
            "HEADLESS_UI_UNAVAILABLE",
            "UI context is unavailable in background mode or without a GUI window",
            {"headless": bool(bpy.app.background)},
            request_id,
        )
    except (ValueError, LookupError) as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    return _result(envelope(request_id, "complete", data, []))


def ui_observe(
    window_index=-1,
    area_index=-1,
    capture=False,
    max_width=DEFAULT_VIEWPORT_WIDTH,
    use_alpha=False,
):
    request_id = _request()
    try:
        data = _context_data(window_index, area_index)
        if not capture:
            return _result(envelope(request_id, "complete", data, []))
        window, resolved_window, resolved_area, area, region = _view3d_target(
            data["target"]["window_index"], area_index
        )
    except RuntimeError:
        return _error(
            "HEADLESS_UI_UNAVAILABLE",
            "UI observation is unavailable in background mode or without a GUI window",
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
    meta = {
        "kind": "ui_observe",
        "context": data,
        "viewport": viewport._viewport_snapshot(window, resolved_window, resolved_area, area, region),
        "ui_token": data["ui_token"],
        "capture_ms": round(capture_seconds * 1000, 2),
        "encode_ms": round(encode_seconds * 1000, 2),
        "pixel_coordinate_convention": "viewport_top_left_after_png_encoding",
    }
    return _image_result(path, meta)


def _target_area(window_index, area_index, require_view3d):
    window = _window(window_index)
    if require_view3d:
        _, resolved_window, resolved_area, area, region = _view3d_target(window_index, area_index)
        if resolved_window != window_index:
            raise LookupError("Window index changed while resolving the target")
        return window, resolved_window, resolved_area, area, region
    resolved_index, area = _area_target(window, area_index)
    region = next((item for item in area.regions if item.type == "WINDOW"), None)
    return window, window_index, resolved_index, area, region


def ui_act(
    action,
    window_index=-1,
    area_index=-1,
    name="",
    mode="",
    value=None,
    expected_ui_token="",
):
    request_id = _request()
    if action not in ACTION_NAMES:
        return _error("INVALID_INPUT", f"Unknown UI action: {action}", {"actions": list(ACTION_NAMES)}, request_id)
    try:
        window, window_index, resolved_area_index, area, region = _target_area(
            window_index,
            area_index,
            require_view3d=action in {"shading.set", "view.axis", "view.perspective", "view.frame_all"},
        )
        data = _context_data(window_index, area_index)
    except RuntimeError:
        return _error(
            "HEADLESS_UI_UNAVAILABLE",
            "UI actions are unavailable in background mode or without a GUI window",
            {"headless": bool(bpy.app.background)},
            request_id,
        )
    except (ValueError, LookupError) as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)

    if expected_ui_token and expected_ui_token != data["ui_token"]:
        return _error(
            "STALE_OBSERVATION",
            "UI context changed since the expected token was issued",
            {"expected": expected_ui_token, "actual": data["ui_token"]},
            request_id,
        )

    before = _context_snapshot(
        window,
        window_index,
        resolved_area_index,
        area,
        getattr(getattr(bpy.context, "region", None), "type", None),
        data["workspaces"],
        data["screens"],
    )
    operator_result = []
    deferred = False
    try:
        if action == "workspace.set":
            if not name:
                raise ValueError("workspace.set requires name")
            workspace = bpy.data.workspaces.get(name)
            if workspace is None:
                raise ValueError(f"Unknown workspace: {name}")
            window.workspace = workspace
            deferred = True
        elif action == "mode.set":
            mode = MODE_ALIASES.get(mode, mode)
            if mode not in _supported_modes(_active_object()):
                raise ValueError(f"Mode {mode!r} is not available for the active object")
            obj = _active_object()
            if obj is None:
                raise LookupError("The scene has no active object")
            with bpy.context.temp_override(
                window=window,
                screen=window.screen,
                area=area,
                region=region,
                active_object=obj,
                selected_objects=[obj],
                selected_editable_objects=[obj],
            ):
                operator_result = sorted(set(bpy.ops.object.mode_set(mode=mode)))
        elif action == "shading.set":
            if name not in SHADING_TYPES:
                raise ValueError(f"Unknown shading type: {name}")
            space = area.spaces.active
            if getattr(space, "shading", None) is None:
                raise LookupError("The target area has no 3D shading settings")
            space.shading.type = name
        elif action == "overlay.set":
            if value is None:
                raise ValueError("overlay.set requires value")
            space = area.spaces.active
            if getattr(space, "overlay", None) is None:
                raise LookupError("The target area has no overlay settings")
            space.overlay.show_overlays = bool(value)
        elif action == "gizmo.set":
            if value is None:
                raise ValueError("gizmo.set requires value")
            space = area.spaces.active
            if not hasattr(space, "show_gizmo"):
                raise LookupError("The target area has no gizmo setting")
            space.show_gizmo = bool(value)
        elif action == "region.set":
            if name not in REGION_OPTIONS:
                raise ValueError(f"Unknown region option: {name}")
            if value is None:
                raise ValueError("region.set requires value")
            space = area.spaces.active
            attribute = {"sidebar": "show_region_ui", "toolbar": "show_region_toolbar", "header": "show_region_header"}[name]
            if not hasattr(space, attribute):
                raise LookupError(f"The target space has no {name} region setting")
            setattr(space, attribute, bool(value))
        elif action == "view.axis":
            if name not in VIEW_AXES:
                raise ValueError(f"Unknown view axis: {name}")
            if region is None:
                raise LookupError("The target area has no WINDOW region")
            with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
                operator_result = sorted(set(bpy.ops.view3d.view_axis(type=name, align_active=False)))
        elif action == "view.perspective":
            if name not in VIEW_PERSPECTIVE:
                raise ValueError(f"Unknown perspective mode: {name}")
            if region is None:
                raise LookupError("The target area has no WINDOW region")
            with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
                operator_result = sorted(set(bpy.ops.view3d.view_perspective(type=name)))
        elif action == "view.frame_all":
            if region is None:
                raise LookupError("The target area has no WINDOW region")
            with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
                operator_result = sorted(set(bpy.ops.view3d.view_all(center=False)))
        elif action == "area.type.set":
            if not name:
                raise ValueError("area.type.set requires name")
            valid = {item.identifier for item in bpy.types.Area.bl_rna.properties["type"].enum_items}
            if name not in valid:
                raise ValueError(f"Unknown area type: {name}")
            area.type = name
        else:
            raise ValueError(f"Unsupported action: {action}")
    except (ValueError, LookupError) as exc:
        return _error("INVALID_INPUT", str(exc), {"action": action}, request_id)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"action": action}, request_id)

    after_data = _context_data(window_index, -1 if action == "workspace.set" else resolved_area_index)
    after = after_data["target"]
    changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
    status = "complete"
    if operator_result and "FINISHED" not in operator_result:
        status = "partial"
    if deferred:
        status = "partial"
    payload = {
        "action": action,
        "operator_result": operator_result,
        "changed": changed,
        "before": before,
        "after": after,
        "deferred": deferred,
        "ui_token_before": data["ui_token"],
        "ui_token_after": after_data["ui_token"],
        "scene_revision": _scene_revision(),
    }
    if deferred:
        payload["requested_workspace"] = name
        payload["note"] = (
            "Blender applies workspace changes after the current UI handler returns; "
            "call ui_context or ui_observe to confirm the new workspace and ui_token."
        )
    receipt = {
        "receipt_id": uuid.uuid4().hex[:16],
        "action": action,
        "requested": {
            "window_index": window_index,
            "area_index": resolved_area_index,
            "name": name,
            "mode": mode,
            "value": value,
        },
        "status": status,
        "deferred": deferred,
        "confirmed": not deferred and status == "complete",
        "created_at": _now(),
        "ui_token_before": data["ui_token"],
        "ui_token_after": after_data["ui_token"],
        "scene_revision": payload["scene_revision"],
    }
    if deferred and action == "workspace.set":
        receipt["requested_workspace"] = name
    _store_receipt(receipt)
    payload["receipt_id"] = receipt["receipt_id"]
    payload["receipt"] = receipt
    return _result(envelope(request_id, status, payload, []))


def ui_call_status(receipt_id):
    request_id = _request()
    receipt_id = str(receipt_id or "").strip()
    if not receipt_id:
        return _error("INVALID_INPUT", "receipt_id is required", {}, request_id)
    receipt = RECEIPTS.get(receipt_id)
    if receipt is None:
        return _error("RECEIPT_NOT_FOUND", f"UI receipt '{receipt_id}' was not found in this bridge session", {"receipt_id": receipt_id}, request_id)
    from .. import client_context
    client_context.require_record_owner(receipt)
    if receipt.get("deferred") and not receipt.get("confirmed"):
        requested = receipt.get("requested") or {}
        try:
            window = _window(int(requested.get("window_index", 0)))
            current = window.workspace.name if getattr(window, "workspace", None) else None
            if current == receipt.get("requested_workspace"):
                receipt["confirmed"] = True
                receipt["status"] = "complete"
                receipt["confirmed_at"] = _now()
                try:
                    confirmed_context = _context_data(int(requested.get("window_index", 0)), requested.get("area_index", -1))
                    receipt["ui_token_after"] = confirmed_context["ui_token"]
                    receipt["workspace_after"] = confirmed_context["target"].get("workspace")
                    receipt["scene_revision"] = _scene_revision()
                except Exception:
                    pass
        except Exception:
            pass
    data = {
        "receipt": receipt,
        "confirmed": bool(receipt.get("confirmed")),
        "pending": not bool(receipt.get("confirmed")),
        "receipt_count": len(RECEIPTS),
    }
    return _result(envelope(request_id, "complete" if data["confirmed"] else "partial", data, []))


TOOLS = {
    "ui_context": {
        "fn": ui_context,
        "description": "Read semantic UI context: windows, screens, workspaces, areas, regions, active space settings, supported modes and the ui_token used for stale checks. GUI-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_index": {"type": "integer", "default": -1},
                "area_index": {"type": "integer", "default": -1},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "ui_observe": {
        "fn": ui_observe,
        "description": "Observe semantic UI context with an optional 3D Viewport PNG. Returns ui_token, window/area/region tree, active space settings and the image when capture is true. GUI-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_index": {"type": "integer", "default": -1},
                "area_index": {"type": "integer", "default": -1},
                "capture": {"type": "boolean", "default": False},
                "max_width": {"type": "integer", "minimum": 64, "maximum": 1920, "default": 960},
                "use_alpha": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "ui_act": {
        "fn": ui_act,
        "description": "Perform a semantic UI action: switch workspace, set object mode, shading, overlays, gizmos, region visibility, view axis/perspective/frame-all or area editor type. Optional expected_ui_token refuses stale UI state. GUI-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(ACTION_NAMES)},
                "window_index": {"type": "integer", "default": -1},
                "area_index": {"type": "integer", "default": -1},
                "name": {"type": "string", "default": ""},
                "mode": {"type": "string", "default": ""},
                "value": {"type": ["boolean", "number", "string", "null"]},
                "expected_ui_token": {"type": "string", "default": ""},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
    "ui_call_status": {
        "fn": ui_call_status,
        "description": "Recover a UI action receipt without executing the action again. Confirms a deferred workspace change once Blender has applied it. Receipts live in this bridge session and do not survive a reload.",
        "inputSchema": {
            "type": "object",
            "properties": {"receipt_id": {"type": "string", "minLength": 1}},
            "required": ["receipt_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

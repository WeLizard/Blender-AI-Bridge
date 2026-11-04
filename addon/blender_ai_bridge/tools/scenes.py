# SPDX-License-Identifier: GPL-3.0-or-later
"""Local scene tabs: list, create and switch scenes without saving.

Scene switching is a window binding change, not a file operation. Unsaved edits
remain in the blend file and are never saved or discarded by these tools.
"""

from __future__ import annotations

import math

import bpy
from mathutils import Vector

from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

UNSAVED_RULE = (
    "Switching scenes never saves or discards data. Unsaved edits remain in the "
    "blend file until the user saves; this tool does not write files."
)


def _windows():
    return list(getattr(bpy.context.window_manager, "windows", []) or [])


def _window(window_index):
    if bpy.app.background:
        return None
    windows = _windows()
    if not windows:
        return None
    if window_index < 0:
        active = getattr(bpy.context, "window", None)
        return active if active in windows else windows[0]
    if window_index >= len(windows):
        raise ValueError(f"window_index {window_index} is outside 0..{len(windows) - 1}")
    return windows[window_index]


def _window_bindings():
    return [
        {
            "window_index": index,
            "screen": window.screen.name if getattr(window, "screen", None) else None,
            "scene": window.scene.name if getattr(window, "scene", None) else None,
            "width": int(window.width),
            "height": int(window.height),
        }
        for index, window in enumerate(_windows())
    ]


def _initialize_scene(scene):
    source = bpy.context.scene
    if source is not None:
        for attribute in (
            "resolution_x", "resolution_y", "resolution_percentage",
            "film_transparent", "fps", "fps_base",
        ):
            try:
                setattr(scene.render, attribute, getattr(source.render, attribute))
            except (AttributeError, TypeError):
                pass
        try:
            scene.render.engine = source.render.engine
        except (AttributeError, TypeError):
            pass
        scene.frame_start = source.frame_start
        scene.frame_end = source.frame_end
        scene.frame_current = source.frame_current
        for attribute in ("system", "scale_length", "length_unit"):
            try:
                setattr(scene.unit_settings, attribute, getattr(source.unit_settings, attribute))
            except (AttributeError, TypeError):
                pass
        for attribute in ("view_transform", "look", "exposure", "gamma"):
            try:
                setattr(scene.view_settings, attribute, getattr(source.view_settings, attribute))
            except (AttributeError, TypeError):
                pass
        try:
            scene.display_settings.display_device = source.display_settings.display_device
        except (AttributeError, TypeError):
            pass
        if source.world is not None:
            scene.world = source.world

    camera_data = bpy.data.cameras.new("Camera")
    camera = bpy.data.objects.new("Camera", camera_data)
    scene.collection.objects.link(camera)
    camera.location = (7.36, -6.93, 4.96)
    direction = Vector((0.0, 0.0, 0.0)) - camera.location
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.camera = camera

    light_data = bpy.data.lights.new("Light", type="SUN")
    light_data.energy = 3.0
    light = bpy.data.objects.new("Light", light_data)
    scene.collection.objects.link(light)
    light.rotation_euler = (math.radians(50), 0.0, math.radians(30))


def _scene_summary(scene, window_indices):
    return {
        "name": scene.name,
        "is_active": bool(window_indices),
        "window_indices": window_indices,
        "object_count": len(scene.objects),
        "frame": int(scene.frame_current),
        "frame_range": [int(scene.frame_start), int(scene.frame_end)],
        "camera": scene.camera.name if scene.camera else None,
        "world": scene.world.name if scene.world else None,
        "engine": scene.render.engine,
        "unit_scale": round(float(scene.unit_settings.scale_length), 6),
    }


def _scene_data(selected=None):
    bindings = _window_bindings()
    bound = {}
    for binding in bindings:
        bound.setdefault(binding["scene"], []).append(binding["window_index"])
    active_scene = bpy.context.scene
    scenes = [_scene_summary(scene, bound.get(scene.name, [])) for scene in bpy.data.scenes]
    return {
        "blend_file": bpy.path.basename(bpy.data.filepath) if bpy.data.filepath else None,
        "saved": bool(bpy.data.filepath),
        "file_is_dirty": bool(bpy.data.is_dirty),
        "scene_count": len(scenes),
        "active_scene": active_scene.name if active_scene else None,
        "scene_revision": _scene_revision() if active_scene else None,
        "scenes": scenes,
        "windows": bindings,
        "headless": bool(bpy.app.background),
        "unsaved_state_rule": UNSAVED_RULE,
    }


def list_scenes():
    request_id = _request()
    return _result(envelope(request_id, "complete", _scene_data(), []))


def create_scene(name, switch=False, window_index=-1, initialize=True):
    request_id = _request()
    requested = str(name or "").strip()
    if not requested:
        return _error("INVALID_INPUT", "create_scene requires a non-empty name", {}, request_id)
    try:
        window = _window(window_index)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    try:
        scene = bpy.data.scenes.new(requested)
        if initialize:
            _initialize_scene(scene)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {}, request_id)

    switched = False
    deferred = False
    if switch:
        if window is None:
            warning = "Scene was created but not switched: no GUI window is available."
        else:
            try:
                window.scene = scene
                switched = True
                deferred = (getattr(window, "scene", None) or scene) != scene
                warning = None
            except Exception as exc:
                warning = f"Scene was created but switching failed: {type(exc).__name__}: {exc}"
    else:
        warning = None
    data = _scene_data()
    data.update(
        {
            "created": True,
            "initialized": bool(initialize),
            "requested_name": requested,
            "scene": _scene_summary(scene, [index for index, item in enumerate(_windows()) if item.scene == scene]),
            "switched": switched,
            "deferred": deferred,
            "warning": warning,
            "note": (
                "The scene was created without saving the file."
                if not deferred
                else "Blender applies the scene binding after the current UI handler; call list_scenes to confirm."
            ),
        }
    )
    status = "partial" if warning or deferred else "complete"
    return _result(envelope(request_id, status, data, []))


def switch_scene(name, window_index=-1, expected_scene="", expected_scene_revision=""):
    request_id = _request()
    requested = str(name or "").strip()
    if not requested:
        return _error("INVALID_INPUT", "switch_scene requires a non-empty name", {}, request_id)
    scene = bpy.data.scenes.get(requested)
    if scene is None:
        return _error(
            "INVALID_INPUT",
            f"Scene '{requested}' not found",
            {"available": sorted(item.name for item in bpy.data.scenes)},
            request_id,
        )
    try:
        window = _window(window_index)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    if window is None:
        return _error(
            "HEADLESS_SCENE_UNAVAILABLE",
            "Scene switching requires a visible Blender window",
            {"headless": bool(bpy.app.background)},
            request_id,
        )
    current = getattr(window, "scene", None) or bpy.context.scene
    if expected_scene and current.name != expected_scene:
        return _error(
            "STALE_OBSERVATION",
            "The bound scene does not match expected_scene",
            {"expected": expected_scene, "actual": current.name},
            request_id,
        )
    current_revision = _scene_revision()
    if expected_scene_revision and expected_scene_revision != current_revision:
        return _error(
            "STALE_OBSERVATION",
            "The bound scene changed since the expected revision was issued",
            {"expected": expected_scene_revision, "actual": current_revision},
            request_id,
        )
    before = {
        "scene": current.name,
        "scene_revision": current_revision,
        "frame": int(current.frame_current),
        "active_object": bpy.context.view_layer.objects.active.name if bpy.context.view_layer and bpy.context.view_layer.objects.active else None,
        "file_is_dirty": bool(bpy.data.is_dirty),
    }
    try:
        window.scene = scene
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"scene": requested}, request_id)
    bound = getattr(window, "scene", None)
    bound_name = bound.name if bound else None
    deferred = bound_name != scene.name
    data = _scene_data()
    data.update(
        {
            "before": before,
            "requested_scene": scene.name,
            "bound_scene": bound_name,
            "switched": bound_name == scene.name,
            "deferred": deferred,
            "saved": False,
            "file_is_dirty": bool(bpy.data.is_dirty),
            "note": (
                "Scene binding changed without saving the file."
                if not deferred
                else "Blender applies the scene binding after the current UI handler; call list_scenes to confirm."
            ),
        }
    )
    status = "partial" if deferred else "complete"
    return _result(envelope(request_id, status, data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "list_scenes": {
        "fn": list_scenes,
        "description": "List local scenes with window bindings, object counts, frame, camera, engine and file dirty state. Switching scenes never saves the file.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": READ_ONLY,
    },
    "create_scene": {
        "fn": create_scene,
        "description": "Create a local scene modeled on the app's New Scene: camera, light and copied render/unit/color/frame settings by default; initialize=false creates an empty scene. Optional switch binds it to the active window. Does not save or overwrite the blend file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "switch": {"type": "boolean", "default": False},
                "window_index": {"type": "integer", "default": -1},
                "initialize": {"type": "boolean", "default": True},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "switch_scene": {
        "fn": switch_scene,
        "description": "Bind an existing scene to a Blender window without saving. Optional expected_scene/expected_scene_revision refuse stale state. GUI-only.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "window_index": {"type": "integer", "default": -1},
                "expected_scene": {"type": "string", "default": ""},
                "expected_scene_revision": {"type": "string", "default": ""},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

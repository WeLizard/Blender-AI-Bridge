# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only typed animation graph inspection.

Reports actions, slots, fcurves/keyframes, NLA strips, drivers and shape-key
animation for one object. It does not judge motion quality.
"""

from __future__ import annotations

import bpy

from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_FCURVES = 500
MAX_KEYFRAMES = 2000
MAX_SHAPE_KEYS = 256


def _find_object(identifier):
    scene = bpy.context.scene
    obj = scene.objects.get(str(identifier))
    if obj is not None:
        return obj
    try:
        uid = int(identifier)
    except (TypeError, ValueError):
        return None
    return next((item for item in scene.objects if getattr(item, "session_uid", None) == uid), None)


def _action_fcurves(action):
    if action is None:
        return []
    if hasattr(action, "fcurves"):
        return [(fcurve, None) for fcurve in action.fcurves]
    results = []
    slots = {getattr(slot, "handle", None): slot for slot in getattr(action, "slots", [])}
    for layer in getattr(action, "layers", []):
        for strip in getattr(layer, "strips", []):
            if getattr(strip, "type", "") != "KEYFRAME":
                continue
            for bag in getattr(strip, "channelbags", []):
                slot = slots.get(getattr(bag, "slot_handle", None))
                identifier = getattr(slot, "identifier", None) if slot is not None else None
                for fcurve in getattr(bag, "fcurves", []):
                    results.append((fcurve, identifier))
    return results


def _action_summary(action, include_fcurves, max_fcurves, max_keyframes):
    fcurves = _action_fcurves(action)
    total_keyframes = sum(len(fcurve.keyframe_points) for fcurve, _slot in fcurves)
    data_paths = sorted({fcurve.data_path for fcurve, _slot in fcurves})
    frame_range = [round(float(value), 6) for value in getattr(action, "frame_range", (0.0, 0.0))]
    slots = []
    if hasattr(action, "slots"):
        slots = [
            {"identifier": getattr(slot, "identifier", None), "name": getattr(slot, "name_display", None), "handle": getattr(slot, "handle", None)}
            for slot in action.slots
        ]
    summary = {
        "name": action.name,
        "frame_range": frame_range,
        "fcurve_count": len(fcurves),
        "keyframe_count": total_keyframes,
        "data_paths": data_paths[:50],
        "data_path_count": len(data_paths),
        "slots": slots[:10],
        "truncated_paths": len(data_paths) > 50,
    }
    if include_fcurves:
        detail = []
        remaining = max_keyframes
        for fcurve, slot_identifier in fcurves[:max_fcurves]:
            points = list(fcurve.keyframe_points)
            frames = [round(float(point.co[0]), 6) for point in points[:remaining]]
            remaining -= len(frames)
            detail.append(
                {
                    "data_path": fcurve.data_path,
                    "array_index": int(fcurve.array_index),
                    "slot": slot_identifier,
                    "keyframe_count": len(points),
                    "frames": frames,
                    "interpolation": sorted({point.interpolation for point in points}),
                    "extrapolation": fcurve.extrapolation,
                }
            )
            if remaining <= 0:
                break
        summary["fcurves"] = detail
        summary["truncated_fcurves"] = len(fcurves) > max_fcurves or remaining <= 0
    return summary


def _driver_summary(animation_data):
    drivers = []
    for fcurve in getattr(animation_data, "drivers", []) if animation_data is not None else []:
        driver = getattr(fcurve, "driver", None)
        if driver is None:
            continue
        drivers.append(
            {
                "data_path": fcurve.data_path,
                "array_index": int(fcurve.array_index),
                "expression": driver.expression,
                "is_valid": bool(driver.is_valid),
                "is_simple_expression": bool(getattr(driver, "is_simple_expression", False)),
                "variables": len(driver.variables),
                "mute": bool(getattr(fcurve, "mute", False)),
            }
        )
    return drivers


def _nla_summary(animation_data):
    tracks = []
    for track in getattr(animation_data, "nla_tracks", []) if animation_data is not None else []:
        strips = []
        for strip in track.strips:
            strips.append(
                {
                    "name": strip.name,
                    "action": strip.action.name if getattr(strip, "action", None) else None,
                    "frame_start": round(float(strip.frame_start), 6),
                    "frame_end": round(float(strip.frame_end), 6),
                    "action_frame_start": round(float(getattr(strip, "action_frame_start", 0.0)), 6),
                    "action_frame_end": round(float(getattr(strip, "action_frame_end", 0.0)), 6),
                    "repeat": round(float(getattr(strip, "repeat", 1.0)), 6),
                    "scale": round(float(getattr(strip, "scale", 1.0)), 6),
                    "mute": bool(getattr(strip, "mute", False)),
                }
            )
        tracks.append({"name": track.name, "mute": bool(track.mute), "strips": strips})
    return tracks


def inspect_animation(object_id, action_name="", include_fcurves=False, max_fcurves=100, max_keyframes=200):
    request_id = _request()
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    try:
        max_fcurves = max(1, min(int(max_fcurves), MAX_FCURVES))
        max_keyframes = max(1, min(int(max_keyframes), MAX_KEYFRAMES))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "max_fcurves/max_keyframes must be integers", {}, request_id)
    action_name = str(action_name or "").strip()
    animation_data = getattr(obj, "animation_data", None)
    shape_keys = getattr(getattr(obj, "data", None), "shape_keys", None)
    shape_animation = getattr(shape_keys, "animation_data", None) if shape_keys is not None else None
    actions = []
    seen = set()
    sources = [(animation_data.action if animation_data is not None else None, "active")]
    for track in getattr(animation_data, "nla_tracks", []) if animation_data is not None else []:
        for strip in track.strips:
            if getattr(strip, "action", None) is not None:
                sources.append((strip.action, "nla"))
    if shape_animation is not None and shape_animation.action is not None:
        sources.append((shape_animation.action, "shape_keys"))
    for action, source in sources:
        if action is None or action.name in seen:
            continue
        seen.add(action.name)
        summary = _action_summary(action, bool(include_fcurves), max_fcurves, max_keyframes)
        summary["source"] = source
        actions.append(summary)
    if action_name:
        filtered = [action for action in actions if action["name"] == action_name]
        if not filtered:
            return _error("ACTION_NOT_FOUND", f"Animation action '{action_name}' not found on '{obj.name}'", {"actions": [action["name"] for action in actions]}, request_id)
        actions = filtered
    shape_key_count = len(shape_keys.key_blocks) if shape_keys is not None else 0
    data = {
        "object": obj.name,
        "object_type": obj.type,
        "session_uid": getattr(obj, "session_uid", None),
        "active_action": animation_data.action.name if animation_data is not None and animation_data.action else None,
        "actions": actions,
        "nla_tracks": _nla_summary(animation_data),
        "drivers": _driver_summary(animation_data) + _driver_summary(shape_animation),
        "shape_keys": {
            "has_shape_keys": shape_keys is not None,
            "key_count": shape_key_count,
            "animated": shape_animation is not None and shape_animation.action is not None,
            "action": shape_animation.action.name if shape_animation is not None and shape_animation.action else None,
            "keys": [block.name for block in shape_keys.key_blocks[:MAX_SHAPE_KEYS]] if shape_keys is not None else [],
            "truncated_keys": shape_key_count > MAX_SHAPE_KEYS,
        },
        "frame_current": bpy.context.scene.frame_current,
        "scene_frame_range": [bpy.context.scene.frame_start, bpy.context.scene.frame_end],
        "fps": bpy.context.scene.render.fps,
        "note": "Read-only animation graph summary (actions/slots/fcurves/NLA/drivers/shape keys); it is not a motion-quality verdict.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_animation": {
        "fn": inspect_animation,
        "description": "Inspect an object's animation data: active and NLA actions, Blender 5.x slots, fcurves/keyframes, drivers, shape-key animation and scene frame range. Read-only; no motion-quality verdict.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "action_name": {"type": "string", "default": ""},
                "include_fcurves": {"type": "boolean", "default": False},
                "max_fcurves": {"type": "integer", "minimum": 1, "maximum": MAX_FCURVES, "default": 100},
                "max_keyframes": {"type": "integer", "minimum": 1, "maximum": MAX_KEYFRAMES, "default": 200},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

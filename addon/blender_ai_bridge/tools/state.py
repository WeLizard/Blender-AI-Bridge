# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture and restore user-visible scene state around diagnostic operations."""

from __future__ import annotations

import bpy


def capture_scene_state(scene):
    view_layer = bpy.context.view_layer
    active = view_layer.objects.active if view_layer else None
    shading = scene.display.shading if scene.display else None
    return {
        "scene": scene.name,
        "camera": scene.camera.name if scene.camera else None,
        "frame": int(scene.frame_current),
        "subframe": float(getattr(scene, "frame_subframe", 0.0) or 0.0),
        "engine": scene.render.engine,
        "active": active.name if active else None,
        "selected": sorted(obj.name for obj in view_layer.objects if obj.select_get()) if view_layer else [],
        "mode": getattr(active, "mode", "OBJECT") if active else "OBJECT",
        "shading": {
            "light": shading.light,
            "color_type": shading.color_type,
            "single_color": tuple(shading.single_color),
        }
        if shading
        else None,
    }


def restore_scene_state(scene, before):
    errors = []

    def attempt(label, function):
        try:
            function()
        except Exception as exc:
            errors.append({"state": label, "error": f"{type(exc).__name__}: {exc}"})

    camera = bpy.data.objects.get(before["camera"]) if before.get("camera") else None
    attempt("camera", lambda: setattr(scene, "camera", camera))
    attempt("frame", lambda: scene.frame_set(before["frame"], subframe=before.get("subframe", 0.0)))
    attempt("engine", lambda: setattr(scene.render, "engine", before["engine"]))

    view_layer = bpy.context.view_layer
    if view_layer:
        active = bpy.data.objects.get(before["active"]) if before.get("active") else None

        def restore_selection():
            for obj in view_layer.objects:
                obj.select_set(False)
            for name in before.get("selected", []):
                obj = bpy.data.objects.get(name)
                if obj is not None:
                    obj.select_set(True)
            view_layer.objects.active = active

        attempt("selection", restore_selection)
        current_mode = getattr(active, "mode", "OBJECT") if active else "OBJECT"
        wanted_mode = before.get("mode", "OBJECT")
        if active is not None and current_mode != wanted_mode and wanted_mode in {
            "OBJECT", "EDIT", "SCULPT", "POSE", "PAINT_WEIGHT", "PAINT_VERTEX", "PAINT_TEXTURE"
        }:
            attempt("mode", lambda: bpy.ops.object.mode_set(mode=wanted_mode))

    shading_state = before.get("shading")
    if shading_state and scene.display and scene.display.shading:
        shading = scene.display.shading
        attempt("shading.light", lambda: setattr(shading, "light", shading_state["light"]))
        attempt("shading.color_type", lambda: setattr(shading, "color_type", shading_state["color_type"]))
        attempt("shading.single_color", lambda: setattr(shading, "single_color", shading_state["single_color"]))

    after = capture_scene_state(scene)
    restored = {
        key: after.get(key) == before.get(key)
        for key in ("camera", "frame", "subframe", "engine", "active", "selected", "mode", "shading")
        if key in before
    }
    for key, ok in restored.items():
        if not ok and not any(item["state"] == key for item in errors):
            errors.append({"state": key, "error": "value differs after restore"})
    return {"ok": not errors, "before": before, "after": after, "errors": errors}

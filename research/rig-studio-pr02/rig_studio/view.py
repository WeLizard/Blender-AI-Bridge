"""Inspect live Blender views and capture explicit UI or viewport evidence."""

import hashlib
import os
import tempfile

from . import core
from .window import runtime_id, resolve_window


def _view_state(view):
    return {"perspective": view.view_perspective,
            "rotation_wxyz": [float(value) for value in view.view_rotation],
            "location": [float(value) for value in view.view_location],
            "distance": float(view.view_distance)}


def _area_state(area):
    result = {"area_id": runtime_id(area), "type": area.type,
              "rectangle": [area.x, area.y, area.width, area.height]}
    if area.type == "VIEW_3D":
        space = area.spaces.active
        region = next((region for region in area.regions if region.type == "WINDOW"), None)
        result["region_id"] = runtime_id(region) if region else None
        result["region_rectangle"] = ([region.x, region.y, region.width, region.height]
                                      if region else None)
        result["views"] = [_view_state(view) for view in space.region_quadviews]
        if not result["views"] and space.region_3d is not None:
            result["views"] = [_view_state(space.region_3d)]
        result["quad_view"] = len(space.region_quadviews) == 4
    return result


def inspect(context):
    manager = getattr(context, "window_manager", None)
    windows = list(manager.windows) if manager is not None else []
    return {"windows": [{"window_id": runtime_id(window),
                         "workspace": window.workspace.name if window.workspace else None,
                         "scene": window.scene.name if window.scene else None,
                         "screen": window.screen.name if window.screen else None,
                         "areas": [_area_state(area) for area in window.screen.areas]
                         if window.screen else []} for window in windows]}


def _resolve_area(window, area_id):
    if not isinstance(area_id, str):
        core.fail("schema", "area_id must be a runtime ID from view.inspect")
    for area in window.screen.areas if window.screen else ():
        if runtime_id(area) == area_id:
            if area.type != "VIEW_3D":
                core.fail("context", "Selected area is not a 3D Viewport")
            region = next((region for region in area.regions if region.type == "WINDOW"), None)
            if region is None or region.width < 2 or region.height < 2:
                core.fail("context", "Viewport window region has no drawable dimensions")
            return area, region
    core.fail("stale_area", "Area ID is no longer in this Blender window; inspect again")


def _image_evidence(path):
    """Validate an actual Blender PNG; the temporary Image ID is removed."""
    import bpy
    if not os.path.isfile(path) or os.path.getsize(path) < 64:
        core.fail("capture_failed", "Blender did not write a usable PNG")
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width < 2 or height < 2 or image.channels < 3:
            core.fail("capture_failed", "Captured image has invalid dimensions or channels")
        bright = 0
        count = 0
        for y in range(0, height, max(1, height // 32)):
            for x in range(0, width, max(1, width // 32)):
                index = (y * width + x) * image.channels
                count += 1
                if max(image.pixels[index], image.pixels[index + 1], image.pixels[index + 2]) > 0.02:
                    bright += 1
        return {"width": width, "height": height, "sampled": count,
                "nonblack_samples": bright}
    finally:
        bpy.data.images.remove(image)


def _capture_viewport(context, window, area, region, path):
    import bpy
    scene = window.scene
    if scene is None:
        core.fail("context", "Blender window has no scene")
    render = scene.render
    settings = render.image_settings
    old = (render.filepath, render.resolution_x, render.resolution_y,
           render.resolution_percentage, getattr(settings, "media_type", None),
           settings.file_format, settings.color_mode)
    try:
        render.filepath = path
        render.resolution_x = region.width
        render.resolution_y = region.height
        render.resolution_percentage = 100
        if old[4] is not None:
            settings.media_type = "IMAGE"
        settings.file_format = "PNG"
        settings.color_mode = "RGB"
        with context.temp_override(window=window, area=area, region=region, scene=scene):
            if not bpy.ops.render.opengl.poll():
                core.fail("capture_failed", "Viewport render is unavailable in this context")
            status = bpy.ops.render.opengl(write_still=True, view_context=True)
        if "FINISHED" not in status:
            core.fail("capture_failed", "Viewport render did not finish")
    finally:
        render.filepath, render.resolution_x, render.resolution_y = old[:3]
        render.resolution_percentage = old[3]
        if old[4] is not None:
            settings.media_type = old[4]
        settings.file_format, settings.color_mode = old[5:]


def capture(context, command):
    import bpy
    from . import window as window_module
    if bpy.app.background:
        core.fail("context", "Capture requires an interactive Blender window")
    kind = command.get("kind", "ui_area")
    if kind not in {"ui_area", "ui_window", "viewport_area"}:
        core.fail("schema", "kind must be ui_area, ui_window, or viewport_area")
    identifier = command.get("window_id")
    window = resolve_window(context, identifier)
    area = region = None
    if kind != "ui_window":
        area, region = _resolve_area(window, command.get("area_id"))
        if kind == "viewport_area" and len(area.spaces.active.region_quadviews) == 4:
            core.fail("ambiguous_view", "Quad View has four views; use ui_area or ui_window to capture all four")
    elif "area_id" in command:
        core.fail("schema", "ui_window does not accept area_id")
    path = command.get("path")
    if not isinstance(path, str) or not os.path.isabs(path) or not path.lower().endswith(".png"):
        core.fail("schema", "path must be an absolute .png filename")
    overwrite = command.get("overwrite", False)
    if type(overwrite) is not bool:
        core.fail("schema", "overwrite must be a Boolean")
    if os.path.lexists(path) and not overwrite:
        core.fail("file_exists", "Capture path already exists; pass overwrite=true explicitly")
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        core.fail("path_missing", "Capture output directory does not exist")
    os_windows = window_module._os_windows()
    if os_windows and all(item["minimized"] for item in os_windows):
        core.fail("window_minimized", "All Blender OS windows are minimized; restore the target HWND first")
    if len(os_windows) > 1 and any(item["minimized"] or not item["visible"] for item in os_windows):
        core.fail("ambiguous_window", "Blender has multiple OS windows and one is hidden or minimized; target HWND cannot be mapped to this bpy window")
    if len(os_windows) == 1 and not os_windows[0]["visible"]:
        core.fail("window_hidden", "Blender OS window is hidden; restore its HWND before capture")
    fd, temporary = tempfile.mkstemp(prefix=".rig_studio_capture_", suffix=".png", dir=directory)
    os.close(fd)
    os.unlink(temporary)
    try:
        if kind == "viewport_area":
            _capture_viewport(context, window, area, region, temporary)
        else:
            override = {"window": window}
            if area is not None:
                override.update(area=area, region=region)
            with context.temp_override(**override):
                operator = (bpy.ops.screen.screenshot_area if kind == "ui_area"
                            else bpy.ops.screen.screenshot)
                try:
                    operator.get_rna_type()
                except (AttributeError, RuntimeError):
                    core.fail("capability", "This Blender version has no " + kind + " screenshot operator")
                if not operator.poll():
                    core.fail("capture_failed", "Blender screenshot operator is unavailable")
                status = operator(filepath=temporary)
            if "FINISHED" not in status:
                core.fail("capture_failed", "Blender screenshot did not finish")
        evidence = _image_evidence(temporary)
        evidence["low_information"] = evidence["nonblack_samples"] == 0
        if evidence["low_information"] and kind != "viewport_area":
            core.fail("low_information", "Captured image is near black; the window may not be redrawn")
        with open(temporary, "rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        if overwrite:
            os.replace(temporary, path)
        else:
            # Hard link creation fails if another writer created path during capture.
            try:
                os.link(temporary, path)
            except FileExistsError:
                core.fail("file_exists", "Capture path was created during capture; existing file was preserved")
            os.unlink(temporary)
        return {"path": path, "kind": kind, "sha256": digest,
                "window_id": identifier, "area_id": runtime_id(area) if area else None,
                "scene": window.scene.name if window.scene else None,
                "workspace": window.workspace.name if window.workspace else None,
                "area": _area_state(area) if area else None,
                "areas": [_area_state(item) for item in window.screen.areas]
                if window.screen else [], "image": evidence}
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)

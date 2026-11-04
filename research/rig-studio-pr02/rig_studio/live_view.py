"""Address and operate actual Blender 3D View regions without OS focus changes.

All entry points run on Blender's main thread. Runtime pointer IDs are deliberately
ephemeral: every operation resolves them against the current WindowManager.
"""

import hashlib
import math
import os
import tempfile

from . import core
from .window import resolve_window, runtime_id


_AXES = {"FRONT": (90, 0, 0), "BACK": (90, 0, 180),
         "LEFT": (90, 0, -90), "RIGHT": (90, 0, 90),
         "TOP": (0, 0, 0), "BOTTOM": (0, 180, 0)}
_SHADINGS = {"SOLID", "MATERIAL", "WIREFRAME"}
_FRAME_MARGIN = 1.15


def _state(view):
    return {"perspective": view.view_perspective,
            "rotation_wxyz": [float(v) for v in view.view_rotation],
            "location": [float(v) for v in view.view_location],
            "distance": float(view.view_distance)}


def _rect(item):
    return [int(item.x), int(item.y), int(item.width), int(item.height)]


def _region_view(context, window, area, region):
    with context.temp_override(window=window, area=area, region=region):
        return context.region_data


def _area_report(context, window, area):
    result = {"area_id": runtime_id(area), "type": area.type,
              "rectangle": _rect(area)}
    if area.type != "VIEW_3D":
        return result
    space = area.spaces.active
    windows = [region for region in area.regions if region.type == "WINDOW"]
    actual = space.region_quadviews if len(space.region_quadviews) == 4 else (space.region_3d,)
    actual_ids = {runtime_id(item) for item in actual if item is not None}
    regions = []
    for region in windows:
        try:
            view = _region_view(context, window, area, region)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            view = None
        if view is not None and runtime_id(view) not in actual_ids:
            view = None
        regions.append({"region_id": runtime_id(region), "rectangle": _rect(region),
                        "available": view is not None,
                        "lock_rotation": bool(view.lock_rotation) if view is not None else None,
                        "show_sync_view": bool(view.show_sync_view) if view is not None else None,
                        "view": _state(view) if view is not None else None})
    primary = regions[0] if regions else None
    result.update({"region_id": primary["region_id"] if primary else None,
                   "region_rectangle": primary["rectangle"] if primary else None,
                   "regions": regions,
                   "views": [entry["view"] for entry in regions if entry["available"]],
                   "quad_view": len(space.region_quadviews) == 4,
                   "lock_camera": bool(space.lock_camera),
                   "lock_object": space.lock_object.name if space.lock_object else None,
                   "overlays": bool(space.overlay.show_overlays),
                   "shading": space.shading.type})
    return result


def inspect(context):
    manager = getattr(context, "window_manager", None)
    windows = list(manager.windows) if manager is not None else []
    return {"windows": [{"window_id": runtime_id(window),
                         "workspace": window.workspace.name if window.workspace else None,
                         "scene": window.scene.name if window.scene else None,
                         "screen": window.screen.name if window.screen else None,
                         "areas": [_area_report(context, window, area)
                                   for area in window.screen.areas] if window.screen else []}
                        for window in windows]}


def _target(context, command):
    for key in ("window_id", "area_id", "region_id"):
        if not isinstance(command.get(key), str):
            core.fail("schema", key + " must be a runtime ID from view.inspect", key)
    window = resolve_window(context, command["window_id"])
    area = next((item for item in window.screen.areas if runtime_id(item) == command["area_id"]), None) if window.screen else None
    if area is None:
        core.fail("stale_area", "Area ID is no longer in this Blender window; inspect again")
    if area.type != "VIEW_3D":
        core.fail("context", "Selected area is not a 3D Viewport")
    region = next((item for item in area.regions if runtime_id(item) == command["region_id"]), None)
    if region is None:
        core.fail("stale_region", "Region ID is no longer in this 3D View; inspect again")
    if region.type != "WINDOW" or region.width < 2 or region.height < 2:
        core.fail("context", "Selected region is not a drawable 3D View window")
    view = _region_view(context, window, area, region)
    if view is None:
        core.fail("context", "Selected region has no RegionView3D state")
    space = area.spaces.active
    actual = space.region_quadviews if len(space.region_quadviews) == 4 else (space.region_3d,)
    if runtime_id(view) not in {runtime_id(item) for item in actual if item is not None}:
        core.fail("context", "Selected region does not map to this area's active 3D view")
    return window, area, region, view


def _number(value, name, minimum, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        core.fail("schema", "%s must be finite and in [%s, %s]" % (name, minimum, maximum), name)
    return float(value)


def _array(value, name, count, minimum, maximum):
    if not isinstance(value, list) or len(value) != count:
        core.fail("schema", name + " must be a length-%d array" % count, name)
    return [_number(item, name, minimum, maximum) for item in value]


def _fields(command, required, optional=()):
    if not isinstance(command, dict):
        core.fail("schema", "Command must be an object")
    allowed = {"command", "window_id", "area_id", "region_id", "action", *required, *optional}
    unknown = set(command) - allowed
    missing = set(required) - set(command)
    if unknown or missing:
        core.fail("schema", "Invalid view action fields: unknown=%s missing=%s" %
                  (sorted(unknown), sorted(missing)))


def _target_report(window, area, region):
    return {"window_id": runtime_id(window), "area_id": runtime_id(area),
            "region_id": runtime_id(region), "region_rectangle": _rect(region),
            "scene": window.scene.name if window.scene else None}


def _model_bounds(context, scene, character_id):
    from mathutils import Vector
    from . import model

    from .adapter import STORE_PROPERTY
    if not hasattr(scene, STORE_PROPERTY):
        core.fail("not_registered", "Target scene has no Rig Studio character store")
    store = core.read_store(getattr(scene, STORE_PROPERTY))
    profile = core._profile(store, character_id)
    current = model.current_model(profile, context)
    required = {item["uuid"] for item in current["source"]["objects"] if item["role"] == "body"}
    objects = model.authoring_uuid_map(profile, context)
    if set(objects) != required:
        core.fail("source_missing", "Registered body is missing")
    low = Vector((math.inf, math.inf, math.inf))
    high = Vector((-math.inf, -math.inf, -math.inf))
    for obj in objects.values():
        for corner in obj.bound_box:
            point = obj.matrix_world @ Vector(corner)
            for axis in range(3):
                low[axis] = min(low[axis], point[axis])
                high[axis] = max(high[axis], point[axis])
    if any(not math.isfinite(v) for v in (*low, *high)):
        core.fail("source_invalid", "Registered body has invalid bounds")
    center = (low + high) / 2
    corners = [Vector((x, y, z)) for x in (low.x, high.x)
               for y in (low.y, high.y) for z in (low.z, high.z)]
    return center, corners


def _frame_distance(perspective, p00, p11, old_distance, clip_start, points):
    """Fit local bbox corners using the active RegionView3D projection scale."""
    if (perspective not in {"PERSP", "ORTHO"} or not points
            or any(not math.isfinite(v) or v <= 0 for v in (p00, p11))
            or not math.isfinite(clip_start) or clip_start < 0):
        core.fail("context", "Viewport projection is invalid for framing")
    if perspective == "ORTHO" and (not math.isfinite(old_distance) or old_distance <= 0):
        core.fail("context", "Orthographic view distance is invalid")
    if any(len(point) != 3 or any(not math.isfinite(v) for v in point) for point in points):
        core.fail("source_invalid", "Registered body has invalid projected bounds")
    if perspective == "PERSP":
        distance = max(max(z + _FRAME_MARGIN * abs(p00 * x),
                           z + _FRAME_MARGIN * abs(p11 * y),
                           z + clip_start * 1.01) for x, y, z in points)
    else:
        distance = old_distance * _FRAME_MARGIN * max(
            max(abs(p00 * x), abs(p11 * y)) for x, y, _ in points)
    distance = max(0.001, distance)
    if not math.isfinite(distance) or distance > 1e9:
        core.fail("range", "Registered body is too large to frame safely")
    return distance


def _validate_frame(view, corners):
    """Check the actual post-update projection, including Blender's clip planes."""
    from mathutils import Vector

    matrix = view.perspective_matrix
    limit = 1 / _FRAME_MARGIN + 1e-3
    for corner in corners:
        clip = matrix @ Vector((corner.x, corner.y, corner.z, 1.0))
        if not math.isfinite(clip.w) or abs(clip.w) < 1e-12:
            core.fail("clipping", "Registered body cannot be projected into this view")
        x, y, z = clip.x / clip.w, clip.y / clip.w, clip.z / clip.w
        if (not all(math.isfinite(v) for v in (x, y, z))
                or abs(x) > limit or abs(y) > limit
                or z < -1 - 1e-3 or z > 1 + 1e-3):
            core.fail("clipping", "Registered body does not fit the active viewport")


def _check_locks(space, view, action):
    if action == "display":
        return
    if getattr(space, "lock_object", None) is not None:
        core.fail("view_locked", "This view is locked to an object")
    if getattr(space, "lock_camera", False):
        core.fail("view_locked", "Camera is locked to this view")
    if view.view_perspective == "CAMERA":
        core.fail("view_locked", "Leave Camera View before navigating this region")
    if any(getattr(item, "show_sync_view", False) for item in space.region_quadviews):
        core.fail("view_locked", "Synchronized Quad View would change other regions")
    if getattr(view, "lock_rotation", False) and action in {"orbit", "axis", "state"}:
        core.fail("view_locked", "This Quad View has locked rotation; select an unlocked region")


def navigate(context, command):
    """Apply one bounded semantic action to an exact live RegionView3D."""
    import bpy

    if bpy.app.background:
        core.fail("context", "Live viewport navigation requires an interactive Blender window")
    action = command.get("action") if isinstance(command, dict) else None
    schemas = {"orbit": ({"yaw_degrees", "pitch_degrees"}, ()),
               "pan": ({"offset"}, ()), "zoom": ({"factor"}, ()),
               "axis": ({"axis"}, ()), "frame": ({"character_id"}, ()),
               "display": (set(), {"overlays", "shading"}),
               "state": ({"state"}, ())}
    if action not in schemas:
        core.fail("schema", "Unknown view.navigate action", "action")
    _fields(command, *schemas[action])
    from mathutils import Euler, Quaternion, Vector
    payload = {}
    if action == "orbit":
        payload["yaw"] = _number(command["yaw_degrees"], "yaw_degrees", -180, 180)
        payload["pitch"] = _number(command["pitch_degrees"], "pitch_degrees", -180, 180)
    elif action == "pan":
        payload["offset"] = _array(command["offset"], "offset", 2, -1e6, 1e6)
    elif action == "zoom":
        payload["factor"] = _number(command["factor"], "factor", 0.01, 100)
    elif action == "axis":
        if command["axis"] not in _AXES:
            core.fail("schema", "Unknown standard view axis", "axis")
    elif action == "frame":
        core._uuid(command["character_id"], "character_id")
    elif action == "display":
        if "overlays" not in command and "shading" not in command:
            core.fail("schema", "Display requires overlays or shading")
        if "overlays" in command and type(command["overlays"]) is not bool:
            core.fail("schema", "overlays must be Boolean", "overlays")
        if "shading" in command and command["shading"] not in _SHADINGS:
            core.fail("schema", "shading must be SOLID, MATERIAL or WIREFRAME", "shading")
    elif action == "state":
        value = command["state"]
        core._keys(value, ("rotation_wxyz", "location", "distance", "perspective"), "state")
        payload["rotation"] = Quaternion(_array(value["rotation_wxyz"], "rotation_wxyz", 4, -1, 1))
        if abs(payload["rotation"].magnitude - 1) > 1e-4:
            core.fail("schema", "rotation_wxyz must be a unit quaternion")
        payload["location"] = Vector(_array(value["location"], "location", 3, -1e9, 1e9))
        payload["distance"] = _number(value["distance"], "distance", 0.001, 1e9)
        if value["perspective"] not in {"PERSP", "ORTHO"}:
            core.fail("schema", "state perspective must be PERSP or ORTHO", "perspective")
    window, area, region, view = _target(context, command)
    space = area.spaces.active
    _check_locks(space, view, action)
    before = _state(view)
    before_display = {"overlays": bool(space.overlay.show_overlays),
                      "shading": space.shading.type}
    with context.temp_override(window=window, area=area, region=region):
        if action == "frame":
            center, corners = _model_bounds(context, window.scene, command["character_id"])
            payload["center"] = center
            payload["corners"] = corners
            if any(not math.isfinite(v) or abs(v) > 1e9 for v in center):
                core.fail("range", "Body center is outside the supported view range")
            view.update()
            rotation = view.view_rotation.inverted()
            points = [tuple(rotation @ (corner - center)) for corner in corners]
            projection = view.window_matrix
            payload["distance"] = _frame_distance(
                view.view_perspective, float(projection[0][0]), float(projection[1][1]),
                float(view.view_distance), float(space.clip_start), points)
        try:
            if action == "orbit":
                yaw = Quaternion((0, 0, 1), math.radians(payload["yaw"]))
                pitch = Quaternion((1, 0, 0), math.radians(payload["pitch"]))
                view.view_rotation = yaw @ view.view_rotation @ pitch
                view.view_perspective = "PERSP"
            elif action == "pan":
                dx, dy = payload["offset"]
                view.view_location = view.view_location + view.view_rotation @ Vector((dx, dy, 0))
            elif action == "zoom":
                distance = float(view.view_distance) / payload["factor"]
                if not 0.001 <= distance <= 1e9:
                    core.fail("range", "Resulting view distance is outside safe range")
                view.view_distance = distance
            elif action == "axis":
                view.view_rotation = Euler(tuple(math.radians(v) for v in _AXES[command["axis"]]), "XYZ").to_quaternion()
                view.view_perspective = "ORTHO"
            elif action == "frame":
                view.view_location = payload["center"]
                view.view_distance = payload["distance"]
            elif action == "display":
                if "overlays" in command:
                    space.overlay.show_overlays = command["overlays"]
                if "shading" in command:
                    space.shading.type = command["shading"]
            elif action == "state":
                view.view_rotation = payload["rotation"]
                view.view_location = payload["location"]
                view.view_distance = payload["distance"]
                view.view_perspective = command["state"]["perspective"]
            view.update()
            if action == "frame":
                _validate_frame(view, payload["corners"])
            area.tag_redraw()
        except Exception:
            view.view_rotation = Quaternion(before["rotation_wxyz"])
            view.view_location = Vector(before["location"])
            view.view_distance = before["distance"]
            view.view_perspective = before["perspective"]
            space.overlay.show_overlays = before_display["overlays"]
            space.shading.type = before_display["shading"]
            view.update()
            area.tag_redraw()
            raise
    from . import agent_view
    agent_view.clear()
    return {"action": action, "target": _target_report(window, area, region),
            "before": before, "after": _state(view),
            "display_before": before_display,
            "display_after": {"overlays": bool(space.overlay.show_overlays),
                              "shading": space.shading.type}}


def _draw_annotations(points, width, height):
    """Draw pixel coordinates and visible point IDs into the bound offscreen."""
    import blf
    import gpu
    from mathutils import Matrix
    from gpu_extras.batch import batch_for_shader

    projection = Matrix(((2 / width, 0, 0, -1), (0, 2 / height, 0, -1),
                         (0, 0, 1, 0), (0, 0, 0, 1)))
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    previous_blend = gpu.state.blend_get()
    previous_depth = gpu.state.depth_test_get()
    previous_mask = gpu.state.depth_mask_get()
    gpu.matrix.push()
    gpu.matrix.push_projection()
    try:
        gpu.matrix.load_matrix(Matrix.Identity(4))
        gpu.matrix.load_projection_matrix(projection)
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("NONE")
        gpu.state.depth_mask_set(False)
        step = max(64, ((max(width, height) // 8 + 31) // 32) * 32)
        lines = []
        for x in range(0, width, step):
            lines.extend(((x, 0), (x, height)))
        for y in range(0, height, step):
            lines.extend(((0, y), (width, y)))
        shader.bind()
        shader.uniform_float("color", (.8, .8, .8, .25))
        batch_for_shader(shader, "LINES", {"pos": lines}).draw(shader)
        blf.size(0, 11)
        for x in range(0, width, step):
            blf.position(0, x + 3, height - 14, 0)
            blf.color(0, 1, 1, 1, .9)
            blf.draw(0, str(x))
        for y in range(0, height, step):
            blf.position(0, 3, height - y - 27, 0)
            blf.color(0, 1, 1, 1, .9)
            blf.draw(0, str(y))
        occupied = []
        for point in points:
            if not point["in_frame"]:
                continue
            x, top_y = point["pixel_xy"]
            y = height - top_y
            ring = [(x + 8 * math.cos(i * math.tau / 24),
                     y + 8 * math.sin(i * math.tau / 24)) for i in range(25)]
            shader.bind()
            shader.uniform_float("color", (.65, .65, .65, 1) if point["locked"] else (.1, .9, 1, 1))
            batch_for_shader(shader, "LINE_STRIP", {"pos": ring}).draw(shader)
            label = "#%d (%d,%d)" % (point["index"], round(x), round(top_y))
            label_width = blf.dimensions(0, label)[0]
            label_x = min(max(2, x + 12), max(2, width - label_width - 2))
            if label_x < x + 10:
                label_x = max(2, x - label_width - 12)
            base_y = min(max(2, y + 7), max(2, height - 14))
            candidate_y = base_y
            for offset in range(0, height + 14, 14):
                found = False
                for delta in (offset, -offset):
                    trial = base_y + delta
                    if trial < 2 or trial > height - 14:
                        continue
                    if all(label_x + label_width < left or label_x > right or
                           trial + 13 < bottom or trial > top
                           for left, bottom, right, top in occupied):
                        candidate_y = trial
                        found = True
                        break
                if found:
                    break
            occupied.append((label_x, candidate_y, label_x + label_width, candidate_y + 13))
            shader.bind()
            shader.uniform_float("color", (1, .95, .5, .8))
            batch_for_shader(shader, "LINES", {"pos": [(x, y), (label_x, candidate_y + 5)]}).draw(shader)
            blf.position(0, label_x, candidate_y, 0)
            blf.color(0, 1, .95, .5, 1)
            blf.draw(0, label)
    finally:
        gpu.state.depth_mask_set(previous_mask)
        gpu.state.depth_test_set(previous_depth)
        gpu.state.blend_set(previous_blend)
        gpu.matrix.pop_projection()
        gpu.matrix.pop()


def _render(context, window, area, region, view, width, height, path, annotations=None):
    import bpy
    import gpu

    offscreen = None
    image = None
    try:
        offscreen = gpu.types.GPUOffScreen(width, height, format="RGBA8")
        with context.temp_override(window=window, area=area, region=region):
            context.view_layer.update()
            view.update()
            view_matrix = view.view_matrix.copy()
            projection_matrix = view.window_matrix.copy()
            matrices = {"view_matrix": [[float(v) for v in row] for row in view_matrix],
                        "projection_matrix": [[float(v) for v in row] for row in projection_matrix]}
            points = None
            if annotations is not None:
                from . import agent_view
                points = agent_view.annotated_points(annotations, matrices["view_matrix"],
                                                     matrices["projection_matrix"], width, height)
            with offscreen.bind():
                offscreen.draw_view3d(window.scene, context.view_layer,
                                      area.spaces.active, region, view_matrix,
                                      projection_matrix, do_color_management=True,
                                      draw_background=True)
                if points is not None:
                    _draw_annotations(points, width, height)
                buffer = gpu.state.active_framebuffer_get().read_color(
                    0, 0, width, height, 4, 0, "FLOAT")
                buffer.dimensions = width * height * 4
        image = bpy.data.images.new("Rig Studio temporary viewport capture", width=width,
                                    height=height, alpha=True, float_buffer=False)
        image.colorspace_settings.name = "sRGB"
        image.pixels.foreach_set(buffer)
        image.filepath_raw = path
        image.file_format = "PNG"
        image.save()
        with open(path, "rb") as file:
            header = file.read(24)
        if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
            core.fail("capture_failed", "Blender did not save a valid PNG")
        if int.from_bytes(header[16:20], "big") != width or int.from_bytes(header[20:24], "big") != height:
            core.fail("capture_failed", "Saved PNG has unexpected dimensions")
        return {"matrices": matrices, "points": points}
    except core.StudioError:
        raise
    except Exception as exc:
        core.fail("capture_failed", "Viewport GPU capture failed: " + str(exc))
    finally:
        try:
            if image is not None:
                bpy.data.images.remove(image)
        finally:
            if offscreen is not None:
                offscreen.free()


def observe(context, command):
    """Draw one fresh exact 3D View region into a PNG through GPUOffScreen."""
    import bpy

    if not isinstance(command, dict):
        core.fail("schema", "Command must be an object")
    fields = {"command", "window_id", "area_id", "region_id", "path", "max_size", "overwrite",
              "annotations", "character_id"}
    if set(command) - fields or "path" not in command:
        core.fail("schema", "Invalid view.observe fields")
    if bpy.app.background:
        core.fail("context", "Viewport observation requires an interactive Blender GPU context")
    path = command["path"]
    if not isinstance(path, str) or not os.path.isabs(path) or not path.lower().endswith(".png"):
        core.fail("schema", "path must be an absolute .png filename", "path")
    max_size = command.get("max_size", 1024)
    if type(max_size) is not int or not 64 <= max_size <= 2048:
        core.fail("schema", "max_size must be an integer in [64, 2048]", "max_size")
    overwrite = command.get("overwrite", False)
    if type(overwrite) is not bool:
        core.fail("schema", "overwrite must be Boolean", "overwrite")
    annotated = "annotations" in command
    if annotated:
        if command["annotations"] != "landmarks_v1" or "character_id" not in command:
            core.fail("schema", "annotations requires landmarks_v1 and character_id")
    elif "character_id" in command:
        core.fail("schema", "character_id requires annotations=landmarks_v1")
    if os.path.lexists(path) and not overwrite:
        core.fail("file_exists", "Capture path exists; pass overwrite=true explicitly")
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        core.fail("path_missing", "Capture output directory does not exist")
    window, area, region, view = _target(context, command)
    if window.scene is None:
        core.fail("context", "Blender window has no scene")
    scale = min(1.0, max_size / max(region.width, region.height))
    width = max(2, round(region.width * scale))
    height = max(2, round(region.height * scale))
    state = _state(view)
    prepared = None
    if annotated:
        from . import agent_view
        with context.temp_override(window=window, area=area, region=region):
            if window.scene != context.scene:
                core.fail("context", "Observed character must belong to the target window scene")
            prepared = agent_view.prepare(context, command["character_id"])
    fd, temporary = tempfile.mkstemp(prefix=".rig_studio_observe_", suffix=".png", dir=directory)
    os.close(fd)
    try:
        if annotated:
            rendered = _render(context, window, area, region, view, width, height, temporary,
                               annotations=prepared["points"])
        else:
            _render(context, window, area, region, view, width, height, temporary)
        with open(temporary, "rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        if overwrite:
            os.replace(temporary, path)
        else:
            try:
                os.link(temporary, path)
            except FileExistsError:
                core.fail("file_exists", "Capture path was created during drawing; existing file was preserved")
            os.unlink(temporary)
        response = {"path": path, "source": "viewport_offscreen", "sha256": digest,
                "image": {"width": width, "height": height, "format": "PNG"},
                "target": _target_report(window, area, region), "view": state,
                "display": {"overlays": bool(area.spaces.active.overlay.show_overlays),
                            "shading": area.spaces.active.shading.type}}
        if annotated:
            with context.temp_override(window=window, area=area, region=region):
                token, snapshot = agent_view.publish(context, window, area, region, view, path, digest,
                                                      width, height, rendered["matrices"], prepared)
            response["annotations"] = {"version": "landmarks_v1", "character_id": prepared["character_id"],
                                       "profile_revision": prepared["revision"],
                                       "scene_token": prepared["scene_token"],
                                       "source_fingerprint": prepared["source_fingerprint"],
                                       "points": rendered["points"],
                                       "pixel_frame": "top_left_edges_x_right_y_down"}
            response["snapshot_token"] = token
            response["snapshot"] = {key: value for key, value in snapshot.items()
                                    if key != "created"}
        return response
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)

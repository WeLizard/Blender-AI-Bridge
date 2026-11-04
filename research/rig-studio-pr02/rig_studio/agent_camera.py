"""AI_AGENT: calibrated, non-destructive camera for Blender agent observations.

Camera and target are session-only unlinked datablocks, not objects in the
artist's scene. No user camera, viewport, render settings or mesh is modified.
This module deliberately imports bpy only inside tool handlers.
"""
from array import array
from collections import OrderedDict
import hashlib
import math
import os
import tempfile
import time
import uuid

from . import core

_RIGS = {}
_SHOTS = OrderedDict()
_SHOT_TTL = 300.0
_MAX_SHOTS = 12
_AXES = {"FRONT": (0, -1, 0), "BACK": (0, 1, 0),
         "LEFT": (-1, 0, 0), "SIDE": (-1, 0, 0), "RIGHT": (1, 0, 0),
         "TOP": (0, 0, 1), "BOTTOM": (0, 0, -1)}
_COMMAND_FIELDS = {
    "camera.ensure": (set(), set()),
    "camera.pose": ({"position", "target"}, {"projection", "lens_mm", "ortho_scale"}),
    "camera.frame": ({"axis"}, {"objects", "margin", "projection", "width", "height"}),
    "camera.capture": ({"path"}, {"width", "height", "overwrite", "grid",
                                   "window_id", "area_id", "region_id"}),
    "camera.project": ({"snapshot_token", "world_xyz"}, {}),
    "camera.pick": ({"snapshot_token", "pixel_xy"}, {}),
    "camera.measure": ({"a", "b"}, {}),
}
COMMANDS = tuple(_COMMAND_FIELDS)


def _number(value, name, lower=-1e8, upper=1e8):
    if type(value) not in (float, int) or not math.isfinite(value) or not lower <= value <= upper:
        core.fail("schema", name + " must be a finite number in range")
    return float(value)


def _xyz(value, name):
    if not isinstance(value, list) or len(value) != 3:
        core.fail("schema", name + " must be an XYZ array")
    return tuple(_number(x, name) for x in value)


def _size(value, name):
    if type(value) is not int or not 64 <= value <= 2048:
        core.fail("schema", name + " must be an integer between 64 and 2048")
    return value


def _matrix(matrix):
    return [[float(v) for v in row] for row in matrix]


def _project(point, view, proj, width, height):
    """Project XYZ to top-left pixel edges; no bpy dependency."""
    p = [*point, 1.0]
    eye = [sum(view[i][j] * p[j] for j in range(4)) for i in range(4)]
    clip = [sum(proj[i][j] * eye[j] for j in range(4)) for i in range(4)]
    if not all(math.isfinite(v) for v in clip) or clip[3] <= 1e-10:
        return {"pixel_xy": None, "in_frame": False, "depth_ndc": None}
    x, y, z = (clip[i] / clip[3] for i in range(3))
    px, py = (x + 1) * width / 2, (1 - y) * height / 2
    return {"pixel_xy": [px, py],
            "in_frame": 0 <= px < width and 0 <= py < height and -1 <= z <= 1,
            "depth_ndc": z}


def _validate(command):
    if not isinstance(command, dict):
        core.fail("schema", "Camera command must be an object")
    name = command.get("command")
    if name not in _COMMAND_FIELDS:
        core.fail("schema", "Unknown camera command")
    required, optional = _COMMAND_FIELDS[name]
    missing = required - command.keys()
    unknown = set(command) - set(required) - set(optional) - {"command"}
    if missing or unknown:
        core.fail("schema", "Invalid camera fields: missing=%s unknown=%s" %
                  (sorted(missing), sorted(unknown)))
    return name


def _rig(context):
    import bpy
    key = context.scene.as_pointer()
    existing = _RIGS.get(key)
    if existing:
        camera, target = existing
        try:
            if (camera.as_pointer() != 0 and target.as_pointer() != 0
                    and bpy.data.objects.get(camera.name) == camera
                    and bpy.data.objects.get(target.name) == target):
                return camera, target
        except ReferenceError:
            pass
    camera_data = bpy.data.cameras.new("AI_AGENT_Lens")
    camera_data.lens = 50.0
    camera_data.clip_start = 0.001
    camera_data.clip_end = 10000.0
    camera = bpy.data.objects.new("AI_AGENT", camera_data)
    target = bpy.data.objects.new("AI_AGENT_Target", None)
    camera["ai_agent_runtime"] = True
    target["ai_agent_runtime"] = True
    camera.rotation_mode = "QUATERNION"
    _set_pose(camera, target, (0, -5, 1.0), (0, 0, 1.0))
    _RIGS[key] = (camera, target)
    return camera, target


def _set_pose(camera, target_obj, location, target):
    from mathutils import Vector
    delta = Vector(target) - Vector(location)
    if delta.length < 1e-8:
        core.fail("schema", "Camera position and target must differ")
    from mathutils import Matrix
    orientation = delta.to_track_quat("-Z", "Y")
    transform = orientation.to_matrix().to_4x4()
    transform.translation = Vector(location)
    camera.matrix_world = transform
    target_obj.location = target


def _state(context, camera, target):
    return {"camera": camera.name, "target": target.name,
            "position": list(camera.location), "look_at": list(target.location),
            "projection": camera.data.type, "lens_mm": float(camera.data.lens),
            "ortho_scale": float(camera.data.ortho_scale),
            "source_scene": context.scene.name,
            "original_scene_camera_unchanged": True,
            "artist_scene_objects_added": 0}


def _scene_scale(context):
    value = float(context.scene.unit_settings.scale_length)
    if not math.isfinite(value) or value <= 0:
        core.fail("units", "Scene unit scale must be finite and positive")
    return value


def _bounds(context, names):
    from mathutils import Vector
    if names is not None:
        if (not isinstance(names, list) or not names or len(names) > 256
                or any(not isinstance(x, str) or not x for x in names)
                or len(set(names)) != len(names)):
            core.fail("schema", "objects must be 1..256 unique object names")
        objects = []
        for name in names:
            obj = context.scene.objects.get(name)
            if obj is None:
                core.fail("source_missing", "Object is not in the current scene: " + name)
            objects.append(obj)
    else:
        objects = [obj for obj in context.scene.objects if obj.type == "MESH" and obj.visible_get()]
    depsgraph = context.evaluated_depsgraph_get()
    corners = []
    for obj in objects:
        if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        evaluated = obj.evaluated_get(depsgraph)
        if not evaluated.bound_box:
            continue
        for corner in evaluated.bound_box:
            corners.append(evaluated.matrix_world @ Vector(corner))
    if not corners:
        core.fail("source_missing", "No drawable bounds found; specify mesh objects")
    lo = Vector([min(p[i] for p in corners) for i in range(3)])
    hi = Vector([max(p[i] for p in corners) for i in range(3)])
    return (lo + hi) / 2, corners, [list(lo), list(hi)]


def _projection(context, camera, width, height):
    scene = context.scene
    return camera.calc_matrix_camera(context.evaluated_depsgraph_get(),
                                     x=width, y=height,
                                     scale_x=scene.render.pixel_aspect_x,
                                     scale_y=scene.render.pixel_aspect_y)


def _frame(context, command):
    from mathutils import Vector
    axis = command["axis"]
    if axis not in _AXES:
        core.fail("schema", "axis must be FRONT/BACK/SIDE/LEFT/RIGHT/TOP/BOTTOM")
    projection = command.get("projection", "ORTHO")
    if projection not in {"ORTHO", "PERSP"}:
        core.fail("schema", "projection must be ORTHO or PERSP")
    width = _size(command.get("width", 1024), "width")
    height = _size(command.get("height", 1024), "height")
    margin = _number(command.get("margin", 1.15), "margin", 1.01, 3.0)
    center, points, bounds = _bounds(context, command.get("objects"))
    camera, target = _rig(context)
    camera.data.type = projection
    direction = Vector(_AXES[axis])
    _set_pose(camera, target, center + direction * 10.0, center)
    matrix = camera.matrix_world.inverted()
    local = [matrix.to_3x3() @ (p - center) for p in points]
    if projection == "ORTHO":
        camera.data.ortho_scale = 1.0
        p = _projection(context, camera, width, height)
        factor = max(max(abs((p @ v.to_4d()).x) for v in local),
                     max(abs((p @ v.to_4d()).y) for v in local))
        camera.data.ortho_scale = max(1e-4, 2.0 * margin * factor)
        distance = max(0.01, max((p - center).length for p in points) * 2.5)
    else:
        p = _projection(context, camera, width, height)
        distance = max(0.01, max(v.z + margin * max(abs(v.x * p[0][0]),
                                                    abs(v.y * p[1][1])) for v in local))
        distance = max(distance, max(v.z for v in local) + camera.data.clip_start * 2.0)
        camera.data.clip_end = max(camera.data.clip_end, distance * 5)
    camera.data.clip_start = max(1e-6, distance / 10000.0)
    camera.data.clip_end = max(camera.data.clip_end, distance * 10.0)
    _set_pose(camera, target, center + direction * distance, center)
    result = _state(context, camera, target)
    result.update({"axis": axis, "world_bounds": bounds, "margin": margin,
                   "width": width, "height": height})
    return result


def _geometry_digest(context):
    """Fingerprint evaluated mesh geometry/visibility, not just bounding boxes."""
    depsgraph = context.evaluated_depsgraph_get()
    digest = hashlib.sha256()
    digest.update(str(context.scene.frame_current_final).encode())
    total = 0
    for obj in sorted(context.scene.objects, key=lambda item: item.name):
        digest.update(obj.name.encode("utf-8"))
        digest.update(obj.type.encode("ascii"))
        digest.update(bytes([int(obj.visible_get()), int(obj.hide_render)]))
        digest.update(repr(tuple(float(v) for row in obj.matrix_world for v in row)).encode())
        if obj.type != "MESH":
            continue
        mesh = obj.evaluated_get(depsgraph).data
        n = len(mesh.vertices)
        total += n
        if total > 2_000_000:
            return None  # Decline camera.pick rather than claim stale protection.
        digest.update(n.to_bytes(8, "little"))
        vertices = array("f", [0.0]) * (3 * n)
        mesh.vertices.foreach_get("co", vertices)
        digest.update(vertices.tobytes())
        loops = array("i", [0]) * len(mesh.loops)
        mesh.loops.foreach_get("vertex_index", loops)
        digest.update(loops.tobytes())
    return digest.hexdigest()


def _capture(context, command):
    import bpy
    from . import live_view
    if bpy.app.background:
        core.fail("context", "Camera capture requires interactive Blender GPU")
    path = command["path"]
    if not isinstance(path, str) or not os.path.isabs(path) or not path.lower().endswith(".png"):
        core.fail("schema", "path must be an absolute PNG filename")
    overwrite = command.get("overwrite", False)
    grid = command.get("grid", True)
    if type(overwrite) is not bool or type(grid) is not bool:
        core.fail("schema", "overwrite and grid must be Booleans")
    width = _size(command.get("width", 1024), "width")
    height = _size(command.get("height", 1024), "height")
    if os.path.lexists(path) and not overwrite:
        core.fail("file_exists", "PNG exists; set overwrite=true explicitly")
    if not os.path.isdir(os.path.dirname(path)):
        core.fail("path_missing", "Output directory does not exist")
    keys = ("window_id", "area_id", "region_id")
    if any(key in command for key in keys):
        if not all(key in command for key in keys):
            core.fail("schema", "Supply all window_id/area_id/region_id or none")
        window, area, region, _view = live_view._target(context, command)
    else:
        window = context.window
        area = next((a for a in window.screen.areas if a.type == "VIEW_3D"), None) if window else None
        region = next((r for r in area.regions if r.type == "WINDOW"), None) if area else None
        if region is None:
            core.fail("context", "No visible 3D View; use view.inspect to select one")
    if window.scene != context.scene:
        core.fail("context", "Target window must show current scene")
    import gpu
    from mathutils import Vector
    camera, target = _rig(context)
    world_to_view = camera.matrix_world.inverted()
    proj = _projection(context, camera, width, height)
    view, projection = _matrix(world_to_view), _matrix(proj)
    geometry = _geometry_digest(context)
    fd, tmp = tempfile.mkstemp(prefix=".ai_agent_", suffix=".png", dir=os.path.dirname(path))
    os.close(fd)
    os.unlink(tmp)
    offscreen = image = None
    overlay = None
    try:
        offscreen = gpu.types.GPUOffScreen(width, height, format="RGBA8")
        with context.temp_override(window=window, area=area, region=region):
            with offscreen.bind():
                offscreen.draw_view3d(context.scene, context.view_layer,
                                      area.spaces.active, region, world_to_view, proj,
                                      do_color_management=True, draw_background=True)
                if grid:
                    overlay = _draw_grid(width, height, view, projection,
                                         list(target.location), camera.data.type, _scene_scale(context))
                buffer = gpu.state.active_framebuffer_get().read_color(0, 0, width, height, 4, 0, "FLOAT")
                buffer.dimensions = width * height * 4
        image = bpy.data.images.new("AI_AGENT transient capture", width=width, height=height, alpha=True)
        image.colorspace_settings.name = "sRGB"
        image.pixels.foreach_set(buffer)
        image.filepath_raw = tmp
        image.file_format = "PNG"
        image.save()
        with open(tmp, "rb") as file:
            header = file.read(24)
        if header[:8] != b"\x89PNG\r\n\x1a\n" or int.from_bytes(header[16:20], "big") != width or int.from_bytes(header[20:24], "big") != height:
            core.fail("capture_failed", "Invalid PNG output")
        with open(tmp, "rb") as file:
            sha = hashlib.file_digest(file, "sha256").hexdigest()
        if overwrite:
            os.replace(tmp, path)
        else:
            try:
                os.link(tmp, path)
            except FileExistsError:
                core.fail("file_exists", "Output was created concurrently")
            os.unlink(tmp)
        token = uuid.uuid4().hex
        _SHOTS[token] = {"time": time.monotonic(), "scene_id": context.scene.as_pointer(),
                         "path": path, "sha": sha, "geometry": geometry,
                         "width": width, "height": height, "view": view, "projection": projection,
                         "unit_scale": _scene_scale(context)}
        while len(_SHOTS) > _MAX_SHOTS:
            _SHOTS.popitem(last=False)
        return {"snapshot_token": token, "path": path, "sha256": sha,
                "width": width, "height": height, "pixel_origin": "top_left",
                "view_matrix": view, "projection_matrix": projection,
                "projection_type": camera.data.type, "target_xyz": list(target.location),
                "units_m_per_blender_unit": _scene_scale(context), "calibration": overlay,
                "geometry_fingerprint_available": geometry is not None}
    finally:
        if image is not None:
            bpy.data.images.remove(image)
        if offscreen is not None:
            offscreen.free()
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _draw_grid(width, height, view, projection, target, camera_type, unit_scale):
    """View-plane grid: perspective scale applies at target depth ONLY."""
    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader
    from mathutils import Matrix
    m = Matrix(view).inverted().to_3x3()
    from mathutils import Vector
    centre = _project(target, view, projection, width, height)["pixel_xy"]
    other_x = _project(Vector(target) + m @ Vector((1, 0, 0)), view, projection, width, height)["pixel_xy"]
    other_y = _project(Vector(target) + m @ Vector((0, 1, 0)), view, projection, width, height)["pixel_xy"]
    if centre is None or other_x is None or other_y is None:
        return None
    px_per_bu_x = math.dist(centre, other_x)
    px_per_bu_y = math.dist(centre, other_y)
    if min(px_per_bu_x, px_per_bu_y) < 1e-5:
        return None
    ideal_m = 96.0 / min(px_per_bu_x, px_per_bu_y) * unit_scale
    magnitude = 10 ** math.floor(math.log10(ideal_m))
    step_m = min((n * magnitude for n in (1, 2, 5, 10)), key=lambda x: abs(math.log(x / ideal_m)))
    step_px_x = step_m / unit_scale * px_per_bu_x
    step_px_y = step_m / unit_scale * px_per_bu_y
    cx, cy = centre
    # Maximum 41 lines each direction; long offscreen grids are never generated.
    coords = []
    for axis in (0, 1):
        mid = cx if axis == 0 else cy
        length = width if axis == 0 else height
        for i in range(-20, 21):
            position = mid + i * (step_px_x if axis == 0 else step_px_y)
            if position < 0 or position > length:
                continue
            if axis == 0:
                coords.extend([(position, 0), (position, height)])
            else:
                coords.extend([(0, height-position), (width, height-position)])
    old_blend = gpu.state.blend_get()
    old_depth = gpu.state.depth_test_get()
    old_mask = gpu.state.depth_mask_get()
    gpu.matrix.push()
    gpu.matrix.push_projection()
    try:
        gpu.matrix.load_matrix(Matrix.Identity(4))
        gpu.matrix.load_projection_matrix(Matrix(((2/width, 0, 0, -1),
                                                  (0, 2/height, 0, -1),
                                                  (0, 0, -1, 0), (0, 0, 0, 1))))
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("NONE")
        gpu.state.depth_mask_set(False)
        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        shader.bind()
        shader.uniform_float("color", (0.2, 0.95, 1.0, 0.18))
        if coords:
            batch_for_shader(shader, "LINES", {"pos": coords}).draw(shader)
        blf.size(0, 12)
        blf.position(0, 12, 12, 0)
        blf.color(0, 1, 0.95, 0.6, 1)
        blf.draw(0, "%g m/grid | %s" % (step_m,
                  "at target plane" if camera_type == "PERSP" else "orthographic"))
    finally:
        gpu.state.depth_test_set(old_depth)
        gpu.state.depth_mask_set(old_mask)
        gpu.state.blend_set(old_blend)
        gpu.matrix.pop_projection()
        gpu.matrix.pop()
    return {"grid_step_m": step_m, "grid_step_px_xy": [step_px_x, step_px_y],
            "m_per_blender_unit": unit_scale,
            "valid_scale_at": "target_plane_only" if camera_type == "PERSP" else "any_depth",
            "plane_centre_world_xyz": target}


def _shot(context, token, need_geometry=False):
    if not isinstance(token, str) or token not in _SHOTS:
        core.fail("stale_snapshot", "Unknown camera snapshot")
    shot = _SHOTS[token]
    if time.monotonic() - shot["time"] > _SHOT_TTL or context.scene.as_pointer() != shot["scene_id"]:
        core.fail("stale_snapshot", "Camera snapshot expired or scene changed")
    if not os.path.isfile(shot["path"]):
        core.fail("stale_snapshot", "Capture file is missing")
    with open(shot["path"], "rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != shot["sha"]:
            core.fail("stale_snapshot", "Capture PNG changed")
    if need_geometry:
        if shot["geometry"] is None or shot["geometry"] != _geometry_digest(context):
            core.fail("stale_snapshot", "Scene geometry changed or cannot be fingerprinted; recapture")
    return shot


def execute(context, command):
    """Typed Rig Studio adapter entry; blender main thread is checked upstream."""
    name = _validate(command)
    if name == "camera.ensure":
        camera, target = _rig(context)
        return _state(context, camera, target)
    if name == "camera.pose":
        camera, target = _rig(context)
        pos, look = _xyz(command["position"], "position"), _xyz(command["target"], "target")
        projection = command.get("projection", camera.data.type)
        if projection not in {"PERSP", "ORTHO"}:
            core.fail("schema", "projection must be PERSP or ORTHO")
        lens = _number(command.get("lens_mm", camera.data.lens), "lens_mm", 1, 500)
        scale = _number(command.get("ortho_scale", camera.data.ortho_scale), "ortho_scale", 0.00001, 1e7)
        _set_pose(camera, target, pos, look)
        camera.data.type, camera.data.lens, camera.data.ortho_scale = projection, lens, scale
        return _state(context, camera, target)
    if name == "camera.frame":
        return _frame(context, command)
    if name == "camera.capture":
        return _capture(context, command)
    if name == "camera.project":
        shot = _shot(context, command["snapshot_token"])
        value = _xyz(command["world_xyz"], "world_xyz")
        return _project(value, shot["view"], shot["projection"], shot["width"], shot["height"])
    if name == "camera.pick":
        shot = _shot(context, command["snapshot_token"], need_geometry=True)
        pixel = command["pixel_xy"]
        if (not isinstance(pixel, list) or len(pixel) != 2 or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in pixel)):
            core.fail("schema", "pixel_xy must contain two finite numbers")
        x, y = pixel
        if not 0 <= x < shot["width"] or not 0 <= y < shot["height"]:
            core.fail("schema", "pixel outside captured image")
        from mathutils import Matrix, Vector
        clip_to_world = (Matrix(shot["projection"]) @ Matrix(shot["view"])).inverted()
        nx, ny = 2 * (x + 0.5) / shot["width"] - 1, 1 - 2 * (y + 0.5) / shot["height"]
        points = []
        for depth in (-1, 1):
            p = clip_to_world @ Vector((nx, ny, depth, 1))
            points.append(p.xyz / p.w)
        near, far = points
        ray = (far - near).normalized()
        hit, position, normal, index, obj, _matrix_world = context.scene.ray_cast(
            context.evaluated_depsgraph_get(), near, ray, distance=(far - near).length)
        if not hit:
            return {"hit": False, "pixel_xy": [x, y]}
        return {"hit": True, "pixel_xy": [x, y], "world_xyz": list(position),
                "world_normal": list(normal), "face_index": index, "object": obj.name,
                "distance_from_near_m": (position - near).length * shot["unit_scale"]}
    a, b = _xyz(command["a"], "a"), _xyz(command["b"], "b")
    units = math.dist(a, b)
    scale = _scene_scale(context)
    return {"distance_blender_units": units, "distance_m": units * scale,
            "distance_mm": units * scale * 1000, "a": list(a), "b": list(b)}

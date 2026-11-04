# SPDX-License-Identifier: GPL-3.0-or-later
"""Synchronous private slot renders. Caller owns the shared family render lease."""
from array import array
import hashlib
import json
import math
from pathlib import Path
import bpy
from mathutils import Matrix, Vector
from . import schema
from .slot_operations import (
    NUM,
    NAME,
    VEC,
    obj_schema,
    _finite,
    _validate_bounds,
    _child,
    _visibility_conflict,
)

GENERATED = obj_schema(
    {
        "projection": {"enum": ["ORTHO", "PERSP"]},
        "target": VEC,
        "direction": VEC,
        "ortho_scale": {"type": "number", "minimum": 0.0001, "maximum": 100000},
        "focal_length": {"type": "number", "minimum": 1, "maximum": 1000},
    },
    ["projection", "target", "direction"],
)
VIEW = obj_schema(
    {
        "camera": NAME,
        "generated_camera": GENERATED,
        "hide_render": {
            "type": "object",
            "additionalProperties": {"type": "boolean"},
            "maxProperties": 512,
        },
    },
    [],
)
SCHEMA = obj_schema(
    {
        "views": {"type": "array", "items": VIEW, "minItems": 1, "maxItems": 24},
        "width": {"type": "integer", "minimum": 16, "maximum": 2048},
        "height": {"type": "integer", "minimum": 16, "maximum": 2048},
        "samples": {"type": "integer", "minimum": 1, "maximum": 128},
        "engine": {"enum": ["BLENDER_EEVEE", "CYCLES"]},
        "lighting_preset": {"enum": ["scene", "studio"]},
    },
    ["views", "width", "height", "samples", "engine", "lighting_preset"],
)


def validate_spec(spec):
    """Main-thread validation; returns JSON-frozen camera and visibility parameters.

    generated_camera.direction is the displacement from camera to target, so its
    length explicitly selects camera distance. No implicit framing is performed.
    """
    _child()
    _finite(spec)
    violations = schema.validate(spec, SCHEMA)
    if violations:
        raise ValueError("INVALID_INPUT: " + str(violations[:20]))
    _validate_bounds(spec, SCHEMA)
    if spec["width"] * spec["height"] * len(spec["views"]) > 16777216:
        raise ValueError("INVALID_INPUT: Total render pixel budget exceeded")
    bpy.context.view_layer.update()
    views = []
    scene = bpy.context.scene
    if len(scene.objects) > 10000:
        raise ValueError("INVALID_INPUT: Scene visibility budget exceeded")
    for obj in scene.objects:
        _visibility_conflict(obj, {"hide_render"})
    for item in spec["views"]:
        if ("camera" in item) == ("generated_camera" in item):
            raise ValueError(
                "INVALID_INPUT: Exactly one camera or generated_camera required"
            )
        visibility = {o.name: o.hide_render for o in scene.objects}
        for name, hidden in item.get("hide_render", {}).items():
            if scene.objects.get(name) is None or len(name) > 128:
                raise ValueError("INVALID_INPUT: Unknown visibility object")
            visibility[name] = hidden
        if "camera" in item:
            ob = scene.objects.get(item["camera"])
            if ob is None or ob.type != "CAMERA":
                raise ValueError("INVALID_INPUT: Unknown camera")
            evaluated = ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
            data = evaluated.data
            if data.type not in {"ORTHO", "PERSP"}:
                raise ValueError("INVALID_INPUT: Unsupported camera projection")
            camera = {
                "source_name": ob.name,
                "matrix": [list(row) for row in evaluated.matrix_world],
                "projection": data.type,
                "focal_length": data.lens,
                "ortho_scale": data.ortho_scale,
                "clip_start": data.clip_start,
                "clip_end": data.clip_end,
                "sensor_width": data.sensor_width,
                "sensor_height": data.sensor_height,
                "sensor_fit": data.sensor_fit,
                "shift_x": data.shift_x,
                "shift_y": data.shift_y,
            }
            target = (
                evaluated.matrix_world.translation
                + evaluated.matrix_world.to_quaternion() @ Vector((0, 0, -5))
            )
        else:
            g = item["generated_camera"]
            direction = Vector(g["direction"])
            if direction.length < 0.0001:
                raise ValueError("INVALID_INPUT: Nonzero camera direction required")
            field = "ortho_scale" if g["projection"] == "ORTHO" else "focal_length"
            other = "focal_length" if field == "ortho_scale" else "ortho_scale"
            if field not in g or other in g:
                raise ValueError(
                    "INVALID_INPUT: Projection requires exactly its scale/focal field"
                )
            target = Vector(g["target"])
            matrix = direction.to_track_quat("-Z", "Y").to_matrix().to_4x4()
            matrix.translation = Vector(g["target"]) - direction
            camera = {
                "source_name": None,
                "matrix": [list(row) for row in matrix],
                "projection": g["projection"],
                "focal_length": g.get("focal_length", 50),
                "ortho_scale": g.get("ortho_scale", 6),
                "clip_start": 0.001,
                "clip_end": 1000000,
                "sensor_width": 36,
                "sensor_height": 24,
                "sensor_fit": "AUTO",
                "shift_x": 0,
                "shift_y": 0,
            }
        views.append(
            {
                "camera": camera,
                "hide_render": visibility,
                "lighting_target": list(target),
            }
        )
    canonical = {**spec, "views": views, "canonical_version": 1}
    _finite(canonical)
    return json.loads(json.dumps(canonical, allow_nan=False))


def _artifact(path, kind):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "path": str(path),
        "sha256": digest.hexdigest(),
        "kind": kind,
        "size_bytes": path.stat().st_size,
    }


def _sheet(paths, directory, views):
    if not paths:
        return None
    side = 192
    columns = min(6, len(paths))
    rows = math.ceil(len(paths) / columns)
    sheet = bpy.data.images.new(
        "SlotContactSheet", width=columns * side, height=rows * side, alpha=True
    )
    pixels = array("f", [0.0]) * (columns * rows * side * side * 4)
    loaded = None
    try:
        for index, path in enumerate(paths):
            loaded = bpy.data.images.load(str(path), check_existing=False)
            width, height = loaded.size
            scale = min(side / width, side / height)
            tw, th = max(1, int(width * scale)), max(1, int(height * scale))
            loaded.scale(tw, th)
            tile = array("f", [0.0]) * (tw * th * 4)
            loaded.pixels.foreach_get(tile)
            x = (index % columns) * side + (side - tw) // 2
            y = (rows - 1 - index // columns) * side + (side - th) // 2
            for row in range(th):
                start = ((y + row) * columns * side + x) * 4
                pixels[start : start + tw * 4] = tile[row * tw * 4 : (row + 1) * tw * 4]
            bpy.data.images.remove(loaded)
            loaded = None
        sheet.pixels.foreach_set(pixels)
        sheet.file_format = "PNG"
        sheet.filepath_raw = str(directory / "contact_sheet.png")
        sheet.save()
        artifact = _artifact(directory / "contact_sheet.png", "contact_sheet")
        artifact.update(
            width=columns * side,
            height=rows * side,
            cell_size=side,
            cells=[
                {
                    "view_index": index,
                    "column": index % columns,
                    "row_from_top": index // columns,
                    "camera": views[index]["camera"],
                }
                for index in range(len(paths))
            ],
        )
        return artifact
    finally:
        if loaded is not None:
            bpy.data.images.remove(loaded)
        bpy.data.images.remove(sheet)


def render_batch(spec, directory, cancelled, progress):
    """Render a validated canonical spec under caller's acquired family lease.

    Cancellation is observed before/after each synchronous frame. No subprocess,
    timers or descendants are created here. Existing settings restore in finally.
    """
    _child()
    from . import slots

    if spec.get("canonical_version") != 1:
        raise ValueError("INVALID_INPUT: validate_spec must run before rendering")
    _finite(spec)
    directory = Path(directory).resolve()
    root = Path(slots.CHILD["directory"]).resolve()
    if root not in directory.parents or not directory.is_dir():
        raise ValueError(
            "INVALID_INPUT: Render directory must exist inside child job root"
        )
    if any(directory.iterdir()):
        raise ValueError("INVALID_INPUT: Render directory must be empty")
    scene = bpy.context.scene
    for view in spec["views"]:
        for name in view["hide_render"]:
            obj = scene.objects.get(name)
            if obj is None:
                raise ValueError("STALE_OBSERVATION: Render object no longer exists")
            _visibility_conflict(obj, {"hide_render"})
    render = scene.render
    settings = (
        "engine",
        "filepath",
        "resolution_x",
        "resolution_y",
        "resolution_percentage",
        "film_transparent",
        "use_compositing",
        "use_sequencer",
        "use_file_extension",
        "use_border",
        "use_crop_to_border",
        "pixel_aspect_x",
        "pixel_aspect_y",
        "use_multiview",
    )
    old = {key: getattr(render, key) for key in settings}
    image_settings = ("file_format", "color_mode", "color_depth")
    old_image = {key: getattr(render.image_settings, key) for key in image_settings}
    visibility = [(o, o.hide_render) for o in scene.objects]
    old_camera, old_frame, old_subframe = (
        scene.camera,
        scene.frame_current,
        scene.frame_subframe,
    )
    old_samples = scene.cycles.samples
    eevee = getattr(scene, "eevee", None)
    old_eevee_samples = getattr(eevee, "taa_render_samples", None)
    objects, datablocks, paths, artifacts = [], [], [], []
    was_cancelled = False
    try:
        render.engine = spec["engine"]
        render.resolution_x, render.resolution_y, render.resolution_percentage = (
            spec["width"],
            spec["height"],
            100,
        )
        render.pixel_aspect_x = render.pixel_aspect_y = 1
        render.use_compositing = render.use_sequencer = render.use_border = (
            render.use_crop_to_border
        ) = False
        render.use_file_extension = True
        render.use_multiview = False
        render.image_settings.file_format = "PNG"
        render.image_settings.color_mode = "RGBA"
        render.image_settings.color_depth = "8"
        scene.cycles.samples = spec["samples"]
        if old_eevee_samples is not None:
            eevee.taa_render_samples = spec["samples"]
        camera_data = bpy.data.cameras.new("SlotRenderCamera")
        datablocks.append(camera_data)
        camera = bpy.data.objects.new("SlotRenderCamera", camera_data)
        objects.append(camera)
        scene.collection.objects.link(camera)
        lights = []
        if spec["lighting_preset"] == "studio":
            for location, energy in (
                ((4, -4, 6), 1000),
                ((-4, -2, 3), 700),
                ((0, 4, 5), 1000),
            ):
                data = bpy.data.lights.new("SlotStudioLight", "AREA")
                datablocks.append(data)
                data.energy = energy
                data.shape = "DISK"
                data.size = 5
                light = bpy.data.objects.new("SlotStudioLight", data)
                objects.append(light)
                lights.append(light)
                scene.collection.objects.link(light)
                light.location = location
                light.rotation_euler = (
                    (-Vector(location)).to_track_quat("-Z", "Y").to_euler()
                )
        for index, view in enumerate(spec["views"]):
            if cancelled():
                was_cancelled = True
                break
            for name, hidden in view["hide_render"].items():
                ob = scene.objects.get(name)
                if ob is None:
                    raise ValueError(
                        "STALE_OBSERVATION: Render object no longer exists"
                    )
                ob.hide_render = hidden or (
                    spec["lighting_preset"] == "studio" and ob.type == "LIGHT"
                )
            data = view["camera"]
            camera.matrix_world = Matrix(data["matrix"])
            for key in (
                "lens",
                "ortho_scale",
                "clip_start",
                "clip_end",
                "sensor_width",
                "sensor_height",
                "sensor_fit",
                "shift_x",
                "shift_y",
            ):
                setattr(
                    camera_data,
                    key,
                    data["focal_length"] if key == "lens" else data[key],
                )
            camera_data.type = data["projection"]
            scene.camera = camera
            for light, offset in zip(lights, ((4, -4, 6), (-4, -2, 3), (0, 4, 5))):
                light.location = Vector(view["lighting_target"]) + Vector(offset)
                light.rotation_euler = (
                    (-Vector(offset)).to_track_quat("-Z", "Y").to_euler()
                )
            path = directory / ("view_%03d.png" % index)
            render.filepath = str(path)
            bpy.context.view_layer.update()
            if bpy.ops.render.render(write_still=True) != {"FINISHED"}:
                raise RuntimeError("RENDER_FAILED")
            paths.append(path)
            artifacts.append(_artifact(path, "view"))
            progress(
                {
                    "completed": len(paths),
                    "total": len(spec["views"]),
                    "artifact": artifacts[-1],
                }
            )
            if cancelled():
                was_cancelled = True
                break
        contact = _sheet(paths, directory, spec["views"])
        if contact:
            artifacts.append(contact)
        return {
            "artifacts": artifacts,
            "contact_sheet": contact,
            "completed": len(paths),
            "total": len(spec["views"]),
            "cancelled": was_cancelled,
            "status": "cancelled" if was_cancelled else "completed",
        }
    finally:
        scene.camera = old_camera
        for obj, hidden in visibility:
            obj.hide_render = hidden
        for key, value in old.items():
            setattr(render, key, value)
        for key, value in old_image.items():
            setattr(render.image_settings, key, value)
        scene.cycles.samples = old_samples
        if old_eevee_samples is not None:
            eevee.taa_render_samples = old_eevee_samples
        for ob in objects:
            bpy.data.objects.remove(ob, do_unlink=True)
        for data in datablocks:
            if isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)
            else:
                bpy.data.lights.remove(data)
        if scene.frame_current != old_frame or scene.frame_subframe != old_subframe:
            scene.frame_set(old_frame, subframe=old_subframe)
        bpy.context.view_layer.update()

# SPDX-License-Identifier: GPL-3.0-or-later
"""Viewport and final rendering, image return, camera placement."""

from __future__ import annotations

import ast
from array import array
import base64
import hashlib
import json
import math
import struct
import tempfile
import time
from pathlib import Path

import bpy

from ..quantized_hash import _hash_quantized, quantized_bytes, read_floats
from mathutils import Vector

from .errors import ToolError
from .script import _modifier_fingerprint, _shape_keys_fingerprint

MAX_IMAGE_BYTES = 8 * 1024 * 1024
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

VIEW_DIRECTIONS = {
    "front": (0.0, -1.0, 0.25),
    "back": (0.0, 1.0, 0.25),
    "left": (-1.0, 0.0, 0.25),
    "right": (1.0, 0.0, 0.25),
    "top": (0.0, -0.001, 1.0),
    "bottom": (0.0, -0.001, -1.0),
    "three_quarter": (1.0, -1.0, 0.55),
    "hero": (1.2, -1.4, 0.7),
}
PREVIEW_CAMERA = "__BridgePreviewCam"


def _temp_dir():
    path = Path(tempfile.gettempdir()) / "blender_ai_bridge"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _unique_path(prefix):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return _temp_dir() / f"{prefix}-{stamp}-{time.perf_counter_ns() % 1000000:06d}.png"


def _engine_ids():
    render = bpy.context.scene.render
    current = render.engine
    try:
        render.engine = "__BRIDGE_ENUM_PROBE__"
    except TypeError as exc:
        text = str(exc)
        marker = "not found in "
        if marker in text:
            try:
                items = ast.literal_eval(text.split(marker, 1)[1])
            except (ValueError, SyntaxError):
                items = None
            if isinstance(items, tuple) and all(isinstance(item, str) for item in items):
                return list(items)
    except Exception:
        pass
    finally:
        try:
            render.engine = current
        except Exception:
            pass
    return [item.identifier for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]


def _hash_string(digest, value):
    digest.update(str(value).encode("utf-8", "replace"))
    digest.update(b"\0")


def _hash_node_tree(digest, numbers, tree, max_nodes=300, max_links=500):
    if tree is None:
        digest.update(b"<no-tree>")
        return
    nodes = sorted(list(tree.nodes)[:max_nodes], key=lambda node: node.name)
    links = sorted(
        (
            (
                getattr(link.from_node, "name", ""),
                getattr(link.from_socket, "identifier", ""),
                getattr(link.to_node, "name", ""),
                getattr(link.to_socket, "identifier", ""),
            )
            for link in list(tree.links)[:max_links]
        )
    )
    digest.update(struct.pack("<2i", len(tree.nodes), len(tree.links)))
    for node in nodes:
        _hash_string(digest, getattr(node, "bl_idname", node.type))
        _hash_string(digest, node.name)
        _hash_string(digest, (bool(node.mute), bool(node.hide), getattr(node, "parent", None).name if getattr(node, "parent", None) else None))
        for socket in list(getattr(node, "inputs", []))[:12]:
            try:
                if socket.is_linked:
                    continue
                value = socket.default_value
                if isinstance(value, (int, float, bool)):
                    numbers((value,))
                elif isinstance(value, str):
                    _hash_string(digest, value)
                else:
                    numbers(value)
            except Exception:
                continue
    for link in links:
        for part in link:
            _hash_string(digest, part)


def _revision_shape_keys(mesh, max_points):
    return _shape_keys_fingerprint(mesh, max_points)


def _hash_mesh(digest, numbers, mesh, max_verts=200_000, max_loops=200_000, has_groups=True):
    vertices = mesh.vertices
    digest.update(struct.pack("<4i", len(vertices), len(mesh.edges), len(mesh.loops), len(mesh.polygons)))
    # All coordinates and UVs in one bulk read each (the per-vertex walk took seconds per mesh).
    digest.update(quantized_bytes(read_floats(vertices, "co", 3)))
    if has_groups:
        step = max(1, math.ceil(len(vertices) / max_verts)) if len(vertices) else 1
        for index in range(0, len(vertices), step):
            groups = vertices[index].groups
            if groups:
                digest.update(struct.pack("<i", index))
                for membership in groups:
                    digest.update(struct.pack("<i", int(membership.group)))
                    numbers((membership.weight,))
    uv_layer = mesh.uv_layers.active
    uv_count = min(len(mesh.loops), len(uv_layer.data)) if uv_layer is not None else 0
    if uv_layer is not None and uv_count:
        _hash_string(digest, uv_layer.name)
        digest.update(quantized_bytes(read_floats(uv_layer.data, "uv", 2)))
    shape_keys, _limited = _revision_shape_keys(mesh, max_verts)
    _hash_string(digest, shape_keys)


def _hash_light(digest, numbers, light):
    _hash_string(digest, light.type)
    numbers((light.energy, light.shadow_soft_size, getattr(light, "spot_size", 0.0), getattr(light, "spot_blend", 0.0)))
    numbers(light.color)
    _hash_string(
        digest,
        (
            bool(light.use_shadow),
            bool(getattr(light, "use_contact_shadow", False)),
            getattr(light, "shape", None),
        ),
    )


def _hash_object(digest, numbers, obj):
    _hash_string(digest, obj.name)
    _hash_string(digest, obj.type)
    _hash_string(digest, obj.parent.name if obj.parent else None)
    _hash_string(
        digest,
        (
            bool(obj.hide_viewport),
            bool(obj.hide_render),
            obj.display_type,
            obj.instance_type if hasattr(obj, "instance_type") else None,
            getattr(getattr(obj, "instance_collection", None), "name", None),
            obj.library.filepath if obj.library else None,
        ),
    )
    numbers(obj.location)
    numbers(obj.rotation_euler)
    numbers(obj.rotation_quaternion)
    numbers(obj.scale)
    for row in obj.matrix_world:
        numbers(row)
    _hash_string(digest, tuple((group.index, group.name) for group in obj.vertex_groups))
    for modifier in obj.modifiers:
        _hash_string(digest, _modifier_fingerprint(modifier))
    if obj.type == "MESH" and obj.data:
        _hash_mesh(digest, numbers, obj.data, has_groups=bool(obj.vertex_groups))
    if obj.type == "LIGHT" and obj.data:
        _hash_light(digest, numbers, obj.data)
    if obj.type == "ARMATURE" and obj.data:
        for bone in list(obj.data.bones)[:500]:
            _hash_string(
                digest,
                (
                    bone.name,
                    bone.parent.name if bone.parent else None,
                    bool(bone.use_deform),
                    bool(bone.use_connect),
                    round(float(getattr(bone, "roll", 0.0)), 5),
                ),
            )
            numbers(bone.head_local)
            numbers(bone.tail_local)
        if obj.pose:
            for pose_bone in list(obj.pose.bones)[:500]:
                _hash_string(digest, pose_bone.name)
                numbers(pose_bone.location)
                numbers(pose_bone.rotation_euler)
                numbers(pose_bone.rotation_quaternion)
                numbers(pose_bone.scale)
                for row in pose_bone.matrix:
                    numbers(row)
                for constraint in pose_bone.constraints:
                    _hash_string(
                        digest,
                        (
                            constraint.name,
                            constraint.type,
                            getattr(getattr(constraint, "target", None), "name", None),
                            round(float(constraint.influence), 5),
                            bool(constraint.mute),
                        ),
                    )
    for slot in getattr(obj, "material_slots", []):
        material = slot.material
        if material is None:
            digest.update(b"<none>")
            continue
        _hash_string(digest, (material.name, material.library.filepath if material.library else None))
        try:
            if material.use_nodes and material.node_tree:
                _hash_node_tree(digest, numbers, material.node_tree)
            else:
                numbers(material.diffuse_color)
        except Exception:
            pass


def _hash_world(digest, numbers, world):
    if world is None:
        digest.update(b"<no-world>")
        return
    _hash_string(digest, (world.name, world.library.filepath if world.library else None))
    if world.use_nodes and world.node_tree:
        _hash_node_tree(digest, numbers, world.node_tree)
    else:
        numbers(world.color)


def _scene_revision(_scene_identity=None, _standard_revision=None):
    """Bounded change evidence, not a complete scene-content hash.

    Mesh/UV/shape-key coordinates are quantized to 1e-5 and sampled above
    their budgets. Nested modifier structs/collections and arbitrary node/image
    contents are not covered; equal revisions alone do not prove freshness.
    """
    digest = hashlib.blake2b(digest_size=12)

    def numbers(values):
        if isinstance(values, array) and values.typecode == "f":
            items = [int(round(value * 100000)) for value in values]
            if items:
                _hash_quantized(digest, items)
            return
        items = []
        for value in values:
            if isinstance(value, (int, float)):
                items.append(int(round(float(value) * 100000)))
            else:
                try:
                    items.extend(int(round(float(item) * 100000)) for item in value)
                except TypeError:
                    continue
        if items:
            _hash_quantized(digest, items)

    scene = bpy.context.scene
    render = scene.render
    view_layer = getattr(bpy.context, "view_layer", None)
    active_name = getattr(view_layer.objects.active, "name", None) if view_layer else None
    selected_names = tuple(sorted(obj.name for obj in view_layer.objects if obj.select_get())) if view_layer else ()
    _hash_string(digest, scene.name if _scene_identity is None else _scene_identity)
    standard = None
    if _standard_revision is not None:
        standard = hashlib.blake2b(digest_size=12)
        _hash_string(standard, scene.name)
        primary = digest
        class BothDigests:
            def update(self, value):
                primary.update(value)
                standard.update(value)
            def hexdigest(self):
                return primary.hexdigest()
        digest = BothDigests()
    _hash_string(digest, render.engine)
    _hash_string(
        digest,
        (
            scene.frame_current,
            float(getattr(scene, "frame_subframe", 0.0) or 0.0),
            scene.frame_start,
            scene.frame_end,
            render.resolution_x,
            render.resolution_y,
            render.resolution_percentage,
            bool(render.film_transparent),
            scene.unit_settings.system,
            scene.unit_settings.scale_length,
            scene.view_settings.look,
            scene.view_settings.exposure,
            scene.view_settings.gamma,
            bpy.context.mode,
            active_name,
            selected_names,
        ),
    )
    shading = scene.display.shading if scene.display else None
    if shading:
        _hash_string(digest, (shading.light, shading.color_type, tuple(shading.single_color)))
    if scene.camera:
        _hash_string(digest, scene.camera.name)
        numbers(scene.camera.location)
        numbers(scene.camera.rotation_euler)
        numbers(scene.camera.rotation_quaternion)
        numbers(scene.camera.scale)
        for row in scene.camera.matrix_world:
            numbers(row)
        if scene.camera.data:
            camera = scene.camera.data
            _hash_string(digest, (camera.type, camera.sensor_fit, camera.lens, camera.ortho_scale, camera.shift_x, camera.shift_y, camera.clip_start, camera.clip_end))
            numbers((camera.sensor_width, camera.sensor_height))
    _hash_world(digest, numbers, scene.world)
    for obj in sorted(scene.objects, key=lambda item: item.name):
        if obj.name == PREVIEW_CAMERA:
            continue
        _hash_object(digest, numbers, obj)
    if standard is not None:
        _standard_revision["scene_revision"] = standard.hexdigest()[:16]
    return digest.hexdigest()[:16]


def _resolve_engine(requested):
    identifiers = _engine_ids()
    if not requested or str(requested).lower() in {"auto", ""}:
        current = bpy.context.scene.render.engine
        return current if current in identifiers else (identifiers[0] if identifiers else current)
    key = str(requested).lower()
    candidates = []
    if key == "eevee":
        candidates = ["BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"]
    elif key == "cycles":
        candidates = ["CYCLES"]
    else:
        candidates = [str(requested)]
    for candidate in candidates:
        if candidate in identifiers:
            return candidate
    raise ToolError(f"Render engine '{requested}' is unavailable; available: {identifiers}")


def _png_size(path):
    try:
        with open(path, "rb") as handle:
            header = handle.read(24)
        if header[:8] == b"\x89PNG\r\n\x1a\n":
            width, height = struct.unpack(">II", header[16:24])
            return width, height
    except OSError:
        pass
    return None, None


def _image_result(path, meta):
    path = Path(path)
    if not path.is_file():
        raise ToolError(f"Image was not written: {path}")
    size = path.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ToolError(f"Image is too large to return ({size} bytes); lower the resolution")
    width, height = _png_size(path)
    payload = {
        **meta,
        "path": str(path),
        "size_bytes": size,
        "width": width,
        "height": height,
        "scene_revision": _scene_revision(),
    }
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return {
        "content": [
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False)},
            {"type": "image", "data": data, "mimeType": "image/png"},
        ],
        "structuredContent": payload,
        "isError": False,
    }


def _render_final(path, width, height, engine, samples):
    scene = bpy.context.scene
    render = scene.render
    saved = {
        "resolution_x": render.resolution_x,
        "resolution_y": render.resolution_y,
        "resolution_percentage": render.resolution_percentage,
        "engine": render.engine,
        "filepath": render.filepath,
        "file_format": render.image_settings.file_format,
        "compression": render.image_settings.compression,
    }
    saved_samples = None
    try:
        if width:
            render.resolution_x = int(width)
        if height:
            render.resolution_y = int(height)
        render.resolution_percentage = 100
        render.engine = _resolve_engine(engine)
        if samples:
            if render.engine == "CYCLES" and hasattr(scene, "cycles"):
                saved_samples = ("cycles", scene.cycles.samples)
                scene.cycles.samples = int(samples)
            elif hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
                saved_samples = ("eevee", scene.eevee.taa_render_samples)
                scene.eevee.taa_render_samples = int(samples)
        render.filepath = str(path)
        render.image_settings.file_format = "PNG"
        render.image_settings.compression = 100
        # Unique names are usual, but a collision does not establish ownership.
        if Path(path).exists() or Path(path).is_symlink():
            raise ToolError("OUTPUT_EXISTS: refusing to overwrite existing render output")
        result = bpy.ops.render.render(write_still=True)
        if "CANCELLED" in result:
            raise ToolError("Render was cancelled by Blender; no new image was produced")
        if "FINISHED" not in result:
            raise ToolError(f"Render did not finish (operator result: {sorted(result)!r})")
        return render.engine
    finally:
        render.resolution_x = saved["resolution_x"]
        render.resolution_y = saved["resolution_y"]
        render.resolution_percentage = saved["resolution_percentage"]
        render.engine = saved["engine"]
        render.filepath = saved["filepath"]
        render.image_settings.file_format = saved["file_format"]
        render.image_settings.compression = saved["compression"]
        if saved_samples and saved_samples[0] == "eevee":
            scene.eevee.taa_render_samples = saved_samples[1]
        elif saved_samples and saved_samples[0] == "cycles":
            scene.cycles.samples = saved_samples[1]


def _viewport_target(window_index=-1, area_index=-1):
    """The 3D Viewport render_viewport works on (viewport.select_view3d), or None without a GUI
    viewport. An explicit window/area that does not resolve is an error, not a silent fallback."""
    from . import viewport
    explicit = window_index >= 0 or area_index >= 0
    try:
        return viewport.select_view3d(window_index, area_index)
    except RuntimeError:
        if explicit:
            raise ToolError("HEADLESS_VIEWPORT_UNAVAILABLE: no GUI window to take window_index/area_index from")
        return None
    except (ValueError, LookupError) as exc:
        if explicit:
            raise ToolError(f"INVALID_INPUT: {exc}")
        return None


def _describe_target(target):
    from . import viewport
    return viewport.target_description(*target)


def _view_capture(space, region, region_3d):
    return dict(space=space, region=region, perspective=region_3d.view_perspective,
                view_matrix=region_3d.view_matrix.copy(), window_matrix=region_3d.window_matrix.copy(),
                region_size=(int(region.width), int(region.height)))


def _screenshot_viewport(path, target, width=0, capture=None):
    """What the owner sees in the area, read from the window (Window.screenshot).

    render.opengl cannot draw Rendered shading for Cycles (it gives a flat grey silhouette), so
    Rendered areas are captured from the screen: the image is the region size (downscaled to
    width), with Blender's own overlays as shown, and a Cycles view may still be refining."""
    import shutil
    from . import viewport
    window, _window_index, _area_index, area, region, _selected_by = target
    if Path(path).exists() or Path(path).is_symlink():
        raise ToolError("OUTPUT_EXISTS: refusing to overwrite existing viewport output")
    shot, out_width, out_height, _capture_s, _encode_s = viewport._capture(
        window, area, region, int(width) if width and width > 0 else viewport.MAX_VIEWPORT_WIDTH, False)
    shutil.move(str(shot), str(path))
    space = area.spaces.active
    if capture is not None and getattr(space, "region_3d", None) is not None:
        capture.update(_view_capture(space, region, space.region_3d))
    return out_width, out_height


def _render_opengl(path, view, width=0, height=0, capture=None, target=None):
    if target is None:
        return False
    window, _window_index, _area_index, area, region, _selected_by = target
    space = area.spaces.active
    region_3d = space.region_3d if space else None
    render = bpy.context.scene.render
    if Path(path).exists() or Path(path).is_symlink():
        raise ToolError("OUTPUT_EXISTS: refusing to overwrite existing viewport output")
    view_fields = (
        "view_perspective", "view_rotation", "view_location", "view_distance",
        "view_camera_offset", "view_camera_zoom",
    )
    previous_view = {}
    if region_3d:
        for name in view_fields:
            value = getattr(region_3d, name)
            previous_view[name] = value.copy() if hasattr(value, "copy") else value
    previous_render = {
        "filepath": render.filepath,
        "file_format": render.image_settings.file_format,
        "resolution_x": render.resolution_x,
        "resolution_y": render.resolution_y,
        "resolution_percentage": render.resolution_percentage,
    }
    try:
        if view == "camera" and bpy.context.scene.camera and region_3d:
            with bpy.context.temp_override(window=window, area=area, region=region):
                if region_3d.view_perspective != "CAMERA":
                    bpy.ops.view3d.view_camera()
        render.filepath = str(path)
        render.image_settings.file_format = "PNG"
        if width > 0:
            render.resolution_x = width
        if height > 0:
            render.resolution_y = height
        render.resolution_percentage = 100
        with bpy.context.temp_override(window=window, area=area, region=region):
            result = bpy.ops.render.opengl(write_still=True, view_context=True)
        if "CANCELLED" in result:
            raise ToolError("Viewport render was cancelled by Blender; no new image was produced")
        if "FINISHED" not in result:
            raise ToolError(f"Viewport render did not finish (operator result: {sorted(result)!r})")
        if capture is not None and region_3d:
            # Matrices of the view just rendered, before the region is restored: overlay layers reuse them.
            capture.update(_view_capture(space, region, region_3d))
        return Path(path).is_file()
    finally:
        import sys
        active_error = sys.exc_info()[0] is not None
        restore_error = None
        if region_3d:
            try:
                region_3d.view_perspective = previous_view["view_perspective"]
            except Exception as exc:
                restore_error = exc
            for name in view_fields[1:]:
                try:
                    setattr(region_3d, name, previous_view[name])
                except Exception as exc:
                    restore_error = restore_error or exc
        for name, value in previous_render.items():
            attr = "file_format" if name == "file_format" else name
            target = render.image_settings if name == "file_format" else render
            try:
                setattr(target, attr, value)
            except Exception as exc:
                restore_error = restore_error or exc
        if restore_error is not None and not active_error:
            raise restore_error


def _view3d_space():
    target = _viewport_target()
    if target is None:
        return None, None
    return target[3].spaces.active, target[4]


def _region_projection(window_matrix, region_size, out_size):
    """Viewport projection refitted to the output size (sensor fit AUTO, like render.opengl off-camera)."""
    projection = window_matrix.copy()
    rw, rh = region_size
    width, height = out_size
    k = projection[0][0] if rw >= rh else projection[1][1]
    if width >= height:
        projection[0][0], projection[1][1] = k, k * width / height
    else:
        projection[0][0], projection[1][1] = k * height / width, k
    return projection


def _overlay_snapshot(path, capture=None, camera=None):
    """Draw agent overlay layers (overlay_draw / ws.overlay) onto a finished snapshot PNG.

    Uses the snapshot's own view: a camera (scene, preview or viewport in camera view) or the
    viewport's view refitted to the output size. Returns metadata, or None when there are no layers.
    """
    from . import agent_desk
    if not agent_desk._LAYERS:
        return None
    try:
        width, height = _png_size(path)
        if not width or not height:
            return {"applied": False, "error": "snapshot size unknown"}
        capture = capture or {}
        scene = bpy.context.scene
        if camera is None and capture.get("perspective") == "CAMERA":
            camera = scene.camera
        if camera is not None:
            render = scene.render
            view_matrix = camera.matrix_world.inverted()
            projection = camera.calc_matrix_camera(
                bpy.context.evaluated_depsgraph_get(), x=width, y=height,
                scale_x=render.pixel_aspect_x, scale_y=render.pixel_aspect_y)
        elif capture.get("view_matrix") is not None:
            view_matrix = capture["view_matrix"]
            projection = _region_projection(capture["window_matrix"], capture["region_size"], (width, height))
        else:
            return {"applied": False, "error": "no view matrices for this snapshot"}
        space, region = capture.get("space"), capture.get("region")
        if space is None or region is None:
            space, region = _view3d_space()
        drawn = agent_desk.snapshot_layers(view_matrix, projection, width, height, space, region)
        if drawn is None:
            return None
        layer, info = drawn
        import numpy as np
        from . import vision
        base = vision._load_pixels(path)
        if base.shape[:2] != layer.shape[:2]:
            return {"applied": False, "error": f"size mismatch {base.shape[:2]} vs {layer.shape[:2]}", **info}
        over = layer.astype(np.float32) / 255.0  # premultiplied: ALPHA blend into a clear target
        keep = 1.0 - over[..., 3:4]
        out = np.empty_like(base)
        out[..., :3] = over[..., :3] + base[..., :3] * keep
        out[..., 3:] = over[..., 3:] + base[..., 3:] * keep
        vision._save_array_png(np.clip(out, 0.0, 1.0), Path(path).as_posix())
        return {"applied": True, "covered_pixels": int((layer[..., 3] > 0).sum()), **info}
    except Exception as exc:  # the snapshot itself is valid; report the overlay failure instead of losing it
        return {"applied": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def _frame_objects(names):
    scene = bpy.context.scene
    if names:
        objects = []
        for name in names:
            obj = scene.objects.get(name)
            if obj is None:
                raise ToolError(f"Object '{name}' not found in the scene")
            objects.append(obj)
        return objects
    objects = [
        obj for obj in scene.objects
        if obj.type in {"MESH", "CURVE", "SURFACE", "META", "FONT"} and not obj.hide_viewport
    ]
    return objects or list(scene.objects)


def _combined_bounds(objects):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    for obj in objects:
        try:
            evaluated = obj.evaluated_get(depsgraph)
            for corner in evaluated.bound_box:
                point = evaluated.matrix_world @ Vector(corner)
                for index in range(3):
                    low[index] = min(low[index], point[index])
                    high[index] = max(high[index], point[index])
        except Exception:
            continue
    if low[0] == float("inf"):
        return Vector((0.0, 0.0, 0.0)), 1.0
    center = Vector(tuple((low[index] + high[index]) / 2.0 for index in range(3)))
    size = max(high[index] - low[index] for index in range(3))
    return center, max(1e-4, float(size))


def _place_preview_camera(view, objects):
    scene = bpy.context.scene
    center, size = _combined_bounds(objects)
    direction = Vector(VIEW_DIRECTIONS[view]).normalized()
    distance = max(0.5, size * 2.0 + 0.5)
    obj = bpy.data.objects.get(PREVIEW_CAMERA)
    created = False
    if obj is None:
        data = bpy.data.cameras.new(PREVIEW_CAMERA)
        obj = bpy.data.objects.new(PREVIEW_CAMERA, data)
        scene.collection.objects.link(obj)
        created = True
    obj.rotation_mode = "XYZ"
    obj.location = center + direction * distance
    obj.rotation_euler = (center - obj.location).to_track_quat("-Z", "Y").to_euler()
    obj.data.lens = 50.0
    saved = scene.camera
    if saved == obj:
        saved = None
    scene.camera = obj
    return obj, created, saved, [item.name for item in objects]


def _drop_preview_camera(obj, created, saved):
    scene = bpy.context.scene
    scene.camera = saved
    if created:
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data.users == 0:
            bpy.data.cameras.remove(data)


def _preflight_empty_compositor(engine):
    """Blender 5.2 Cycles: enabled empty group finishes without writing an image."""
    scene = bpy.context.scene
    requested = str(engine or "auto").lower()
    known_cycles = requested == "cycles" or (requested == "auto" and scene.render.engine == "CYCLES")
    tree = getattr(scene, "compositing_node_group", None)
    if known_cycles and scene.render.use_compositing and tree is not None and len(tree.nodes) == 0:
        raise ToolError("The enabled compositor group is empty and cannot write an image; disable compositing or configure the group.")


def _preflight_render_viewport(width=1024, height=768, view="camera", quality="fast", engine="auto", frame_objects=None,
                               overlays=True, window_index=-1, area_index=-1):
    if view not in {"camera", "current", *VIEW_DIRECTIONS}:
        raise ToolError("Unknown view preset")
    if quality not in {"fast", "final"}:
        raise ToolError("quality must be 'fast' or 'final'")
    scene = bpy.context.scene
    if view == "camera" and scene.camera is None:
        raise ToolError("No active camera. Create one with place_camera first.")
    if quality == "final" and view not in VIEW_DIRECTIONS and scene.camera is None:
        raise ToolError("No active camera. Create one with place_camera first.")
    if quality == "final" and view not in VIEW_DIRECTIONS:
        _preflight_empty_compositor(engine)
    if int(window_index) < -1 or int(area_index) < -1:
        raise ToolError("window_index and area_index must be -1 (automatic) or >= 0")


def render_viewport(width=1024, height=768, view="camera", quality="fast", engine="auto", frame_objects=None,
                    overlays=True, window_index=-1, area_index=-1):
    if view not in {"camera", "current", *VIEW_DIRECTIONS}:
        raise ToolError("Unknown view preset")
    if quality not in {"fast", "final"}:
        raise ToolError("quality must be 'fast' or 'final'")
    scene = bpy.context.scene
    _preflight_render_viewport(width, height, view, quality, engine, frame_objects, overlays, window_index, area_index)
    path = _unique_path("viewport")
    if view in VIEW_DIRECTIONS:
        objects = _frame_objects(frame_objects or [])
        camera, created, saved, names = _place_preview_camera(view, objects)
        try:
            _render_final(path, width, height, engine, 16 if quality == "fast" else 0)
            overlay = _overlay_snapshot(path, camera=camera) if overlays else None
        finally:
            _drop_preview_camera(camera, created, saved)
        meta = {
            "render_mode": "final",
            "view": view,
            "quality": quality,
            "engine": scene.render.engine,
            "frame_objects": names,
            "camera": camera.name if not created else "temporary",
        }
        if overlay is not None:
            meta["overlay"] = overlay
        return _image_result(path, meta)
    if view == "camera" and scene.camera is None:
        raise ToolError("No active camera. Create one with place_camera first.")
    used = "opengl"
    capture = {}
    target = _viewport_target(int(window_index), int(area_index)) if quality == "fast" else None
    space = target[3].spaces.active if target is not None else None
    rendered = target is not None and getattr(space.shading, "type", None) == "RENDERED"
    in_camera = rendered and getattr(space.region_3d, "view_perspective", None) == "CAMERA"
    if rendered and (view == "current" or in_camera):
        used = "viewport_screenshot"
        _screenshot_viewport(path, target, width, capture)
    elif rendered:
        # Rendered area not looking through the camera: switching it would restart the owner's
        # progressive render and still not give a finished frame, so render the camera instead.
        used = "final"
        capture = {"perspective": "CAMERA"}
        _render_final(path, width, height, engine, 16)
    elif quality == "fast":
        if not _render_opengl(path, view, width, height, capture, target):
            if scene.camera is None:
                raise ToolError("No active camera for the final fallback. Create one with place_camera first.")
            used = "final"
            capture = {"perspective": "CAMERA"}
            _render_final(path, width, height, engine, 16)
    else:
        if scene.camera is None:
            raise ToolError("No active camera. Create one with place_camera first.")
        used = "final"
        capture = {"perspective": "CAMERA"}
        _render_final(path, width, height, engine, 0)
    meta = {
        "render_mode": used,
        "view": view,
        "quality": quality,
        "engine": scene.render.engine,
    }
    if target is not None:
        meta["viewport"] = _describe_target(target)
    if used == "viewport_screenshot":
        meta["size_from"] = "viewport_region"
    overlay = _overlay_snapshot(path, capture) if overlays else None
    if overlay is not None:
        meta["overlay"] = overlay
    return _image_result(path, meta)


def _preflight_render_scene_image(engine="auto", samples=0, width=0, height=0):
    if bpy.context.scene.camera is None:
        raise ToolError("No active camera. Create one with place_camera first.")
    _preflight_empty_compositor(engine)


def render_scene_image(engine="auto", samples=0, width=0, height=0):
    _preflight_render_scene_image(engine, samples, width, height)
    if bpy.context.scene.camera is None:
        raise ToolError("No active camera. Create one with place_camera first.")
    path = _unique_path("render")
    used_engine = _render_final(path, width or 0, height or 0, engine, samples or 0)
    return _image_result(
        path,
        {
            "render_mode": "final",
            "engine": used_engine,
            "samples": samples,
        },
    )


def _allowed_read_roots():
    roots = [_temp_dir()]
    if bpy.data.filepath:
        roots.append(Path(bpy.data.filepath).resolve().parent)
    return roots


def view_image(path):
    candidate = Path(str(path)).expanduser()
    try:
        candidate = candidate.resolve()
    except OSError as exc:
        raise ToolError(f"Invalid path: {exc}") from exc
    if candidate.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ToolError("Only png, jpg/jpeg and webp images can be viewed")
    if not candidate.is_file():
        raise ToolError(f"File not found: {candidate}")
    allowed = [root.resolve() for root in _allowed_read_roots()]
    if not any(candidate == root or root in candidate.parents for root in allowed):
        raise ToolError("Path is outside the bridge temp folder and the current project folder")
    size = candidate.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ToolError(f"Image is too large ({size} bytes)")
    mime = "image/png"
    if candidate.suffix.lower() in {".jpg", ".jpeg"}:
        mime = "image/jpeg"
    elif candidate.suffix.lower() == ".webp":
        mime = "image/webp"
    payload = {"path": str(candidate), "size_bytes": size, "mimeType": mime}
    data = base64.b64encode(candidate.read_bytes()).decode("ascii")
    return {
        "content": [
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False)},
            {"type": "image", "data": data, "mimeType": mime},
        ],
        "structuredContent": payload,
        "isError": False,
    }


def place_camera(name="AgentCam", location=None, look_at=None, rotation=None, lens_mm=35.0, set_active=True):
    name = str(name or "AgentCam")
    obj = bpy.data.objects.get(name)
    if obj is not None and obj.type != "CAMERA":
        raise ToolError(f"Object '{name}' exists and is not a camera")
    if obj is None:
        camera_data = bpy.data.cameras.new(name)
        obj = bpy.data.objects.new(name, camera_data)
        bpy.context.scene.collection.objects.link(obj)
    obj.rotation_mode = "XYZ"
    if location is not None:
        if len(location) != 3:
            raise ToolError("location must be [x, y, z]")
        obj.location = Vector(location)
    if look_at is not None:
        if len(look_at) != 3:
            raise ToolError("look_at must be [x, y, z]")
        direction = Vector(look_at) - obj.location
        if direction.length < 1e-6:
            raise ToolError("look_at must differ from the camera location")
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    elif rotation is not None:
        if len(rotation) != 3:
            raise ToolError("rotation must be [rx, ry, rz] in degrees")
        obj.rotation_euler = tuple(math.radians(value) for value in rotation)
    if lens_mm and float(lens_mm) > 0:
        obj.data.lens = float(lens_mm)
    if set_active:
        bpy.context.scene.camera = obj
    return {
        "name": obj.name,
        "location": [round(float(value), 6) for value in obj.location],
        "rotation_deg": [round(math.degrees(float(value)), 4) for value in obj.rotation_euler],
        "lens_mm": round(float(obj.data.lens), 3),
        "active": bpy.context.scene.camera == obj,
    }


VEC3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}

TOOLS = {
    "render_viewport": {
        "fn": render_viewport,
        "description": "Capture a PNG. view='camera' uses the scene camera; 'current' uses the viewport; front/back/left/right/top/bottom/three_quarter/hero create a temporary framed camera around frame_objects (or all visible geometry). quality='fast' uses the viewport when available, otherwise a low-sample final render. Agent overlay layers (overlay_draw) are drawn into the image with scene depth; overlays=false gives the clean image. For the owner's exact screen with Blender's own overlays use viewport_frame. Use after visible changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "width": {"type": "integer", "default": 1024, "minimum": 64, "maximum": 4096},
                "height": {"type": "integer", "default": 768, "minimum": 64, "maximum": 4096},
                "view": {
                    "type": "string",
                    "enum": ["camera", "current", *VIEW_DIRECTIONS],
                    "default": "camera",
                },
                "quality": {"type": "string", "enum": ["fast", "final"], "default": "fast"},
                "engine": {"type": "string", "default": "auto"},
                "frame_objects": {"type": "array", "items": {"type": "string"}, "default": []},
                "overlays": {
                    "type": "boolean",
                    "default": True,
                    "description": "Draw agent overlay layers (overlay_draw / ws.overlay) into the image with scene depth.",
                },
                "window_index": {
                    "type": "integer", "minimum": -1, "default": -1,
                    "description": "3D Viewport for view='camera'/'current'. -1: the area whose view changed most recently across all windows, else the largest. The response names it in meta.viewport.",
                },
                "area_index": {"type": "integer", "minimum": -1, "default": -1,
                               "description": "-1: automatic; >=0: that VIEW_3D area of the window."},
            },
        },
        "annotations": READ_ONLY,
    },
    "render_scene_image": {
        "fn": render_scene_image,
        "description": "Final render through the scene camera and return a PNG image. Use for a deliverable image, not for quick verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "default": "auto"},
                "samples": {"type": "integer", "default": 0, "minimum": 0, "maximum": 4096},
                "width": {"type": "integer", "default": 0, "minimum": 0, "maximum": 16384},
                "height": {"type": "integer", "default": 0, "minimum": 0, "maximum": 16384},
            },
        },
        "annotations": READ_ONLY,
    },
    "view_image": {
        "fn": view_image,
        "description": "Return an existing PNG/JPG/WebP image from the bridge temp folder or the current project folder.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        "annotations": READ_ONLY,
    },
    "place_camera": {
        "fn": place_camera,
        "description": "Create or re-pose a camera, aim it at a world point and optionally make it the render camera. Reuses the same name on repeat calls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "AgentCam"},
                "location": VEC3,
                "look_at": VEC3,
                "rotation": VEC3,
                "lens_mm": {"type": "number", "default": 35.0},
                "set_active": {"type": "boolean", "default": True},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

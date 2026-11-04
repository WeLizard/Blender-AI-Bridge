"""Repeatable, non-destructive visual diagnostics for a Blender character.

Usage (Blender 5.2+):
  blender --background --factory-startup --disable-autoexec scene.blend \
    --python-exit-code 1 --python visual_character_acceptance_blender.py -- \
    --config config.json --output F:/path/to/output

The JSON config has ``render_meshes`` (exact object names), optional ``rig``
(exact armature object name), optional top-level ``neutralize_shape_keys``
(channel names set to zero before every shot), and ``shots``. Each shot has
``id``, ``focus_meshes`` (subset of render_meshes, used only for camera framing
and pose-motion measurement), ``view`` (front, three_quarter,
side, back), optional ``shape_keys`` (channel name to weight), and optional
``bone_rotations`` (bone name to XYZ Euler degrees), and optional
``bone_translations`` (bone name to local XYZ offsets). Rotation values are
added component-wise to each source bone's XYZ Euler decomposition; translation
values are added to the source local pose location. Requested shape-key
channels are searched/applied across all render meshes; a channel may be absent
on some, but must exist on at least one. Neutralized channels follow the same
rule.
Shots with missing requested keys/bones are blocked and are not rendered.

The runner changes only the in-memory scene and creates outputs only below the
given output directory. It does not save the blend file or export assets.
Rendered images are evidence, not automatic visual-quality passes. Shape-key
weights are set for matching keys; unspecified keys retain the source values.
Pose motion is measured against evaluated vertices immediately before applying
the shot's requested bone rotations.
"""

import bpy
import hashlib
import json
import math
import os
import sys
import traceback
import uuid
from mathutils import Vector


VIEWS = {
    "front": Vector((0.0, -1.0, 0.0)),
    "three_quarter": Vector((-1.0, -1.0, 0.0)),
    "side": Vector((1.0, 0.0, 0.0)),
    "back": Vector((0.0, 1.0, 0.0)),
}
WIDTH = 1024
HEIGHT = 1024
MARGIN = 1.12


def _args():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    config = output = None
    i = 0
    while i < len(argv):
        if argv[i] == "--config" and i + 1 < len(argv):
            config = argv[i + 1]
            i += 2
        elif argv[i] == "--output" and i + 1 < len(argv):
            output = argv[i + 1]
            i += 2
        else:
            raise ValueError("Unknown or incomplete argument: " + argv[i])
    if not config or not output:
        raise ValueError("Required arguments: --config <config.json> --output <dir>")
    return os.path.abspath(config), os.path.abspath(output)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_safe(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "to_list"):
        return value.to_list()
    try:
        return list(value)
    except TypeError:
        return str(value)


def _capture_settings(scene):
    return {
        "camera": scene.camera,
        "frame": scene.frame_current,
        "subframe": scene.frame_subframe,
        "render": {
            "engine": scene.render.engine,
            "resolution_x": scene.render.resolution_x,
            "resolution_y": scene.render.resolution_y,
            "resolution_percentage": scene.render.resolution_percentage,
            "filepath": scene.render.filepath,
            "film_transparent": scene.render.film_transparent,
            "use_file_extension": scene.render.use_file_extension,
            "file_format": scene.render.image_settings.file_format,
            "color_mode": scene.render.image_settings.color_mode,
            "color_depth": scene.render.image_settings.color_depth,
            "view_transform": scene.view_settings.view_transform,
            "look": scene.view_settings.look,
            "exposure": scene.view_settings.exposure,
            "gamma": scene.view_settings.gamma,
        },
        "world_color": tuple(scene.world.color) if scene.world else None,
        "display_shading": {
            "light": scene.display.shading.light,
            "color_type": scene.display.shading.color_type,
            "background_type": scene.display.shading.background_type,
            "show_shadows": scene.display.shading.show_shadows,
            "show_cavity": scene.display.shading.show_cavity,
            "cavity_type": scene.display.shading.cavity_type,
            "show_specular_highlight": scene.display.shading.show_specular_highlight,
        },
    }


def _restore_settings(scene, state):
    scene.camera = state["camera"]
    scene.frame_set(state["frame"], subframe=state["subframe"])
    render = state["render"]
    scene.render.engine = render["engine"]
    scene.render.resolution_x = render["resolution_x"]
    scene.render.resolution_y = render["resolution_y"]
    scene.render.resolution_percentage = render["resolution_percentage"]
    scene.render.filepath = render["filepath"]
    scene.render.film_transparent = render["film_transparent"]
    scene.render.use_file_extension = render["use_file_extension"]
    scene.render.image_settings.file_format = render["file_format"]
    scene.render.image_settings.color_mode = render["color_mode"]
    scene.render.image_settings.color_depth = render["color_depth"]
    scene.view_settings.view_transform = render["view_transform"]
    scene.view_settings.look = render["look"]
    scene.view_settings.exposure = render["exposure"]
    scene.view_settings.gamma = render["gamma"]
    if scene.world and state["world_color"] is not None:
        scene.world.color = state["world_color"]
    for name, value in state["display_shading"].items():
        setattr(scene.display.shading, name, value)


def _key_values(objects):
    values = {}
    for obj in objects:
        if obj.type != "MESH" or not obj.data.shape_keys:
            continue
        for key in obj.data.shape_keys.key_blocks:
            values[(obj.name, key.name)] = key.value
    return values


def _restore_key_values(objects, values):
    for obj in objects:
        if obj.type != "MESH" or not obj.data.shape_keys:
            continue
        for key in obj.data.shape_keys.key_blocks:
            token = (obj.name, key.name)
            if token in values:
                key.value = values[token]


def _neutralize_shape_keys(meshes, channels, source_values):
    applied = {}
    for channel in channels:
        applied[channel] = []
        for obj in meshes.values():
            keys = obj.data.shape_keys
            block = keys.key_blocks.get(channel) if keys else None
            if block:
                token = (obj.name, block.name)
                applied[channel].append({
                    "mesh": obj.name,
                    "key": block.name,
                    "source_weight": source_values.get(token, block.value),
                    "applied_weight": 0.0,
                })
                block.value = 0.0
    return applied


def _key_restore_errors(objects, values):
    errors = []
    for obj in objects:
        if obj.type != "MESH" or not obj.data.shape_keys:
            continue
        for key in obj.data.shape_keys.key_blocks:
            token = (obj.name, key.name)
            if token in values and not math.isclose(key.value, values[token], abs_tol=1e-7):
                errors.append("shape key %s/%s was not restored" % token)
    return errors


def _bone_snapshot(rig):
    if not rig or rig.type != "ARMATURE":
        return {}
    return {
        bone.name: (bone.rotation_mode, bone.rotation_euler.copy(), bone.rotation_quaternion.copy(),
                    bone.location.copy(), bone.scale.copy())
        for bone in rig.pose.bones
    }


def _restore_bones(rig, values):
    if not rig:
        return
    for name, (mode, euler, quat, location, scale) in values.items():
        bone = rig.pose.bones.get(name)
        if bone:
            bone.rotation_mode = mode
            bone.rotation_euler = euler
            bone.rotation_quaternion = quat
            bone.location = location
            bone.scale = scale


def _bone_restore_errors(rig, values):
    errors = []
    if not rig:
        return errors
    for name, (mode, euler, quat, location, scale) in values.items():
        bone = rig.pose.bones.get(name)
        if not bone:
            errors.append("pose bone disappeared: " + name)
            continue
        if bone.rotation_mode != mode:
            errors.append("rotation mode was not restored: " + name)
        for label, actual, expected in (("rotation_euler", bone.rotation_euler, euler),
                                        ("rotation_quaternion", bone.rotation_quaternion, quat),
                                        ("location", bone.location, location),
                                        ("scale", bone.scale, scale)):
            if any(not math.isclose(a, b, abs_tol=1e-7) for a, b in zip(actual, expected)):
                errors.append("%s was not restored: %s" % (label, name))
    return errors


def _evaluated_coords(objects, depsgraph):
    coords = {}
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            matrix = evaluated.matrix_world
            coords[obj.name] = [tuple(matrix @ vertex.co) for vertex in mesh.vertices]
        finally:
            evaluated.to_mesh_clear()
    return coords


def _motion(before, after):
    count = 0
    max_delta = 0.0
    sum_sq = 0.0
    topology_mismatch = []
    for name, points in before.items():
        other = after.get(name, [])
        if len(points) != len(other):
            topology_mismatch.append(name)
            continue
        for a, b in zip(points, other):
            delta = (Vector(a) - Vector(b)).length
            max_delta = max(max_delta, delta)
            sum_sq += delta * delta
            count += 1
    return {
        "compared_vertices": count,
        "max_world_delta": max_delta,
        "rms_world_delta": math.sqrt(sum_sq / count) if count else 0.0,
        "moved": (max_delta > 1e-6) if count else None,
        "comparison_valid": count > 0,
        "topology_mismatch_meshes": topology_mismatch,
    }


def _world_points(objects, depsgraph):
    result = []
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            result.extend(evaluated.matrix_world @ v.co for v in mesh.vertices)
        finally:
            evaluated.to_mesh_clear()
    return result


def _aim_camera(camera, objects, view, depsgraph):
    points = _world_points(objects, depsgraph)
    if not points:
        raise ValueError("Focused meshes have no evaluated vertices")
    center = sum(points, Vector()) / len(points)
    direction = VIEWS[view].normalized()
    rot = (-direction).to_track_quat("-Z", "Y")
    inverse = rot.inverted()
    projected = [inverse @ (point - center) for point in points]
    half_w = max((abs(p.x) for p in projected), default=0.5)
    half_h = max((abs(p.y) for p in projected), default=0.5)
    half_w = max(half_w, 0.01)
    half_h = max(half_h, 0.01)
    aspect = WIDTH / HEIGHT
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = 2.0 * max(half_h, half_w / aspect) * MARGIN
    distance = max((point - center).length for point in points) * 3.0 + 1.0
    camera.location = center + direction * distance
    camera.rotation_euler = rot.to_euler()
    camera.data.lens = 50.0
    return {
        "projection": "ORTHO", "view": view,
        "framing_basis": "configured neutralized source shape keys before shot morphs and pose deltas",
        "location": list(camera.location), "rotation_euler": list(camera.rotation_euler),
        "ortho_scale": camera.data.ortho_scale, "lens": camera.data.lens,
        "target_center": list(center), "distance": distance,
        "resolution": [WIDTH, HEIGHT], "margin": MARGIN,
    }


def _apply_shading(scene):
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.background_type = "WORLD"
    scene.display.shading.show_shadows = True
    scene.display.shading.show_cavity = True
    scene.display.shading.cavity_type = "WORLD"
    scene.display.shading.show_specular_highlight = True
    if scene.world:
        scene.world.color = (0.025, 0.025, 0.025)
    scene.render.resolution_x = WIDTH
    scene.render.resolution_y = HEIGHT
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0


def _safe_id(value):
    out = "".join(char if char.isalnum() or char in "-_" else "_" for char in str(value)).strip("_")
    return out[:100] or "shot"


def _preflight_shots(shots, meshes, rig, output):
    """Validate identifiers, output paths and shot inputs without mutating Blender data."""
    seen = {}
    per_shot = {}
    global_errors = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict) or not isinstance(shot.get("id"), str) or not shot["id"].strip():
            per_shot[index] = ["each shot must have a non-empty string id"]
            continue
        shot_id = shot["id"]
        safe_id = _safe_id(shot_id)
        if safe_id in seen:
            global_errors.append("shot ids %r and %r collide after filename sanitization (%r)" %
                                 (seen[safe_id], shot_id, safe_id))
        else:
            seen[safe_id] = shot_id
        image_path = os.path.join(output, safe_id + ".png")
        if os.path.exists(image_path):
            global_errors.append("refusing to overwrite existing shot image: " + image_path)

        errors = []
        focus_names = shot.get("focus_meshes", [])
        if not isinstance(focus_names, list) or not focus_names:
            errors.append("focus_meshes must be a non-empty list")
        else:
            unknown = [name for name in focus_names if not isinstance(name, str) or name not in meshes]
            if unknown:
                errors.append("focus_meshes must refer to configured render_meshes: " + ", ".join(map(str, unknown)))
        if shot.get("view") not in VIEWS:
            errors.append("unsupported view: %s" % shot.get("view"))

        shape_keys = shot.get("shape_keys", {})
        if not isinstance(shape_keys, dict):
            errors.append("shape_keys must be a channel-to-weight object")
            shape_keys = {}
        for channel, raw_weight in shape_keys.items():
            if not isinstance(channel, str):
                errors.append("shape-key channel names must be strings")
                continue
            matches = []
            for obj in meshes.values():
                keys = obj.data.shape_keys
                block = keys.key_blocks.get(channel) if keys else None
                if block:
                    matches.append((obj, block))
            if not matches:
                errors.append("shape key %r not found on any render mesh" % channel)
                continue
            try:
                weight = float(raw_weight)
                if not math.isfinite(weight) or not 0.0 <= weight <= 1.0:
                    raise ValueError()
            except (TypeError, ValueError):
                errors.append("shape-key weight must be finite and in [0, 1]: " + str(channel))
                continue
            for obj, block in matches:
                if not block.slider_min <= weight <= block.slider_max:
                    errors.append("shape-key weight %.6g is outside slider range [%.6g, %.6g] on %s/%s" %
                                  (weight, block.slider_min, block.slider_max, obj.name, block.name))

        rotations = shot.get("bone_rotations", {})
        translations = shot.get("bone_translations", {})
        if not isinstance(rotations, dict):
            errors.append("bone_rotations must be a bone-to-XYZ object")
            rotations = {}
        if not isinstance(translations, dict):
            errors.append("bone_translations must be a bone-to-XYZ object")
            translations = {}
        if (rotations or translations) and (not rig or rig.type != "ARMATURE"):
            errors.append("bone transforms requested but configured rig is missing or is not an armature")
        else:
            for label, values in (("bone rotation", rotations), ("bone translation", translations)):
                for name, vector in values.items():
                    if not rig.pose.bones.get(name):
                        errors.append("pose bone not found: %s" % name)
                        continue
                    if not isinstance(vector, (list, tuple)) or len(vector) != 3:
                        errors.append("%s must contain three XYZ values: %s" % (label, name))
                        continue
                    try:
                        if not all(math.isfinite(float(value)) for value in vector):
                            raise ValueError()
                    except (TypeError, ValueError):
                        errors.append("%s values must be finite numbers: %s" % (label, name))
        if errors:
            per_shot[index] = errors
    return global_errors, per_shot


def _run_shot(shot, meshes, rig, scene, output, applied_neutralization):
    result = {"id": shot["id"], "status": "blocked", "reasons": [], "requested": shot}
    result["applied_neutralization"] = applied_neutralization
    focus_names = shot.get("focus_meshes", [])
    if not isinstance(focus_names, list):
        result["reasons"].append("focus_meshes must be a list")
        return result
    unknown_focus = [name for name in focus_names if not isinstance(name, str) or name not in meshes]
    if unknown_focus:
        result["reasons"].append("focus_meshes must refer to configured render_meshes: " + ", ".join(unknown_focus))
        return result
    focus = [meshes[name] for name in focus_names]
    if not focus:
        result["reasons"].append("focus_meshes is empty")
        return result
    view = shot.get("view")
    if view not in VIEWS:
        result["reasons"].append("unsupported view: %s" % view)
        return result

    requested_keys = shot.get("shape_keys", {})
    if not isinstance(requested_keys, dict):
        result["reasons"].append("shape_keys must be a channel-to-weight object")
        return result
    found_keys = {}
    for channel, weight in requested_keys.items():
        matches = []
        if not isinstance(channel, str):
            result["reasons"].append("shape-key channel names must be strings")
            continue
        for obj in meshes.values():
            keys = obj.data.shape_keys
            block = keys.key_blocks.get(channel) if keys else None
            if block:
                matches.append((obj, block))
        if not matches:
            result["reasons"].append("shape key %r not found on any render mesh" % channel)
        else:
            found_keys[channel] = matches
        try:
            weight_value = float(weight)
            if not math.isfinite(weight_value) or not 0.0 <= weight_value <= 1.0:
                raise ValueError()
        except (TypeError, ValueError):
            result["reasons"].append("shape-key weight must be finite and in [0, 1]: " + str(channel))
        else:
            for obj, block in matches:
                if not block.slider_min <= weight_value <= block.slider_max:
                    result["reasons"].append("shape-key weight is outside slider range on %s/%s" %
                                              (obj.name, block.name))
    requested_bones = shot.get("bone_rotations", {})
    requested_translations = shot.get("bone_translations", {})
    found_bones = {}
    found_translations = {}
    if (requested_bones or requested_translations) and (not rig or rig.type != "ARMATURE"):
        result["reasons"].append("bone rotations requested but configured rig is missing or is not an armature")
    elif rig:
        for name, angles in requested_bones.items():
            bone = rig.pose.bones.get(name)
            if not bone:
                result["reasons"].append("pose bone not found: %s" % name)
            else:
                found_bones[name] = (bone, angles)
        for name, location in requested_translations.items():
            bone = rig.pose.bones.get(name)
            if not bone:
                result["reasons"].append("pose bone not found: %s" % name)
            else:
                found_translations[name] = (bone, location)
    if result["reasons"]:
        return result
    for name, angles in requested_bones.items():
        if not isinstance(angles, (list, tuple)) or len(angles) != 3:
            result["reasons"].append("bone rotation must contain three XYZ Euler degrees: " + name)
        else:
            try:
                if not all(math.isfinite(float(angle)) for angle in angles):
                    raise ValueError()
            except (TypeError, ValueError):
                result["reasons"].append("bone rotation contains a non-numeric angle: " + name)
    for name, location in requested_translations.items():
        if not isinstance(location, (list, tuple)) or len(location) != 3:
            result["reasons"].append("bone translation must contain three local XYZ values: " + name)
        else:
            try:
                if not all(math.isfinite(float(value)) for value in location):
                    raise ValueError()
            except (TypeError, ValueError):
                result["reasons"].append("bone translation contains a non-numeric value: " + name)
    if result["reasons"]:
        return result

    token = uuid.uuid4().hex
    camera_data = bpy.data.cameras.new("__visual_acceptance_camera_data_" + token)
    camera_obj = bpy.data.objects.new("__visual_acceptance_camera_" + token, camera_data)
    scene.collection.objects.link(camera_obj)
    prior_camera = scene.camera
    try:
        # Camera bounds use the neutralized source state, independent of shot morphs/pose.
        bpy.context.view_layer.update()
        result["camera"] = _aim_camera(camera_obj, focus, view, bpy.context.evaluated_depsgraph_get())
        scene.camera = camera_obj
        applied = {}
        for channel, weight in requested_keys.items():
            weight = float(weight)
            applied[channel] = []
            for obj, block in found_keys[channel]:
                block.value = weight
                applied[channel].append({"mesh": obj.name, "key": block.name, "weight": weight})

        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        neutral = _evaluated_coords(focus, depsgraph) if (found_bones or found_translations) else None
        applied_pose = {"rotation_deltas_degrees": {}, "translation_offsets": {},
                        "resulting_rotation_euler_degrees": {}, "resulting_local_locations": {}}
        for name, (bone, angles) in found_bones.items():
            base_euler = bone.matrix_basis.to_euler("XYZ")
            result_euler = [base_euler[index] + math.radians(float(angles[index])) for index in range(3)]
            bone.rotation_mode = "XYZ"
            bone.rotation_euler = result_euler
            applied_pose["rotation_deltas_degrees"][name] = [float(angle) for angle in angles]
            applied_pose["resulting_rotation_euler_degrees"][name] = [math.degrees(value) for value in result_euler]
        for name, (bone, location) in found_translations.items():
            resulting_location = [bone.location[index] + float(location[index]) for index in range(3)]
            bone.location = resulting_location
            applied_pose["translation_offsets"][name] = [float(value) for value in location]
            applied_pose["resulting_local_locations"][name] = resulting_location
        motion = None
        if found_bones or found_translations:
            bpy.context.view_layer.update()
            motion = _motion(neutral, _evaluated_coords(focus, bpy.context.evaluated_depsgraph_get()))

        path = os.path.join(output, _safe_id(shot["id"]) + ".png")
        if os.path.exists(path):
            raise FileExistsError("Refusing to overwrite existing shot image: " + path)
        scene.render.filepath = path
        bpy.context.view_layer.update()
        bpy.ops.render.render(write_still=True)
    finally:
        scene.camera = prior_camera
        bpy.data.objects.remove(camera_obj, do_unlink=True)
        if camera_data.users == 0:
            bpy.data.cameras.remove(camera_data)
    if not os.path.isfile(path):
        result["reasons"].append("render completed without producing PNG")
        return result
    result.update({
        "status": "rendered_evidence",
        "image": os.path.basename(path),
        "png_sha256": _sha256(path),
        "png_size_bytes": os.path.getsize(path),
        "applied_shape_keys": applied,
        "applied_pose": applied_pose,
        "pose_motion": motion,
        "visual_quality_verdict": "unverified; image requires human or agent visual review",
        "render": {
            "engine": scene.render.engine,
            "resolution": [scene.render.resolution_x, scene.render.resolution_y],
            "resolution_percentage": scene.render.resolution_percentage,
            "file_format": scene.render.image_settings.file_format,
            "color_mode": scene.render.image_settings.color_mode,
            "view_transform": scene.view_settings.view_transform,
            "look": scene.view_settings.look,
            "background_type": scene.display.shading.background_type,
            "material_color": scene.display.shading.color_type,
            "lighting": scene.display.shading.light,
            "shadows": scene.display.shading.show_shadows,
            "cavity": scene.display.shading.show_cavity,
        },
    })
    return result


def main():
    config_path, output = _args()
    if os.path.exists(output) and os.listdir(output):
        raise FileExistsError("Output directory must be empty to protect existing artifacts: " + output)
    os.makedirs(output, exist_ok=True)
    with open(config_path, "r", encoding="utf-8") as stream:
        config = json.load(stream)
    if not isinstance(config.get("render_meshes"), list) or not config["render_meshes"]:
        raise ValueError("config.render_meshes must be a non-empty list of exact object names")
    if not isinstance(config.get("shots"), list):
        raise ValueError("config.shots must be a list")
    neutralize_channels = config.get("neutralize_shape_keys", [])
    if not isinstance(neutralize_channels, list) or any(not isinstance(name, str) for name in neutralize_channels):
        raise ValueError("config.neutralize_shape_keys must be a list of channel names")
    source_path = bpy.data.filepath
    source_sha = _sha256(source_path) if source_path and os.path.isfile(source_path) else None
    scene = bpy.context.scene
    all_objects = list(bpy.data.objects)
    scene_objects = list(scene.objects)
    meshes = {}
    missing = []
    wrong_type = []
    for name in config["render_meshes"]:
        obj = bpy.data.objects.get(name)
        if obj is None:
            missing.append(name)
        elif obj.type != "MESH":
            wrong_type.append(name)
        else:
            meshes[name] = obj
    rig_name = config.get("rig")
    rig = bpy.data.objects.get(rig_name) if rig_name else None
    setup_errors = []
    if missing:
        setup_errors.append("configured render meshes not found: " + ", ".join(missing))
    if wrong_type:
        setup_errors.append("configured render objects are not meshes: " + ", ".join(wrong_type))
    if rig_name and rig is None:
        setup_errors.append("configured rig not found: " + rig_name)
    for channel in neutralize_channels:
        matches = [(obj, obj.data.shape_keys.key_blocks.get(channel))
                   for obj in meshes.values() if obj.data.shape_keys and
                   obj.data.shape_keys.key_blocks.get(channel)]
        if not matches:
            setup_errors.append("neutralize_shape_keys channel not found on any render mesh: " + channel)
        for obj, block in matches:
            if not block.slider_min <= 0.0 <= block.slider_max:
                setup_errors.append("cannot neutralize %s/%s to zero; slider range is [%.6g, %.6g]" %
                                    (obj.name, block.name, block.slider_min, block.slider_max))
    preflight_errors = {}
    if not setup_errors:
        global_preflight_errors, preflight_errors = _preflight_shots(
            config["shots"], meshes, rig, output)
        setup_errors.extend(global_preflight_errors)

    settings_state = _capture_settings(scene)
    hide_state = {obj.name: obj.hide_render for obj in all_objects}
    key_state = _key_values(list(meshes.values()))
    bone_state = _bone_snapshot(rig)
    manifest = {
        "schema_version": 1,
        "source_blend": os.path.basename(source_path) if source_path else None,
        "source_blend_path": os.path.abspath(source_path) if source_path else None,
        "source_blend_sha256": source_sha,
        "runner_script_path": os.path.abspath(__file__),
        "runner_script_sha256": _sha256(os.path.abspath(__file__)),
        "config_path": config_path,
        "config_sha256": _sha256(config_path),
        "blender_version": bpy.app.version_string,
        "config": config,
        "configured_meshes": list(config["render_meshes"]),
        "neutralize_shape_keys": neutralize_channels,
        "configured_rig": rig_name,
        "pose_input_semantics": {
            "bone_rotations": "XYZ Euler deltas added component-wise to source pose-bone matrix_basis XYZ Euler decomposition",
            "bone_translations": "local XYZ offsets added to source pose-bone location",
        },
        "shots": [],
        "setup_errors": setup_errors,
    }
    try:
        if setup_errors:
            manifest["shots"] = [{"id": shot.get("id", "<missing id>") if isinstance(shot, dict) else "<invalid>", "status": "blocked",
                                  "reasons": list(setup_errors)} for shot in config["shots"]]
        else:
            _apply_shading(scene)
            for obj in scene_objects:
                obj.hide_render = obj.name not in meshes
            for index, shot in enumerate(config["shots"]):
                if not isinstance(shot, dict) or not shot.get("id"):
                    manifest["shots"].append({"id": "<invalid>", "status": "blocked",
                                              "reasons": ["each shot must be an object with a non-empty id"]})
                    continue
                if index in preflight_errors:
                    manifest["shots"].append({"id": shot["id"], "status": "blocked",
                                              "reasons": preflight_errors[index]})
                    continue
                _restore_key_values(list(meshes.values()), key_state)
                _restore_bones(rig, bone_state)
                bpy.context.view_layer.update()
                applied_neutralization = _neutralize_shape_keys(meshes, neutralize_channels, key_state)
                # Keep all configured render meshes visible; focus is for framing and pose metrics only.
                for obj in scene_objects:
                    obj.hide_render = obj.name not in meshes
                try:
                    shot_result = _run_shot(shot, meshes, rig, scene, output, applied_neutralization)
                except Exception as exc:
                    shot_result = {"id": shot["id"], "status": "error",
                                   "reasons": ["%s: %s" % (type(exc).__name__, exc)],
                                   "applied_neutralization": applied_neutralization}
                manifest["shots"].append(shot_result)
                scene.camera = settings_state["camera"]
    finally:
        _restore_key_values(list(meshes.values()), key_state)
        _restore_bones(rig, bone_state)
        for obj in all_objects:
            if obj.name in hide_state and bpy.data.objects.get(obj.name):
                obj.hide_render = hide_state[obj.name]
        _restore_settings(scene, settings_state)
        restoration = []
        restoration.extend(_key_restore_errors(list(meshes.values()), key_state))
        restoration.extend(_bone_restore_errors(rig, bone_state))
        for name, value in hide_state.items():
            obj = bpy.data.objects.get(name)
            if obj and obj.hide_render != value:
                restoration.append("hide_render was not restored: " + name)
        current = _capture_settings(scene)
        expected = settings_state
        if current["camera"] != expected["camera"]:
            restoration.append("scene camera was not restored")
        if current["frame"] != expected["frame"] or not math.isclose(current["subframe"], expected["subframe"], abs_tol=1e-7):
            restoration.append("scene frame was not restored")
        if current["render"] != expected["render"]:
            restoration.append("render/color-management settings were not fully restored")
        if current["world_color"] != expected["world_color"]:
            restoration.append("world background color was not restored")
        if current["display_shading"] != expected["display_shading"]:
            restoration.append("display/workbench shading settings were not restored")
        manifest["restoration"] = {"status": "passed" if not restoration else "failed", "errors": restoration}
    manifest["output_directory"] = output
    manifest["source_hash_algorithm"] = "SHA-256"
    manifest["visual_verdict_policy"] = "No image is marked as a visual-quality pass automatically."
    manifest_path = os.path.join(output, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    if manifest["restoration"]["status"] != "passed":
        raise RuntimeError("Scene state restoration failed: " + "; ".join(manifest["restoration"]["errors"]))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise

"""Render an explicit pose/morph sequence as evidence, without saving the source.

Blender 5.2 usage (flags MUST precede the input file):
  blender --background --factory-startup --disable-autoexec source.blend \
    --python-exit-code 1 --python motion_character_acceptance_blender.py -- \
    --config F:/work/motion.json --output F:/work/new-motion-run

Config example (exact object/bone/channel names are required)::

  {"render_meshes": ["Body"], "rig": "Rig",
   "neutralize_shape_keys": ["Smile"], "fps": 24, "resolution": [512, 512],
   "camera": {"location": [0, -3, 1], "rotation_euler": [1.57, 0, 0],
              "ortho_scale": 2.2},
   "keyframes": [{"frame": 1},
                 {"frame": 13, "shape_keys": {"Smile": 1},
                  "bone_rotations": {"Head": [0, 0, 10]},
                  "bone_translations": {"Hand.IK.L": [0.1, 0, 0]}},
                 {"frame": 25}]}

Camera Euler XYZ is in radians. Bone rotations are XYZ degree deltas from the
source pose's XYZ decomposition; translations are local pose-location deltas.
Each keyframe describes a complete requested pose: omitted bone deltas are zero;
omitted shape channels use source values (or zero for neutralized channels).
Smoothstep interpolation is evaluated numerically for every inclusive frame.
No actions/keyframes are inserted. Existing actions/NLA/drivers are temporarily
disabled; constraints, including IK, remain active. The fixed camera is never
reframed. Configured mesh objects must be visible in the current view layer.

This is authored pose/morph evidence, NOT a physics simulation or quality pass.
The runner requires a fresh output directory on F:, records exact applied values
and hashes in manifest.json, and restores every property it changes in finally.
"""

import argparse
import bisect
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import traceback

import bpy


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(label + " must be a finite number")
    return float(value)


def integer(value, label, lower, upper):
    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        raise ValueError("%s must be an integer in [%d, %d]" % (label, lower, upper))
    return value


def vector(value, label):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(label + " must have three XYZ components")
    return [number(v, label) for v in value]


def names(value, label, required=False):
    if (not isinstance(value, list) or (required and not value)
            or any(not isinstance(v, str) or not v.strip() for v in value)
            or len(set(value)) != len(value)):
        raise ValueError(label + " must contain unique nonempty names")
    return value


def strict_object(value, label, allowed):
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ValueError(label + " must be an object; allowed fields: " + ", ".join(allowed))
    return value


def validate(config):
    """Validate all user input and references before touching scene state."""
    strict_object(config, "config", ("render_meshes", "rig", "neutralize_shape_keys",
                                    "fps", "resolution", "camera", "keyframes"))
    meshes = []
    for name in names(config.get("render_meshes"), "render_meshes", True):
        obj = bpy.context.scene.objects.get(name)
        if not obj or obj.type != "MESH":
            raise ValueError("scene mesh not found: " + name)
        if name not in bpy.context.view_layer.objects or not obj.visible_get():
            raise ValueError("mesh must be visible in current view layer: " + name)
        meshes.append(obj)
    rig_name = config.get("rig")
    if rig_name is not None and (not isinstance(rig_name, str) or not rig_name):
        raise ValueError("rig must be an exact armature name")
    rig = bpy.context.scene.objects.get(rig_name) if rig_name else None
    if rig_name and (not rig or rig.type != "ARMATURE"):
        raise ValueError("armature not found: " + rig_name)
    neutral = names(config.get("neutralize_shape_keys", []), "neutralize_shape_keys")
    integer(config.get("fps"), "fps", 1, 240)
    resolution = config.get("resolution")
    if not isinstance(resolution, list) or len(resolution) != 2:
        raise ValueError("resolution must be [width, height]")
    for v in resolution:
        integer(v, "resolution", 16, 8192)
    camera = strict_object(config.get("camera"), "camera",
                           ("location", "rotation_euler", "ortho_scale", "clip_start", "clip_end"))
    vector(camera.get("location"), "camera.location")
    vector(camera.get("rotation_euler"), "camera.rotation_euler")
    if number(camera.get("ortho_scale"), "camera.ortho_scale") <= 0:
        raise ValueError("camera.ortho_scale must be positive")
    near = number(camera.get("clip_start", 0.01), "camera.clip_start")
    far = number(camera.get("clip_end", 1000), "camera.clip_end")
    if not 0 < near < far:
        raise ValueError("camera clipping requires 0 < clip_start < clip_end")
    frames = config.get("keyframes")
    if not isinstance(frames, list) or len(frames) < 2:
        raise ValueError("keyframes needs at least two explicit frames")
    previous = -1
    channels = set(neutral)
    for pose in frames:
        strict_object(pose, "keyframe", ("frame", "shape_keys", "bone_rotations", "bone_translations"))
        current = integer(pose.get("frame"), "frame", 0, 1048574)
        if current <= previous:
            raise ValueError("keyframes must be strictly increasing; duplicate frames forbidden")
        previous = current
        for field in ("shape_keys", "bone_rotations", "bone_translations"):
            mapping = pose.get(field, {})
            if not isinstance(mapping, dict) or any(not isinstance(k, str) or not k for k in mapping):
                raise ValueError(field + " must map exact names to values")
            for name, value in mapping.items():
                if field == "shape_keys":
                    number(value, "shape_keys." + name)
                    channels.add(name)
                else:
                    vector(value, field + "." + name)
                    if not rig or not rig.pose.bones.get(name):
                        raise ValueError("pose bone not found: " + name)
    matches = {}
    for channel in sorted(channels):
        matches[channel] = [(obj, obj.data.shape_keys.key_blocks[channel]) for obj in meshes
                            if obj.data.shape_keys and channel in obj.data.shape_keys.key_blocks]
        if not matches[channel]:
            raise ValueError("shape key not found on render meshes: " + channel)
        for obj, block in matches[channel]:
            values = [p.get("shape_keys", {}).get(channel, 0.0 if channel in neutral else block.value)
                      for p in frames]
            if channel in neutral:
                values.append(0.0)
            if any(not block.slider_min <= v <= block.slider_max for v in values):
                raise ValueError("shape-key weight outside slider range: " + obj.name + "/" + channel)
    return meshes, rig, matches


def interpolate(config, frame):
    poses = config["keyframes"]
    points = [p["frame"] for p in poses]
    index = max(0, min(bisect.bisect_right(points, frame) - 1, len(poses) - 2))
    left, right = poses[index:index + 2]
    t = (frame - left["frame"]) / (right["frame"] - left["frame"])
    return left, right, t * t * (3.0 - 2.0 * t)


def blend(left, right, t):
    return left + (right - left) * t


class Changes:
    """Transaction for RNA properties; attempt every rollback even after failure."""

    def __init__(self):
        self.items = []

    def set(self, owner, name, value):
        old = getattr(owner, name)
        if isinstance(old, bpy.types.ID):
            pass  # ID.copy() creates a different datablock, not a snapshot.
        elif hasattr(old, "copy"):
            old = old.copy()
        elif isinstance(old, bpy.types.bpy_prop_array):
            old = tuple(old)
        self.items.append((owner, name, old))
        setattr(owner, name, value)

    def restore(self):
        errors = []
        for owner, name, old in reversed(self.items):
            try:
                setattr(owner, name, old)
                actual = getattr(owner, name)
                if isinstance(old, (float, int, bool, str)):
                    equal = actual == old or (isinstance(old, float) and math.isclose(actual, old, abs_tol=1e-6))
                elif hasattr(old, "__iter__") and not isinstance(old, bpy.types.ID):
                    equal = all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(actual, old))
                else:
                    equal = actual == old
                if not equal:
                    errors.append(name + ": restored value mismatch")
            except Exception as exc:
                errors.append(name + ": " + str(exc))
        return errors


def render_sequence(config, output, manifest):
    meshes, rig, matches = validate(config)
    scene = bpy.context.scene
    change = Changes()
    camera_data = camera = None
    source_frame, source_subframe = scene.frame_current, scene.frame_subframe
    source_camera = scene.camera
    manifest["restoration"] = {"status": "pending", "errors": []}
    # Preserve complete poses and all shape values, including driven channels.
    bones = {bone.name: (bone, bone.matrix_basis.to_euler("XYZ").copy(), bone.location.copy())
             for bone in rig.pose.bones} if rig else {}
    keys = [(obj, block, block.value) for obj in meshes if obj.data.shape_keys
            for block in obj.data.shape_keys.key_blocks]
    base_weights = {(obj.name, block.name): value for obj, block, value in keys}
    try:
        frozen = []
        for datablock in bpy.data.all_ids:
            anim = getattr(datablock, "animation_data", None)
            if not anim:
                continue
            if anim.action:
                # Restore slot after action (reverse transaction order).
                slot = anim.action_slot
                if slot:
                    change.set(anim, "action_slot", slot)
                change.set(anim, "action", None)
            change.set(anim, "use_nla", False)
            for driver in anim.drivers:
                change.set(driver, "mute", True)
            frozen.append(datablock.name_full)
        manifest["temporarily_disabled_animation_ids"] = frozen
        for obj, block, value in keys:
            change.set(block, "value", value)
        for bone, euler, location in bones.values():
            for name in ("rotation_euler", "rotation_quaternion", "rotation_axis_angle", "location", "scale"):
                value = getattr(bone, name)
                change.set(bone, name, value.copy() if hasattr(value, "copy") else tuple(value))
            change.set(bone, "rotation_mode", bone.rotation_mode)
        for obj in scene.objects:
            if obj.type in {"MESH", "CURVE", "SURFACE", "META", "FONT", "VOLUME", "POINTCLOUD", "GREASEPENCIL"}:
                change.set(obj, "hide_render", obj not in meshes)
        for owner, settings in (
            (scene.render, {"engine": "BLENDER_WORKBENCH", "resolution_x": config["resolution"][0],
                            "resolution_y": config["resolution"][1], "resolution_percentage": 100,
                            "fps": config["fps"], "fps_base": 1.0, "film_transparent": False,
                            "use_file_extension": True, "use_compositing": False, "use_sequencer": False,
                            "use_border": False, "use_crop_to_border": False}),
            (scene.render.image_settings, {"file_format": "PNG", "color_mode": "RGBA", "color_depth": "8"}),
            (scene.view_settings, {"view_transform": "Standard", "look": "None", "exposure": 0.0, "gamma": 1.0}),
            (scene.display.shading, {"light": "STUDIO", "color_type": "MATERIAL", "background_type": "VIEWPORT",
                                     "background_color": (0.12, 0.12, 0.12), "show_shadows": True,
                                     "show_cavity": True, "cavity_type": "BOTH", "show_specular_highlight": True}),
        ):
            for name, value in settings.items():
                change.set(owner, name, value)
        change.set(scene.render, "filepath", scene.render.filepath)
        camera_data = bpy.data.cameras.new("__motion_acceptance_camera")
        camera = bpy.data.objects.new("__motion_acceptance_camera", camera_data)
        scene.collection.objects.link(camera)
        camera_data.type = "ORTHO"
        camera_data.ortho_scale = config["camera"]["ortho_scale"]
        camera_data.clip_start = config["camera"].get("clip_start", 0.01)
        camera_data.clip_end = config["camera"].get("clip_end", 1000.0)
        camera.rotation_mode = "XYZ"
        camera.location = config["camera"]["location"]
        camera.rotation_euler = config["camera"]["rotation_euler"]
        change.set(scene, "camera", camera)
        start, end = config["keyframes"][0]["frame"], config["keyframes"][-1]["frame"]
        manifest["expected_frame_count"] = end - start + 1
        manifest["camera"] = config["camera"]
        for frame in range(start, end + 1):
            scene.frame_set(frame)
            # Bound timeline markers can switch scene.camera during frame_set.
            scene.camera = camera
            left, right, t = interpolate(config, frame)
            applied_keys = []
            for channel, blocks in matches.items():
                for obj, block in blocks:
                    default = 0.0 if channel in config.get("neutralize_shape_keys", []) else base_weights[(obj.name, channel)]
                    value = blend(left.get("shape_keys", {}).get(channel, default),
                                  right.get("shape_keys", {}).get(channel, default), t)
                    block.value = value
                    applied_keys.append({"mesh": obj.name, "channel": channel, "weight": block.value})
            pose_values = {"bone_rotations": {}, "bone_translations": {}}
            for field in pose_values:
                for name in sorted(set(left.get(field, {})) | set(right.get(field, {}))):
                    a, b = left.get(field, {}).get(name, [0, 0, 0]), right.get(field, {}).get(name, [0, 0, 0])
                    pose_values[field][name] = [blend(a[i], b[i], t) for i in range(3)]
            # Reset every controlled channel each frame, preventing accumulated deltas.
            controlled_rotations = {n for p in config["keyframes"] for n in p.get("bone_rotations", {})}
            controlled_translations = {n for p in config["keyframes"] for n in p.get("bone_translations", {})}
            actual_bones = {}
            for name in controlled_rotations | controlled_translations:
                bone, euler, location = bones[name]
                rotation = pose_values["bone_rotations"].get(name, [0, 0, 0])
                translation = pose_values["bone_translations"].get(name, [0, 0, 0])
                if name in controlled_rotations:
                    bone.rotation_mode = "XYZ"
                    bone.rotation_euler = [euler[i] + math.radians(rotation[i]) for i in range(3)]
                if name in controlled_translations:
                    bone.location = [location[i] + translation[i] for i in range(3)]
                actual_bones[name] = {"location": list(bone.location), "rotation_mode": bone.rotation_mode,
                                      "rotation_euler": list(bone.rotation_euler)}
            bpy.context.view_layer.update()
            image = output / ("frame_%06d.png" % frame)
            if image.exists():
                raise FileExistsError("refusing to overwrite " + str(image))
            scene.render.filepath = str(image)
            bpy.ops.render.render(write_still=True)
            if not image.is_file():
                raise RuntimeError("render returned without image: " + str(image))
            manifest["frames"].append({"frame": frame, "time_seconds": (frame - start) / config["fps"],
                                       "image": image.name, "sha256": sha256(image),
                                       "applied_shape_keys": applied_keys, "applied_deltas": pose_values,
                                       "resulting_bone_channels": actual_bones,
                                       "camera_matrix_world": [list(row) for row in camera.matrix_world]})
    finally:
        errors = change.restore()
        try:
            scene.frame_set(source_frame, subframe=source_subframe)
            # Restoring the frame can also select a marker camera. Preserve the
            # exact source camera, including an explicit override of its marker.
            scene.camera = source_camera
        except Exception as exc:
            errors.append("frame restore: " + str(exc))
        try:
            if camera:
                bpy.data.objects.remove(camera, do_unlink=True)
            if camera_data and camera_data.users == 0:
                bpy.data.cameras.remove(camera_data)
            bpy.context.view_layer.update()
        except Exception as exc:
            errors.append("temporary camera cleanup: " + str(exc))
        manifest["restoration"] = {"status": "failed" if errors else "restored", "errors": errors}
        if errors:
            raise RuntimeError("restoration failed: " + "; ".join(errors))


def main():
    before_separator = sys.argv[:sys.argv.index("--")] if "--" in sys.argv else sys.argv
    if "--disable-autoexec" not in before_separator or "--factory-startup" not in before_separator or not bpy.app.background:
        raise ValueError("requires --background --factory-startup --disable-autoexec before source.blend")
    if bpy.context.preferences.filepaths.use_scripts_auto_execute:
        raise ValueError("automatic script execution must be disabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    source = Path(bpy.data.filepath).resolve()
    config_path = Path(args.config).resolve()
    output = Path(args.output).resolve()
    if not bpy.data.filepath or not source.is_file():
        raise ValueError("requires an existing source .blend")
    if output.drive.upper() != "F:":
        raise ValueError("output must be on F:")
    if output == source.parent or source.is_relative_to(output) or config_path.is_relative_to(output):
        raise ValueError("output must be separate from source/config")
    if output.exists():
        raise FileExistsError("output directory must be fresh: " + str(output))
    def finite_json_number(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non-finite JSON number: " + token)
        return value

    with config_path.open(encoding="utf-8") as stream:
        config = json.load(stream, parse_float=finite_json_number, parse_constant=finite_json_number)
    manifest = {"schema_version": 1, "status": "running", "frames": [],
                "source": {"path": str(source), "sha256": sha256(source)},
                "config": {"path": str(config_path), "sha256": sha256(config_path), "exact_inputs": config},
                "script": {"path": str(Path(__file__).resolve()), "sha256": sha256(__file__)},
                "blender_version": bpy.app.version_string, "command": sys.argv,
                "interpolation": "smoothstep; complete anchor poses; inclusive frame range",
                "render_engine": "BLENDER_WORKBENCH", "view_transform": "Standard",
                "physics_verdict": "unverified; authored pose/morph motion is not physics evidence",
                "visual_quality_verdict": "unverified; inspect rendered sequence",
                "source_saved": False, "restoration": {"status": "not_needed", "errors": []}}
    output.mkdir(parents=True, exist_ok=False)
    failure = None
    try:
        render_sequence(config, output, manifest)
        manifest["status"] = "rendered_evidence"
    except Exception:
        manifest["status"] = "failed"
        manifest["error"] = traceback.format_exc()
        failure = sys.exc_info()
    finally:
        manifest["frame_count"] = len(manifest["frames"])
        manifest["source_hash_unchanged"] = sha256(source) == manifest["source"]["sha256"]
        if not manifest["source_hash_unchanged"]:
            manifest["status"] = "failed"
        with (output / "manifest.json").open("x", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2, ensure_ascii=False, allow_nan=False)
        print("MOTION_ACCEPTANCE_RESULT " + json.dumps({"status": manifest["status"],
              "frame_count": manifest["frame_count"], "manifest": str(output / "manifest.json")}))
    if failure:
        raise failure[1].with_traceback(failure[2])
    if manifest["status"] == "failed":
        raise RuntimeError("source hash changed during render; inspect manifest")


if __name__ == "__main__":
    main()

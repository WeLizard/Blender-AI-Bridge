"""Isolated Blender smoke: run with --background --factory-startup --disable-autoexec.

Writes only to a fresh temporary directory below F:/Projects/BlenderWork/.tmp.
It creates its own tiny blend, never opens a production character.
"""

import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile

import bpy


root = Path(__file__).resolve().parents[1]
script = root / "scripts" / "motion_character_acceptance_blender.py"
spec = importlib.util.spec_from_file_location("motion_acceptance", script)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
work = Path(tempfile.mkdtemp(prefix="motion-smoke-", dir="F:/Projects/BlenderWork/.tmp"))
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
bpy.ops.mesh.primitive_cube_add()
mesh = bpy.context.object
mesh.name = "SmokeBody"
mesh.shape_key_add(name="Basis")
smile = mesh.shape_key_add(name="Smile")
smile.data[0].co.z += 0.25
smile.value = 0.2
smile.keyframe_insert("value", frame=1)
smile.value = 0.4
smile.keyframe_insert("value", frame=3)
bpy.ops.object.armature_add()
rig = bpy.context.object
rig.name = "SmokeRig"
bone = rig.pose.bones[0]
bone.rotation_mode = "QUATERNION"
bone.rotation_quaternion = (0.98, 0.1, 0.0, 0.0)
bone.keyframe_insert("rotation_quaternion", frame=1)
scene = bpy.context.scene
source_camera_data = bpy.data.cameras.new("SmokeSourceCamera")
source_camera = bpy.data.objects.new("SmokeSourceCamera", source_camera_data)
scene.collection.objects.link(source_camera)
marker_camera_data = bpy.data.cameras.new("SmokeMarkerCamera")
marker_camera = bpy.data.objects.new("SmokeMarkerCamera", marker_camera_data)
scene.collection.objects.link(marker_camera)
marker_camera.location = (20, 20, 20)
marker = scene.timeline_markers.new("Switch camera", frame=2)
marker.camera = marker_camera
scene.camera = source_camera
scene.render.use_border = True
scene.render.use_crop_to_border = True
scene.render.border_min_x = scene.render.border_min_y = 0.25
scene.render.border_max_x = scene.render.border_max_y = 0.75
bpy.context.scene.frame_set(1)
# Override the marker-selected camera explicitly; rollback must preserve even
# this deliberate source override after it restores the frame.
scene.camera = source_camera
source = work / "smoke.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(source))
config = {"render_meshes": [mesh.name], "rig": rig.name, "neutralize_shape_keys": ["Smile"],
          "fps": 24, "resolution": [32, 32],
          "camera": {"location": [0, -6, 0], "rotation_euler": [1.57079632679, 0, 0], "ortho_scale": 4},
          "keyframes": [{"frame": 1}, {"frame": 3, "shape_keys": {"Smile": 1},
                         "bone_rotations": {bone.name: [0, 0, 10]},
                         "bone_translations": {bone.name: [0.1, 0, 0]}}]}
for bad in (float("nan"), float("inf"), True, "1"):
    try:
        runner.number(bad, "test")
    except ValueError:
        pass
    else:
        raise AssertionError("accepted invalid numeric input")
duplicate = dict(config, keyframes=[{"frame": 1}, {"frame": 1}])
try:
    runner.validate(duplicate)
except ValueError:
    pass
else:
    raise AssertionError("accepted duplicate frame")
config_path = work / "config.json"
config_path.write_text(json.dumps(config), encoding="utf-8")
output = work / "frames"
old_mode = bone.rotation_mode
old_quaternion = list(bone.rotation_quaternion)
old_weight = smile.value
old_action = rig.animation_data.action
old_slot = rig.animation_data.action_slot
render_observations = []


def inspect_render(render_scene, *args):
    assert render_scene.camera.name.startswith("__motion_acceptance_camera"), render_scene.camera.name
    assert not render_scene.render.use_border
    assert not render_scene.render.use_crop_to_border
    render_observations.append((render_scene.frame_current, render_scene.camera.name))


bpy.app.handlers.render_pre.append(inspect_render)
sys.argv = [sys.argv[0], "--background", "--factory-startup", "--disable-autoexec", "--",
            "--config", str(config_path), "--output", str(output)]
runner.main()
bpy.app.handlers.render_pre.remove(inspect_render)
manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
assert manifest["status"] == "rendered_evidence", manifest
assert manifest["frame_count"] == 3
assert manifest["restoration"]["status"] == "restored"
assert manifest["source_hash_unchanged"]
weights = [f["applied_shape_keys"][0]["weight"] for f in manifest["frames"]]
assert weights == [0.0, 0.5, 1.0], weights
matrices = [f["camera_matrix_world"] for f in manifest["frames"]]
assert matrices[0] == matrices[1] == matrices[2]
assert len(render_observations) == 3, render_observations
assert len({name for frame, name in render_observations}) == 1, render_observations
for frame in manifest["frames"]:
    image = (output / frame["image"]).read_bytes()
    assert struct.unpack(">II", image[16:24]) == (32, 32), "render border cropped the image"
assert scene.camera == source_camera
assert scene.render.use_border and scene.render.use_crop_to_border
assert bone.rotation_mode == old_mode
assert list(bone.rotation_quaternion) == old_quaternion
assert abs(smile.value - old_weight) < 1e-6
assert rig.animation_data.action == old_action
assert rig.animation_data.action_slot == old_slot
try:
    runner.main()
except FileExistsError:
    pass
else:
    raise AssertionError("accepted output collision")
failure_output = work / "failure-frames"
failure_output.mkdir()
failure_manifest = {"frames": []}
original_blend = runner.blend


def fail_interpolation(*args):
    raise RuntimeError("injected failure after scene setup")


runner.blend = fail_interpolation
try:
    runner.render_sequence(config, failure_output, failure_manifest)
except RuntimeError as exc:
    assert "injected failure" in str(exc), exc
else:
    raise AssertionError("injected failure did not propagate")
finally:
    runner.blend = original_blend
assert failure_manifest["restoration"]["status"] == "restored", failure_manifest
assert bone.rotation_mode == old_mode
assert list(bone.rotation_quaternion) == old_quaternion
assert rig.animation_data.action == old_action
assert rig.animation_data.action_slot == old_slot
assert abs(smile.value - old_weight) < 1e-6
assert not [obj for obj in bpy.data.objects if obj.name.startswith("__motion_acceptance")]
assert scene.camera == source_camera
assert scene.render.use_border and scene.render.use_crop_to_border
print("MOTION_SMOKE_PASS " + str(output))

"""Factory-only native acceptance for typed child slot operations."""

import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))
from blender_ai_bridge.tools import slot_operations as op, slots


def mesh(name, vertices, faces):
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    ob = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(ob)
    return ob


class Typed(unittest.TestCase):
    def setUp(self):
        slots.CHILD = {"test": True}
        for ob in list(bpy.data.objects):
            bpy.data.objects.remove(ob, do_unlink=True)
        self.plane = mesh(
            "Surface", [(-5, -5, 0), (5, -5, 0), (5, 5, 0), (-5, 5, 0)], [(0, 1, 2, 3)]
        )
        self.source = mesh("Source", [(0, 0, 1), (1, 0, 1), (0, 1, 1)], [(0, 1, 2)])

    def run_op(self, name, **p):
        result = op.execute(name, p)
        json.dumps(result, allow_nan=False)
        return result

    def pose_rig(self):
        bpy.ops.object.armature_add()
        rig = bpy.context.object
        bone = rig.pose.bones[0]
        bone.name = 'Leg"\\Left'
        bone.rotation_mode = "QUATERNION"
        return rig, bone

    def pose(self, rig, bone, **channels):
        return self.run_op(
            "set_pose", object_name=rig.name, space="LOCAL", mode="ABSOLUTE",
            bones=[{"name": bone.name, **channels}],
        )

    def test_pose_unrelated_constraint_driver_does_not_block_quaternion(self):
        rig, bone = self.pose_rig()
        constraint = bone.constraints.new("COPY_LOCATION")
        constraint.mute = True
        driver = constraint.driver_add("influence")
        driver.driver.expression = "0.5"
        self.pose(rig, bone, rotation_quaternion=[0.5, 0.5, 0.5, 0.5])
        self.assertEqual(list(bone.rotation_quaternion), [0.5] * 4)
        self.assertEqual(len(rig.animation_data.drivers), 1)
        self.assertTrue(constraint.mute)

    def test_pose_target_driver_blocks_whole_batch_but_unrelated_property_is_allowed(self):
        rig, bone = self.pose_rig()
        driver = bone.driver_add("rotation_quaternion", 2)
        driver.driver.expression = "0.25"
        driver.mute = True
        self.pose(rig, bone, location=[1, 2, 3])
        self.assertEqual(list(bone.location), [1, 2, 3])
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, location=[9, 9, 9], rotation_quaternion=[1, 0, 0, 0])
        self.assertEqual(list(bone.location), [1, 2, 3])

    def test_shape_unrelated_key_driver_and_action_do_not_block_requested_key(self):
        self.source.shape_key_add(name="Basis")
        driven = self.source.shape_key_add(name="Driven")
        requested = self.source.shape_key_add(name='Smile"\\Left')
        driven.driver_add("value").driver.expression = "0.25"
        driven.keyframe_insert(data_path="value", frame=1)
        self.run_op("set_shape_keys", object_name="Source", values={requested.name: 0.75})
        self.assertAlmostEqual(requested.value, 0.75)
        self.assertEqual(len(self.source.data.shape_keys.animation_data.drivers), 1)
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.run_op("set_shape_keys", object_name="Source", values={requested.name: 0.5, driven.name: 0.5})
        self.assertAlmostEqual(requested.value, 0.75)

    def test_pose_unrelated_action_and_nla_allow_location_but_target_refuses(self):
        rig, bone = self.pose_rig()
        bone.keyframe_insert(data_path="scale", index=1, frame=1)
        action = rig.animation_data.action
        slot = rig.animation_data.action_slot
        self.pose(rig, bone, location=[1, 2, 3])
        bone.keyframe_insert(data_path="location", index=2, frame=1)
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, location=[9, 9, 9])
        rig.animation_data.action = None
        track = rig.animation_data.nla_tracks.new()
        strip = track.strips.new("Typed NLA", 1, action)
        strip.action_slot = slot
        track.mute = True
        strip.influence = 0
        self.pose(rig, bone, rotation_quaternion=[0.5, 0.5, 0.5, 0.5])
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, location=[9, 9, 9])

    def test_pose_rotation_conversion_refuses_driven_previous_representation(self):
        rig, bone = self.pose_rig()
        bone.rotation_mode = "XYZ"
        bone.driver_add("rotation_euler", 0).driver.expression = "0.25"
        before = (bone.rotation_mode, list(bone.rotation_quaternion))
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, rotation_quaternion=[0.5, 0.5, 0.5, 0.5])
        self.assertEqual((bone.rotation_mode, list(bone.rotation_quaternion)), before)
        self.pose(rig, bone, location=[1, 2, 3])
        self.assertEqual(list(bone.location), [1, 2, 3])

    def test_location_rollback_does_not_write_unrequested_rotation_or_scale(self):
        from unittest.mock import patch

        rig, bone = self.pose_rig()
        bone.driver_add("rotation_quaternion", 0).driver.expression = "1.0"
        writes = []

        class BoneProxy:
            def __getattr__(self, name):
                return getattr(bone, name)

            def __setattr__(self, name, value):
                writes.append(name)
                setattr(bone, name, value)

        rig_proxy = types.SimpleNamespace(
            name=rig.name, is_editable=True, animation_data=rig.animation_data,
            pose=types.SimpleNamespace(bones={bone.name: BoneProxy()}),
        )
        updates = []

        def update():
            updates.append(True)
            if len(updates) == 1:
                raise RuntimeError("injected location update failure")
            bpy.context.view_layer.update()

        bpy_proxy = types.SimpleNamespace(context=types.SimpleNamespace(
            view_layer=types.SimpleNamespace(update=update),
        ))
        before = list(bone.location)
        with patch.object(op, "_object", return_value=rig_proxy), patch.object(op, "bpy", bpy_proxy):
            with self.assertRaisesRegex(RuntimeError, "injected location"):
                self.pose(rig, bone, location=[9, 8, 7])
        self.assertEqual(list(bone.location), before)
        self.assertEqual(writes, ["location", "location"])

    def test_layered_action_only_assigned_slot_owns_requested_channels(self):
        rig, bone = self.pose_rig()
        bone.keyframe_insert(data_path="scale", index=0, frame=1)
        action = rig.animation_data.action
        assigned = rig.animation_data.action_slot
        bpy.ops.object.armature_add()
        other = bpy.context.object
        other_bone = other.pose.bones[0]
        other_bone.name = bone.name
        foreign_slot = action.slots.new(id_type="OBJECT", name="Other")
        other.animation_data_create().action = action
        other.animation_data.action_slot = foreign_slot
        other_bone.keyframe_insert(data_path="location", index=1, frame=1)
        self.assertNotEqual(assigned.handle, foreign_slot.handle)
        self.pose(rig, bone, location=[1, 2, 3])
        self.assertEqual(list(bone.location), [1, 2, 3])
        rig.animation_data.action_slot = foreign_slot
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, location=[9, 9, 9])
        self.assertEqual(list(bone.location), [1, 2, 3])

    def test_ambiguous_animation_metadata_and_nested_meta_fail_closed(self):
        rig, bone = self.pose_rig()
        path = bone.path_from_id("location")
        animation = types.SimpleNamespace(
            use_tweak_mode=False, drivers=[], action=None, nla_tracks=[],
        )
        block = types.SimpleNamespace(animation_data=animation)
        for index in (-1, 3, "0", None, True):
            animation.drivers = [types.SimpleNamespace(data_path=path, array_index=index)]
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
                op._animation_conflict(block, {path: {0, 1, 2}})
        animation.drivers = []
        animation.use_tweak_mode = True
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            op._animation_conflict(block, {path: {0, 1, 2}})
        animation.use_tweak_mode = False
        bone.keyframe_insert(data_path="location", index=0, frame=1)
        action = rig.animation_data.action
        assigned = rig.animation_data.action_slot
        clip = types.SimpleNamespace(type="CLIP", action=action, action_slot=assigned, action_slot_handle=assigned.handle)
        meta = types.SimpleNamespace(type="META", strips=[clip])
        animation.nla_tracks = [types.SimpleNamespace(strips=[meta])]
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            op._animation_conflict(block, {path: {0, 1, 2}})
        clip.action_slot = None
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            op._animation_conflict(block, {bone.path_from_id("scale"): {0, 1, 2}})

    def test_shape_update_failure_restores_every_requested_value(self):
        from unittest.mock import patch

        self.source.shape_key_add(name="Basis")
        first = self.source.shape_key_add(name="First")
        second = self.source.shape_key_add(name="Second")
        first.value, second.value = 0.2, 0.3
        before = (first.value, second.value)
        updates = []

        def update():
            updates.append(True)
            if len(updates) == 1:
                raise RuntimeError("injected shape update failure")
            bpy.context.view_layer.update()

        proxy = types.SimpleNamespace(context=types.SimpleNamespace(
            scene=bpy.context.scene, view_layer=types.SimpleNamespace(update=update),
        ))
        with patch.object(op, "bpy", proxy), self.assertRaisesRegex(RuntimeError, "injected shape"):
            self.run_op("set_shape_keys", object_name="Source", values={"First": 0.8, "Second": 0.9})
        self.assertEqual((first.value, second.value), before)

    def test_rotation_mode_driver_and_active_constraints_still_refuse_pose(self):
        rig, bone = self.pose_rig()
        bone.driver_add("rotation_mode").driver.expression = "0"
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, rotation_quaternion=[0.5, 0.5, 0.5, 0.5])
        bone.driver_remove("rotation_mode")
        bone.constraints.new("COPY_LOCATION")
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.pose(rig, bone, location=[1, 2, 3])

    def test_child_and_invalid_atomic(self):
        slots.CHILD = None
        with self.assertRaisesRegex(ValueError, "SLOT_REQUIRED"):
            self.run_op(
                "set_visibility", objects=[{"name": "Source", "hide_render": True}]
            )
        self.assertFalse(self.source.hide_render)
        slots.CHILD = {"test": True}
        for items in (
            [
                {"name": "Source", "hide_render": True},
                {"name": "Missing", "hide_render": True},
            ],
            [
                {"name": "Source", "hide_render": True},
                {"name": "Surface", "hide_in_view_layer": 1},
            ],
        ):
            with self.assertRaises(ValueError):
                self.run_op("set_visibility", objects=items)
            self.assertFalse(self.source.hide_render)
        result = self.run_op(
            "set_visibility", objects=[{"name": "Source", "hide_in_view_layer": True}]
        )
        self.assertTrue(self.source.hide_get())
        self.assertFalse(self.source.hide_viewport)
        self.assertTrue(result["objects"][0]["in_view_layer"])
        self.run_op(
            "set_visibility", objects=[{"name": "Source", "hide_in_view_layer": False}]
        )
        for p in (
            {
                "mode": "ray_profile",
                "object_name": "Surface",
                "points": [[0, 0, 1]],
                "direction": [0, 0, 0],
                "max_distance": 2,
            },
            {"mode": "bbox", "object_name": "Source", "threshold": 1},
            {
                "mode": "vertex_surface",
                "source": "Source",
                "target": "Surface",
                "sample_count": 4097,
                "threshold": 1,
            },
            {"mode": "bbox", "object_name": "Source", "extra": 1},
            {
                "mode": "ray_profile",
                "object_name": "Surface",
                "points": [[0, 0, float("nan")]],
                "direction": [0, 0, -1],
                "max_distance": 2,
            },
        ):
            with self.assertRaises(ValueError):
                self.run_op("measure", **p)

    def test_pose_failure_restores_euler_and_axis_angle_channels(self):
        from unittest.mock import patch

        bpy.ops.object.armature_add()
        rig = bpy.context.object
        bone = rig.pose.bones[0]
        for mode in ("XYZ", "AXIS_ANGLE"):
            bone.rotation_mode = mode
            bone.rotation_euler = (0.4, 0.5, 0.6)
            bone.rotation_axis_angle = (0.7, 0, 0, 1)
            bone.location = (1, 2, 3)
            bone.scale = (1.2, 0.8, 1.1)
            bpy.context.view_layer.update()
            before = (
                list(bone.location),
                bone.rotation_mode,
                list(bone.rotation_euler),
                list(bone.rotation_axis_angle),
                list(bone.rotation_quaternion),
                list(bone.scale),
            )
            calls = []

            def update():
                calls.append(True)
                if len(calls) == 1:
                    raise RuntimeError("injected pose update failure")
                bpy.context.view_layer.update()

            proxy = types.SimpleNamespace(
                context=types.SimpleNamespace(
                    scene=bpy.context.scene,
                    view_layer=types.SimpleNamespace(update=update),
                )
            )
            with patch.object(op, "bpy", proxy), self.assertRaisesRegex(
                RuntimeError, "injected"
            ):
                self.run_op(
                    "set_pose",
                    object_name=rig.name,
                    space="LOCAL",
                    mode="ABSOLUTE",
                    bones=[
                        {
                            "name": bone.name,
                            "location": [9, 8, 7],
                            "rotation_quaternion": [0.5, 0.5, 0.5, 0.5],
                        }
                    ],
                )
            after = (
                list(bone.location),
                bone.rotation_mode,
                list(bone.rotation_euler),
                list(bone.rotation_axis_angle),
                list(bone.rotation_quaternion),
                list(bone.scale),
            )
            self.assertEqual(before, after)

    def test_world_evaluated_distances_and_rays(self):
        # Shape-key, then solidify modifier, then nonuniform world transform.
        self.plane.shape_key_add(name="Basis")
        key = self.plane.shape_key_add(name="Raise")
        for v in key.data:
            v.co.z = 1
        self.plane.modifiers.new("Thickness", "SOLIDIFY").thickness = 0.2
        self.plane.scale = (2, 3, 2)
        self.plane.location.z = 1
        self.run_op("set_shape_keys", object_name="Surface", values={"Raise": 1})
        bounds = self.run_op("measure", mode="bbox", object_name="Surface")
        self.assertAlmostEqual(bounds["max"][2], 3, places=5)
        self.assertAlmostEqual(bounds["min"][2], 2.6, places=5)
        self.assertEqual(bounds["evaluated_vertices"], 8)
        self.source.location.z = 3
        result = self.run_op(
            "measure",
            mode="vertex_surface",
            source="Source",
            target="Surface",
            sample_count=3,
            threshold=1.1,
        )
        self.assertAlmostEqual(result["min"], 1, places=5)
        self.assertAlmostEqual(result["median"], 1, places=5)
        self.assertEqual(result["fraction_below_threshold"], 1)
        self.assertEqual(
            result,
            self.run_op(
                "measure",
                mode="vertex_surface",
                source="Source",
                target="Surface",
                sample_count=3,
                threshold=1.1,
            ),
        )
        ray = self.run_op(
            "measure",
            mode="ray_profile",
            object_name="Surface",
            points=[[0, 0, 10], [50, 50, 10]],
            direction=[0, 0, -2],
            max_distance=20,
        )
        self.assertAlmostEqual(ray["samples"][0]["distance"], 7, places=5)
        self.assertIsNone(ray["samples"][1]["distance"])
        grid = self.run_op(
            "measure",
            mode="ray_profile",
            object_name="Surface",
            grid={
                "origin": [0, 0, 10],
                "u": [1, 0, 0],
                "v": [0, 1, 0],
                "steps_u": 2,
                "steps_v": 2,
            },
            direction=[0, 0, -1],
            max_distance=20,
        )
        self.assertEqual(grid["sample_count"], 4)
        with self.assertRaises(ValueError):
            self.run_op(
                "set_shape_keys",
                object_name="Surface",
                values={"Raise": 0, "Missing": 1},
            )
        self.assertEqual(key.value, 1)
        with self.assertRaises(ValueError):
            self.run_op(
                "set_shape_keys", object_name="Surface", values={"Raise": float("inf")}
            )
        self.assertEqual(key.value, 1)
        self.assertIsNone(self.plane.data.shape_keys.animation_data)

    def test_pose_armature_evaluated(self):
        data = bpy.data.armatures.new("Rig")
        rig = bpy.data.objects.new("Rig", data)
        bpy.context.scene.collection.objects.link(rig)
        bpy.context.view_layer.objects.active = rig
        rig.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bone = data.edit_bones.new("Bone")
        bone.head = (0, 0, 0)
        bone.tail = (0, 1, 0)
        bpy.ops.object.mode_set(mode="OBJECT")
        group = self.source.vertex_groups.new(name="Bone")
        group.add([0, 1, 2], 1, "REPLACE")
        modifier = self.source.modifiers.new("Rig", "ARMATURE")
        modifier.object = rig
        self.source.scale = (2, 3, 4)
        self.run_op(
            "set_pose",
            object_name="Rig",
            space="LOCAL",
            mode="ABSOLUTE",
            bones=[
                {
                    "name": "Bone",
                    "location": [0, 0, 2],
                    "rotation_quaternion": [1, 0, 0, 0],
                }
            ],
        )
        result = self.run_op("measure", mode="bbox", object_name="Source")
        self.assertAlmostEqual(result["min"][2], 6, places=5)
        self.assertIsNone(rig.animation_data)
        bpy.context.scene.frame_set(2)
        self.assertAlmostEqual(
            self.run_op("measure", mode="bbox", object_name="Source")["min"][2],
            6,
            places=5,
        )
        with self.assertRaises(ValueError):
            self.run_op(
                "set_pose",
                object_name="Rig",
                space="LOCAL",
                mode="ABSOLUTE",
                bones=[
                    {"name": "Bone", "location": [0, 0, 0]},
                    {"name": "Missing", "location": [0, 0, 0]},
                ],
            )
        self.assertEqual(tuple(rig.pose.bones["Bone"].location), (0, 0, 2))
        with self.assertRaises(ValueError):
            self.run_op(
                "set_pose",
                object_name="Rig",
                space="WORLD",
                mode="ABSOLUTE",
                bones=[{"name": "Bone", "location": [0, 0, 0]}],
            )
        rig.pose.bones["Bone"].keyframe_insert(data_path="location", frame=1)
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.run_op(
                "set_pose",
                object_name="Rig",
                space="LOCAL",
                mode="ABSOLUTE",
                bones=[{"name": "Bone", "location": [0, 0, 0]}],
            )
        # Public wrappers must return the standard strict JSON envelope.
        wrapped = op.slot_measure(mode="bbox", object_name="Source")
        json.dumps(wrapped, allow_nan=False)
        self.assertFalse(wrapped.get("isError"))

    def test_visibility_keyframes_drivers_and_unrelated_channels(self):
        for channel in ("hide_render", "hide_viewport"):
            with self.subTest(channel=channel):
                self.source.animation_data_clear()
                setattr(self.source, channel, False)
                self.source.keyframe_insert(data_path=channel, frame=1)
                before = (
                    self.plane.hide_render,
                    self.source.hide_render,
                    self.source.hide_viewport,
                )
                with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
                    self.run_op(
                        "set_visibility",
                        objects=[
                            {"name": "Surface", "hide_render": True},
                            {"name": "Source", channel: True},
                        ],
                    )
                self.assertEqual(
                    before,
                    (
                        self.plane.hide_render,
                        self.source.hide_render,
                        self.source.hide_viewport,
                    ),
                )
                self.source.animation_data_clear()
                driver = self.source.driver_add(channel)
                driver.driver.expression = "0"
                with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
                    self.run_op(
                        "set_visibility",
                        objects=[
                            {"name": "Surface", "hide_render": True},
                            {"name": "Source", channel: True},
                        ],
                    )
                self.assertFalse(self.plane.hide_render)
        self.source.animation_data_clear()
        self.source.keyframe_insert(data_path="location", frame=1)
        self.run_op("set_visibility", objects=[{"name": "Source", "hide_render": True}])
        self.assertTrue(self.source.hide_render)

    def test_empty_degenerate_budget_and_animation_conflicts(self):
        empty = mesh("Empty", [], [])
        degenerate = mesh("Degenerate", [(0, 0, 0), (1, 0, 0), (2, 0, 0)], [(0, 1, 2)])
        for name in ("Empty", "Degenerate"):
            with self.assertRaisesRegex(ValueError, "INVALID_INPUT"):
                self.run_op(
                    "measure",
                    mode="vertex_surface",
                    source="Source",
                    target=name,
                    sample_count=3,
                    threshold=1,
                )
        self.source.shape_key_add(name="Basis")
        key = self.source.shape_key_add(name="Move")
        key.value = 0
        key.keyframe_insert(data_path="value", frame=1)
        with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
            self.run_op("set_shape_keys", object_name="Source", values={"Move": 1})
        self.assertEqual(key.value, 0)
        with self.assertRaisesRegex(ValueError, "Grid sample budget"):
            self.run_op(
                "measure",
                mode="ray_profile",
                object_name="Surface",
                grid={
                    "origin": [0, 0, 1],
                    "u": [1, 0, 0],
                    "v": [0, 1, 0],
                    "steps_u": 65,
                    "steps_v": 65,
                },
                direction=[0, 0, -1],
                max_distance=2,
            )
        old = op.MAX_VERTICES
        op.MAX_VERTICES = 2
        try:
            with self.assertRaisesRegex(ValueError, "budget"):
                self.run_op("measure", mode="bbox", object_name="Source")
        finally:
            op.MAX_VERTICES = old
        with self.assertRaises(ValueError):
            self.run_op(
                "set_visibility", objects=[{"name": "x" * 129, "hide_render": True}]
            )


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(Typed)
    )
    print(
        "SLOT_TYPED_RESULT "
        + json.dumps({"tests": result.testsRun, "success": result.wasSuccessful()})
    )
    if not result.wasSuccessful():
        raise RuntimeError("Typed slot acceptance failed")

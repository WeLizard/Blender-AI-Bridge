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

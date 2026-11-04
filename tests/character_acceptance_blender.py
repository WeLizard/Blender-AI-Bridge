# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in a disposable headless Blender, never in a user's live scene."""
import ast
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bpy

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))
MODULE = PROJECT / "addon/blender_ai_bridge/tools/character_acceptance.py"


class CharacterAcceptanceTests(unittest.TestCase):
    def setUp(self):
        if not MODULE.exists():
            self.skipTest("acceptance implementation missing")
        self.gate = importlib.import_module("blender_ai_bridge.tools.character_acceptance")
        bpy.ops.object.mode_set(mode="OBJECT") if bpy.context.object and bpy.context.object.mode != "OBJECT" else None
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        armature = bpy.data.armatures.new("AcceptanceRig")
        self.rig = bpy.data.objects.new("AcceptanceRig", armature)
        bpy.context.scene.collection.objects.link(self.rig)
        bpy.context.view_layer.objects.active = self.rig
        self.rig.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bone = armature.edit_bones.new("Face")
        bone.head, bone.tail = (0, 0, 0), (0, 0, 1)
        bpy.ops.object.mode_set(mode="OBJECT")
        mesh = bpy.data.meshes.new("AcceptanceMesh")
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        self.face = bpy.data.objects.new("AcceptanceFace", mesh)
        bpy.context.scene.collection.objects.link(self.face)
        modifier = self.face.modifiers.new("Skin", "ARMATURE")
        modifier.object = self.rig
        self.face.vertex_groups.new(name="Face").add([0, 1, 2], 1, "REPLACE")
        uv = mesh.uv_layers.new(name="UVMap")
        for loop, coord in zip(uv.data, [(0, 0), (1, 0), (0, 1)]):
            loop.uv = coord
        mesh.materials.append(bpy.data.materials.new("AcceptanceMaterial"))
        self.face.shape_key_add(name="Basis", from_mix=False)
        for index, name in enumerate(self.gate.ARKIT52_CHANNELS):
            key = self.face.shape_key_add(name=name, from_mix=False)
            key.data[0].co.z += (index + 1) / 100
            key.value = 0.0
        self.face.data.shape_keys.key_blocks["jawOpen"].value = 0.25
        self.face.show_only_shape_key = False
        bpy.context.view_layer.update()

    def inspect(self, **kwargs):
        result = self.gate.inspect_character_source(self.rig.name, self.face.name, **kwargs)
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]["data"]

    def checks(self, data):
        return {item["id"]: item for item in data["checks"]}

    def state(self):
        return {
            "values": [key.value for key in self.face.data.shape_keys.key_blocks],
            "frame": bpy.context.scene.frame_current,
            "active": bpy.context.view_layer.objects.active,
            "selected": tuple(bpy.context.selected_objects),
            "pose": self.rig.data.pose_position,
            "objects": tuple(bpy.data.objects),
            "meshes": tuple(bpy.data.meshes),
        }

    def test_complete_source_has_52_measured_channels_but_cannot_pass_delivery(self):
        before = self.state()
        data = self.inspect()
        self.assertEqual(data["verdict"], "unverified")
        self.assertEqual(data["source_verdict"], "pass", data)
        checks = self.checks(data)
        self.assertEqual(checks["neutral_recovery"]["verdict"], "pass")
        self.assertEqual(checks["state_restoration"]["verdict"], "pass")
        self.assertEqual(checks["export_roundtrip"]["verdict"], "unverified")
        self.assertEqual(checks["target_runtime"]["verdict"], "unverified")
        self.assertEqual(len(data["channels"]), 52)
        jaw = next(row for row in data["channels"] if row["name"] == "jawOpen")
        self.assertAlmostEqual(jaw["evaluated_max_displacement"]["0.5"], 0.09, places=6)
        self.assertAlmostEqual(jaw["evaluated_max_displacement"]["1.0"], 0.18, places=6)
        self.assertEqual(before, self.state())

    def test_registry_exposes_character_gate_and_contract_input_errors(self):
        from blender_ai_bridge import tools
        result = tools.call_tool("inspect_character_source", {
            "rig_id": self.rig.name, "mesh_id": self.face.name,
        })
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"]["data"]["source_verdict"], "pass")
        bad = tools.call_tool("inspect_character_source", {"rig_id": self.rig.name})
        self.assertEqual(bad["structuredContent"]["errors"][0]["code"], "INVALID_INPUT")

    def test_missing_exact_case_channel_fails(self):
        self.face.data.shape_keys.key_blocks["tongueOut"].name = "TongueOut"
        data = self.inspect()
        self.assertEqual(data["verdict"], "fail")
        self.assertEqual(self.checks(data)["arkit52_names"]["missing"], ["tongueOut"])

    def test_zero_delta_channel_fails_even_with_correct_name(self):
        self.face.data.shape_keys.key_blocks["jawOpen"].data[0].co.z = 0
        data = self.inspect()
        channel = next(row for row in data["channels"] if row["name"] == "jawOpen")
        self.assertEqual(channel["stored_delta_verdict"], "fail")
        self.assertEqual(data["verdict"], "fail")

    def test_missing_relative_key_is_a_failed_source_instead_of_an_exception(self):
        # Blender normally prevents this assignment; represent malformed source
        # data at the narrow coordinate-reader boundary rather than mocking bpy.
        reader = getattr(self.gate, "_stored_delta", None)
        self.assertTrue(callable(reader), "A defensive stored-delta reader is required")
        evidence = reader(SimpleNamespace(relative_key=None, data=[]))
        self.assertEqual(evidence["stored_delta_verdict"], "fail")
        self.assertIn("relative", evidence["reason"].lower())

    def test_muted_nonzero_channel_does_not_pass_evaluated_probe(self):
        self.face.data.shape_keys.key_blocks["jawOpen"].mute = True
        data = self.inspect()
        channel = next(row for row in data["channels"] if row["name"] == "jawOpen")
        self.assertEqual(channel["stored_delta_verdict"], "pass")
        self.assertEqual(channel["evaluated_verdict"], "fail")
        self.assertEqual(data["source_verdict"], "fail")

    def test_parenting_without_weights_is_not_skinning(self):
        self.face.parent = self.rig
        self.face.vertex_groups.clear()
        self.assertEqual(self.checks(self.inspect())["skin_binding"]["verdict"], "fail")

    def test_uv_and_material_presence_are_required(self):
        self.face.data.uv_layers.remove(self.face.data.uv_layers[0])
        self.face.data.materials.clear()
        checks = self.checks(self.inspect())
        self.assertEqual(checks["uv"]["verdict"], "fail")
        self.assertEqual(checks["materials"]["verdict"], "fail")

    def test_driver_is_unverified_and_values_are_untouched(self):
        self.face.data.shape_keys.key_blocks["jawOpen"].driver_add("value")
        before = self.state()
        data = self.inspect()
        self.assertEqual(self.checks(data)["evaluated_channels"]["verdict"], "unverified")
        self.assertEqual(self.checks(data)["neutral_recovery"]["verdict"], "unverified")
        self.assertEqual(before, self.state())

    def test_absolute_keys_are_unverified_without_probe(self):
        self.face.data.shape_keys.use_relative = False
        before = self.state()
        data = self.inspect()
        self.assertEqual(self.checks(data)["evaluated_channels"]["verdict"], "unverified")
        self.assertEqual(before, self.state())

    def test_channel_range_that_cannot_reach_neutral_is_not_probed(self):
        self.face.data.shape_keys.key_blocks["jawOpen"].slider_min = 0.2
        before = self.state()
        data = self.inspect()
        self.assertEqual(self.checks(data)["evaluated_channels"]["verdict"], "unverified")
        self.assertIn("unsupported_slider_range", self.checks(data)["evaluated_channels"]["reasons"])
        self.assertEqual(before, self.state())

    def test_size_limit_is_unverified_and_does_not_mutate(self):
        before = self.state()
        data = self.inspect(max_vertices=2)
        self.assertEqual(data["source_verdict"], "unverified")
        self.assertEqual(self.checks(data)["stored_channel_deltas"]["verdict"], "unverified")
        self.assertEqual(before, self.state())

    def test_extreme_loop_count_is_unverified_without_probe(self):
        # A vertex cap alone cannot bound a mesh containing many repeated faces.
        self.face.data.clear_geometry()
        self.face.data.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)] * 9)
        self.face.vertex_groups.new(name="Face").add([0, 1, 2], 1, "REPLACE")
        data = self.inspect(max_vertices=3)
        self.assertEqual(self.checks(data)["evaluated_channels"]["verdict"], "unverified")
        self.assertIn("loop_limit", self.checks(data)["evaluated_channels"]["reasons"])

    def test_restoration_verification_failure_prevents_acceptance(self):
        original = self.gate._positions
        calls = 0

        def failing_final_read(*args):
            nonlocal calls
            calls += 1
            if calls == 159:  # original + neutral + 52 * (0.5, 1, neutral) + restored
                raise RuntimeError("synthetic restoration verification failure")
            return original(*args)

        before = self.state()
        with patch.object(self.gate, "_positions", failing_final_read):
            data = self.inspect()
        self.assertEqual(self.checks(data)["state_restoration"]["verdict"], "fail")
        self.assertEqual(data["verdict"], "fail")
        self.assertEqual(before, self.state())

    def test_probe_exception_restores_original_nonzero_state(self):
        before = self.state()
        original = self.gate._positions
        calls = 0

        def failing_positions(*args):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise RuntimeError("synthetic evaluation failure")
            return original(*args)

        with patch.object(self.gate, "_positions", failing_positions):
            data = self.inspect()
        self.assertEqual(self.checks(data)["evaluated_channels"]["verdict"], "unverified")
        self.assertEqual(self.checks(data)["state_restoration"]["verdict"], "pass")
        self.assertEqual(before, self.state())

    def test_vocabulary_matches_optional_rigstudio_without_importing_it(self):
        source = PROJECT.parent / "RigStudio/rig_studio/face_mapping.py"
        if not source.exists():
            self.skipTest("optional RigStudio source unavailable")
        tree = ast.parse(source.read_text(encoding="utf-8"))
        value = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "ARKIT52_CHANNELS"
                             for target in node.targets))
        self.assertEqual(set(ast.literal_eval(value)), set(self.gate.ARKIT52_CHANNELS))
        self.assertEqual(len(self.gate.ARKIT52_CHANNELS), 52)


class ImplementationPresent(unittest.TestCase):
    def test_acceptance_module_exists(self):
        self.assertTrue(MODULE.exists(), "character acceptance implementation is missing")


if __name__ == "__main__":
    suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(ImplementationPresent),
                               unittest.defaultTestLoader.loadTestsFromTestCase(CharacterAcceptanceTests)])
    outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    print(json.dumps({"character_acceptance_ok": outcome.wasSuccessful(), "tests": outcome.testsRun}))
    sys.exit(0 if outcome.wasSuccessful() else 1)

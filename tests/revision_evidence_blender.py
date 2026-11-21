# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic headless regressions for shape-key/modifier change evidence."""

import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

import bpy
from blender_ai_bridge.tools import render, script


class RevisionEvidence(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        mesh = bpy.data.meshes.new("EvidenceMesh")
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        self.obj = bpy.data.objects.new("Evidence", mesh)
        bpy.context.scene.collection.objects.link(self.obj)
        self.obj.shape_key_add(name="Basis")
        self.obj.shape_key_add(name="Smile")
        self.obj.modifiers.new("Subsurf", "SUBSURF").levels = 1
        self.obj.modifiers.new("Armature", "ARMATURE")
        for name in ("RigA", "RigB"):
            rig = bpy.data.objects.new(name, bpy.data.armatures.new(name))
            bpy.context.scene.collection.objects.link(rig)
        self.obj.modifiers["Armature"].object = bpy.data.objects["RigA"]
        bpy.context.view_layer.update()

    def _check_edit(self, code, field):
        revision = render._scene_revision()
        result = script.execute_bpy_script(code=code, no_undo=True)
        self.assertTrue(result["success"], result)
        self.assertNotEqual(revision, render._scene_revision(), result)
        self.assertTrue(result["changes_detected"], result)
        self.assertIn(field, result["objects_modified_fields"].get("Evidence", []), result)

    def test_shape_key_coordinates(self):
        self._check_edit("import bpy\nbpy.data.objects['Evidence'].data.shape_keys.key_blocks['Smile'].data[1].co.z += 0.25", "mesh")

    def test_subsurf_levels(self):
        self._check_edit("import bpy\nbpy.data.objects['Evidence'].modifiers['Subsurf'].levels = 2", "modifiers")

    def test_subsurf_render_levels(self):
        self._check_edit("import bpy\nbpy.data.objects['Evidence'].modifiers['Subsurf'].render_levels = 3", "modifiers")

    def test_armature_target(self):
        self._check_edit("import bpy\nbpy.data.objects['Evidence'].modifiers['Armature'].object = bpy.data.objects['RigB']", "modifiers")

    def test_vertex_group_rename(self):
        group = self.obj.vertex_groups.new(name="BoneA")
        group.add([0, 1], 0.75, "REPLACE")
        self.obj.vertex_groups.new(name="BoneB")
        weights = script._weights_fingerprint(self.obj.data)
        self._check_edit("import bpy\nbpy.data.objects['Evidence'].vertex_groups['BoneA'].name = 'BoneRenamed'", "vertex_groups")
        # Numeric memberships/weights stay identical while the skin binding
        # name changes, so weights alone cannot provide the revision evidence.
        self.assertEqual(weights, script._weights_fingerprint(self.obj.data))

    def test_modifier_array(self):
        self.obj.modifiers.new("Mirror", "MIRROR")
        self._check_edit("import bpy\nbpy.data.objects['Evidence'].modifiers['Mirror'].use_axis[1] = True", "modifiers")

    def test_modifier_unavailable_property(self):
        class DynamicModifier:
            name = "Dynamic"
            type = "NODES"
            strength = 1.0
            bl_rna = SimpleNamespace(properties=[
                SimpleNamespace(identifier=name, type="FLOAT", is_readonly=False, is_array=False)
                for name in ("unavailable", "strength")
            ])

            @property
            def unavailable(self):
                raise RuntimeError("RNA property unavailable in this context")

        modifier = DynamicModifier()
        before = script._modifier_fingerprint(modifier)
        self.assertIn(("unavailable", ("<unavailable>", "RuntimeError")), before[2])
        self.assertEqual(before, script._modifier_fingerprint(modifier))
        modifier.strength = 2.0
        self.assertNotEqual(before, script._modifier_fingerprint(modifier))

    def test_repeat_is_stable(self):
        self.assertEqual(render._scene_revision(), render._scene_revision())
        result = script.execute_bpy_script(code="result = 1", no_undo=True)
        self.assertFalse(result["changes_detected"], result)

    def test_coordinates_are_never_sampled_weights_disclose_sampling(self):
        # 0.4.97: vertex and UV coordinates are read in full (bulk); only the per-vertex
        # weight walk keeps a budget, and only objects with vertex groups pay for it.
        original = script.MAX_HASH_VERTS
        script.MAX_HASH_VERTS = 2
        try:
            result = script.execute_bpy_script(
                code="import bpy\nbpy.data.objects['Evidence'].data.vertices[2].co.z += 0.5", no_undo=True)
            diff = result["steps"][0]["diff"]
            self.assertIn("Evidence", diff["modified"], result)
            self.assertFalse(diff["limited"], result)
            self.obj.vertex_groups.new(name="Probe").add([0, 1, 2], 1.0, "REPLACE")
            result = script.execute_bpy_script(code="result = 1", no_undo=True)
            self.assertTrue(result["steps"][0]["diff"]["limited"], result)
        finally:
            script.MAX_HASH_VERTS = original

    def test_shape_keys_are_hashed_in_full(self):
        # The point budget no longer applies: every point of every key is compared.
        mesh = self.obj.data
        before, limited = script._shape_keys_fingerprint(mesh, max_points=2)
        self.assertFalse(limited)
        mesh.shape_keys.key_blocks["Smile"].data[1].co.z = 0.25
        after, limited = script._shape_keys_fingerprint(mesh, max_points=2)
        self.assertFalse(limited)
        self.assertNotEqual(before, after)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RevisionEvidence)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    modifier = bpy.data.objects["Evidence"].modifiers["Subsurf"]
    started = time.perf_counter()
    for _ in range(1000):
        script._modifier_fingerprint(modifier)
    modifier_ms = round((time.perf_counter() - started) * 1000, 2)
    print("RESULT " + json.dumps({"blender": bpy.app.version_string, "tests": result.testsRun,
                                  "failures": len(result.failures), "errors": len(result.errors),
                                  "modifier_fingerprints_1000_ms": modifier_ms}))
    if not result.wasSuccessful():
        raise SystemExit(1)

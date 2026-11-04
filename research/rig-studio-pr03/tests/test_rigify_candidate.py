"""Pure candidate contracts; Blender generation is covered by the host smoke."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import sys

from rig_studio import core, fit_plan, rigify_candidate
from test_fit_plan import IDENTITY, profile_with_roles


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.profile = profile_with_roles()
        self.plan = fit_plan.preview(self.profile, IDENTITY)

    def test_schema2_reuses_semantics_across_revision_and_preserves_build_provenance(self):
        class Root(dict):
            __hash__ = object.__hash__
        result = {"plan_fingerprint": self.plan["plan_fingerprint"],
                  "dependency_fingerprint": self.plan["dependency_fingerprint"],
                  "source_revision": self.profile["revision"], "candidate_id": "original"}
        record = {"schema_version": 3, "plan": self.plan["plan_fingerprint"],
                  "dependency_fingerprint": self.plan["dependency_fingerprint"], "resources": {}, "result": result}
        root = Root({rigify_candidate.MANIFEST: core.dumps(record), rigify_candidate.OWNER: "original",
                     "rig_studio_character_id": self.profile["id"]})
        data = SimpleNamespace(**{kind: [root] if kind == "collections" else [] for kind in rigify_candidate.GROUPS})
        context = SimpleNamespace(scene=SimpleNamespace(collection=SimpleNamespace(children=[root])))
        fresh_profile = copy.deepcopy(self.profile)
        fresh_profile["revision"] += 1
        fresh_profile["settings"]["face"] = {"unrelated": True}
        fresh = fit_plan.preview(fresh_profile, IDENTITY)
        original_manifest = root[rigify_candidate.MANIFEST]
        with patch.dict(sys.modules, {"bpy": SimpleNamespace(data=data)}), patch.object(
                rigify_candidate, "_manifest", return_value={}):
            reused = rigify_candidate._existing(context, fresh)
            self.assertTrue(reused["reused"])
            self.assertEqual(reused["source_revision"], 0)
            self.assertEqual(reused["plan_fingerprint"], self.plan["plan_fingerprint"])
            self.assertEqual(reused["current_plan_fingerprint"], fresh["plan_fingerprint"])
            self.assertEqual(root[rigify_candidate.MANIFEST], original_manifest)
            changed = {**fresh, "dependency_fingerprint": "f" * 64}
            with self.assertRaises(core.StudioError) as error:
                rigify_candidate._existing(context, changed)
            self.assertEqual(error.exception.code, "candidate_integrity")
            data.collections.append(Root(root))
            with self.assertRaises(core.StudioError) as error:
                rigify_candidate._existing(context, fresh)
            self.assertEqual(error.exception.code, "candidate_integrity")

    def test_legacy_manifest_is_explicitly_incompatible_and_schema2_never_falls_back(self):
        legacy = {"plan": self.plan["plan_fingerprint"], "resources": {}, "result": {}}
        with self.assertRaises(core.StudioError) as error:
            rigify_candidate._read_manifest(core.dumps(legacy))
        self.assertEqual(error.exception.code, "candidate_incompatible")
        with self.assertRaises(core.StudioError) as error:
            rigify_candidate._read_manifest(core.dumps({**legacy, "schema_version": 3}))
        self.assertEqual(error.exception.code, "candidate_integrity")

    def test_strict_fingerprint_and_complete_plan(self):
        for expected in (None, "", "a" * 64, {}):
            with self.assertRaises(core.StudioError) as raised:
                rigify_candidate.guard(self.profile, self.plan, expected)
            self.assertEqual(raised.exception.code, "stale_plan")
        rigify_candidate.guard(self.profile, self.plan, self.plan["plan_fingerprint"])
        self.plan["ready_for_candidate"] = False
        with self.assertRaises(core.StudioError) as raised:
            rigify_candidate.guard(self.profile, self.plan, self.plan["plan_fingerprint"])
        self.assertEqual(raised.exception.code, "fit_incomplete")

    def test_target_resize_scales_candidate_plan_uniformly_from_base_pivot(self):
        self.profile["settings"]["model"]["target_height_m"] = 1.8
        resized = fit_plan.preview(self.profile, IDENTITY)
        rigify_candidate.guard(self.profile, resized, resized["plan_fingerprint"])
        self.assertAlmostEqual(resized["height_scale_ratio"], .9)
        self.assertEqual(resized["height_pivot_world"], [0, 0, 0])
        self.assertAlmostEqual(resized["joint_world"]["head"][2], 1.593)
        self.profile["settings"]["model"]["target_height_m"] = 2
        rigify_candidate.guard(self.profile, self.plan, self.plan["plan_fingerprint"])

    def test_mapping_covers_every_measured_joint_without_mutating_plan(self):
        before = copy.deepcopy(self.plan)
        points = dict(self.plan["joint_world"])
        points.update({r["name"]: r["world_position"] for r in self.plan["estimates"]})
        layout = rigify_candidate.bone_layout(points)
        self.assertEqual(len(layout), 29)
        self.assertEqual(layout["spine"][0], points["pelvis"])
        self.assertEqual(layout["spine.004"][0], points["neck"])
        self.assertEqual(layout["spine.006"][0], points["head"])
        for side in ("L", "R"):
            for name, first, second in (("upper_arm", "shoulder", "elbow"),
                                         ("forearm", "elbow", "wrist"),
                                         ("thigh", "hip", "knee"),
                                         ("shin", "knee", "ankle")):
                self.assertEqual(layout[name + "." + side],
                                 (points[first + "." + side], points[second + "." + side]))
        self.assertEqual(self.plan, before)

    def test_zero_length_rejected(self):
        points = dict(self.plan["joint_world"])
        points.update({r["name"]: r["world_position"] for r in self.plan["estimates"]})
        points["elbow.L"] = points["shoulder.L"]
        with self.assertRaises(core.StudioError) as raised:
            rigify_candidate.bone_layout(points)
        self.assertEqual(raised.exception.code, "rigify_geometry")

    def test_pose_constraint_and_driver_edits_invalidate_integrity(self):
        class RNA(dict):
            def __init__(self, **fields):
                super().__init__()
                self.__dict__.update(fields)
                self.bl_rna = SimpleNamespace(properties=[SimpleNamespace(
                    identifier=k, type="STRING" if isinstance(v, str) else "FLOAT",
                    is_readonly=False, is_array=False) for k, v in fields.items()
                    if isinstance(v, (str, float, int))])
        matrix = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
        constraint = RNA(name="IK", influence=1.0)
        bone = RNA(name="limb", custom_shape=None, matrix_basis=matrix,
                   constraints=[constraint])
        driver = RNA(expression="var", variables=[])
        curve = RNA(driver=driver, modifiers=[])
        obj = RNA(name="candidate", type="ARMATURE", data=None, parent=None,
                  matrix_world=matrix, users_collection=[], modifiers=[], constraints=[],
                  pose=SimpleNamespace(bones=[bone]),
                  animation_data=RNA(action=None, drivers=[curve], nla_tracks=[]))
        before = rigify_candidate._signature("objects", obj)
        bone.constraints.clear()
        self.assertNotEqual(before, rigify_candidate._signature("objects", obj))
        bone.constraints.append(constraint)
        self.assertEqual(before, rigify_candidate._signature("objects", obj))
        driver.expression = "0"
        self.assertNotEqual(before, rigify_candidate._signature("objects", obj))

    def test_runtime_rollback_removes_only_owned_new_classes_in_reverse_order(self):
        namespace = {"rig_id": "candidate-test"}
        exec("def execute(self, context): return None", namespace)
        first = type("First", (), {"execute": namespace["execute"]})
        second = type("Second", (), {"execute": namespace["execute"]})
        previous = type("Previous", (), {})
        classes, removed = {previous, first, second}, []

        def unregister(cls):
            removed.append(cls)
            classes.remove(cls)

        source = ("rig_id = 'candidate-test'\n"
                  "def register():\n"
                  "    bpy.utils.register_class(First)\n"
                  "    bpy.utils.register_class(Second)\n"
                  "    bpy.app.driver_namespace['candidate_driver'] = driver\n")
        class Armature(dict):
            __hash__ = object.__hash__
        class Text:
            def as_string(self):
                return source
        created = {"armatures": {Armature(rig_id="candidate-test")}, "texts": {Text()}}
        bpy = SimpleNamespace(utils=SimpleNamespace(unregister_class=unregister),
                              app=SimpleNamespace(driver_namespace={"previous": previous,
                                                                     "candidate_driver": first}))
        snapshot = {"classes": {previous}, "drivers": {"previous": previous}, "properties": {}}
        with patch.dict(sys.modules, {"bpy": bpy}), patch.object(
                rigify_candidate, "_new", return_value=created), patch.object(
                rigify_candidate, "_registered_classes", side_effect=lambda: set(classes)):
            rigify_candidate._rollback_runtime(snapshot, {})
        self.assertEqual(removed, [second, first])
        self.assertEqual(classes, {previous})
        self.assertEqual(bpy.app.driver_namespace, {"previous": previous})


if __name__ == "__main__":
    unittest.main()

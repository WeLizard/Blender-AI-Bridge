"""Pure diagnostic export contract; no exporter or scene is exercised here."""
import copy
import unittest

from rig_studio import core, export_plan


CHARACTER = "00000000-0000-4000-8000-000000000001"
WEIGHTS = "00000000-0000-4000-8000-000000000002"
RIG = "00000000-0000-4000-8000-000000000003"
IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def settings():
    return {"schema_version": 1, "target": "unity_fbx_generic_v1",
            "clips": [{"action_id": "action-walk", "slot_id": None, "name": "Walk", "frame_start": 1,
                       "frame_end": 25, "fps": 24, "step": 1}],
            "bone_mapping": {"DEF-spine": "Spine", "DEF-root": "Root"},
            "morph_mapping": {"Smile": "smile"},
            "axes": {"up_axis": "Y", "forward_axis": "Z"},
            "unit_scale_m": 1, "character_frame": IDENTITY.copy(),
            "destination": {"bundle_name": "hero-v1", "policy": "new_bundle_no_overwrite"}}


def context():
    return {"character_id": CHARACTER, "profile_revision": 2, "scene_token": "scene-1",
            "weight_candidate_id": WEIGHTS, "rig_id": RIG,
            "evidence": {"hashes": {name: "a" * 64 for name in
                                      ("source", "rig", "weights", "actions", "morphs")},
                         "has_bbone": False, "preserve_volume": False}}


class ExportPlanTests(unittest.TestCase):
    def assert_rejected(self, value, **kwargs):
        with self.assertRaises(core.StudioError):
            export_plan.canonical_plan(value, **(kwargs or context()))

    def test_plan_explicitly_diagnostic_and_detached(self):
        value, args = settings(), context()
        before = copy.deepcopy((value, args))
        plan = export_plan.canonical_plan(value, **args)
        self.assertEqual((value, args), before)
        self.assertFalse(plan["production_ready"])
        self.assertEqual(plan["status"], "diagnostic_plan")
        self.assertFalse(plan["exported"])
        self.assertFalse(plan["roundtrip_verified"])
        plan["settings"]["clips"][0]["name"] = "Changed"
        self.assertEqual(value["clips"][0]["name"], "Walk")

    def test_both_presets_and_explicit_static_selection(self):
        for target, forward in (("unity_fbx_generic_v1", "Z"), ("threejs_glb_v1", "-Z")):
            value = settings()
            value.update(target=target, clips=[])
            value["axes"]["forward_axis"] = forward
            plan = export_plan.canonical_plan(value, **context())
            self.assertEqual(plan["settings"]["clips"], [])
            self.assertEqual(plan["settings"]["target"], target)

    def test_omitted_empty_or_unknown_fields_are_rejected(self):
        for field in settings():
            value = settings()
            del value[field]
            with self.subTest(field=field):
                self.assert_rejected(value)
        for value in (None, [], {}, {**settings(), "export_all_actions": True}):
            self.assert_rejected(value)

    def test_unsupported_target_and_schema(self):
        for patch in ({"schema_version": True}, {"schema_version": 2}, {"target": "unity"}):
            self.assert_rejected({**settings(), **patch})

    def test_axes_are_fixed_to_each_preset(self):
        for axes in ({"up_axis": "Z", "forward_axis": "-Y"},
                     {"up_axis": "Y", "forward_axis": "-Z"},
                     {"up_axis": "Y", "forward_axis": "Z", "scale": 1}, None):
            self.assert_rejected({**settings(), "axes": axes})

    def test_scale_point_zero_one_and_rotated_anchor_are_preserved_once(self):
        value = settings()
        matrix = [0, -3, 0, 5, 2, 0, 0, 6, 0, 0, 4, 7, 0, 0, 0, 1]
        value.update(unit_scale_m=.01, character_frame=matrix)
        plan = export_plan.canonical_plan(value, **context())
        self.assertEqual(plan["settings"]["unit_scale_m"], .01)
        self.assertEqual(plan["settings"]["character_frame"], matrix)

    def test_invalid_scale_values(self):
        for scale in (0, -1, True, "1", float("nan"), float("inf")):
            self.assert_rejected({**settings(), "unit_scale_m": scale})

    def test_invalid_frame_shapes_and_reflection(self):
        reflected, singular, projective = IDENTITY.copy(), IDENTITY.copy(), IDENTITY.copy()
        reflected[0], singular[0], projective[12] = -1, 0, .5
        nonfinite = IDENTITY.copy()
        nonfinite[0] = float("nan")
        for matrix in ([], IDENTITY[:15], reflected, singular, projective, nonfinite):
            self.assert_rejected({**settings(), "character_frame": matrix})

    def test_clip_range_fps_step_and_schema(self):
        patches = ({"frame_start": 26}, {"frame_start": True}, {"frame_end": float("inf")},
                   {"fps": 0}, {"fps": 1001}, {"fps": "24"}, {"step": 0},
                   {"step": .5}, {"step": True}, {"unknown": True}, {"action_id": ""},
                   {"name": " "}, {"slot_id": ""}, {"slot_id": True})
        for patch in patches:
            value = settings()
            value["clips"][0].update(patch)
            with self.subTest(patch=patch):
                self.assert_rejected(value)

    def test_fractional_frames_and_fps_are_valid(self):
        value = settings()
        value["clips"][0].update(frame_start=-1.5, frame_end=24.5, fps=29.97, step=2)
        plan = export_plan.canonical_plan(value, **context())
        self.assertEqual(plan["settings"]["clips"][0]["fps"], 29.97)

    def test_clip_sampling_work_is_bounded(self):
        value = settings()
        value["clips"][0].update(frame_start=0, frame_end=1_000_001)
        self.assert_rejected(value)
        self.assert_rejected({**settings(), "clips": [settings()["clips"][0]] * 257})

    def test_duplicate_clip_names_are_rejected(self):
        value = settings()
        value["clips"].append({**value["clips"][0], "name": "walk", "action_id": "different-action"})
        self.assert_rejected(value)

    def test_one_action_can_supply_several_named_ranges_and_slots(self):
        value = settings()
        value["clips"][0]["slot_id"] = "OBHero"
        value["clips"].extend([
            {**value["clips"][0], "name": "Run", "frame_start": 26, "frame_end": 50},
            {**value["clips"][0], "name": "OtherCharacter", "slot_id": "OBOther"}])
        plan = export_plan.canonical_plan(value, **context())
        self.assertEqual(len(plan["settings"]["clips"]), 3)

    def test_clip_slot_is_required_and_fingerprint_binds_it(self):
        value = settings()
        del value["clips"][0]["slot_id"]
        self.assert_rejected(value)
        value = settings()
        legacy, legacy_hash = export_plan.plan_fingerprint(value, **context())
        self.assertIsNone(legacy["settings"]["clips"][0]["slot_id"])
        value["clips"][0]["slot_id"] = "OBHero"
        layered, layered_hash = export_plan.plan_fingerprint(value, **context())
        self.assertEqual(layered["settings"]["clips"][0]["slot_id"], "OBHero")
        self.assertNotEqual(legacy_hash, layered_hash)

    def test_mapping_collision_and_bad_names(self):
        for field in ("bone_mapping", "morph_mapping"):
            for mapping in ({"a": "Same", "b": "same"}, {"a": ""}, {1: "valid"}, [],
                            {"bad\nname": "valid"}):
                self.assert_rejected({**settings(), field: mapping})

    def test_destination_is_only_a_safe_new_bundle_name(self):
        for name in ("../hero", "..", ".", "F:\\hero", "/tmp/hero", "a/b", "a\\b",
                     "CON", "con.zip", "LPT1", "hero.", "hero ", "a:b", "\nhero", ""):
            value = settings()
            value["destination"]["bundle_name"] = name
            with self.subTest(name=name):
                self.assert_rejected(value)
        value = settings()
        value["destination"]["policy"] = "overwrite"
        self.assert_rejected(value)

    def test_ids_revisions_tokens_and_required_evidence(self):
        for key, value in (("character_id", "bad"), ("weight_candidate_id", "bad"),
                           ("rig_id", "bad"), ("profile_revision", True),
                           ("profile_revision", -1), ("scene_token", "")):
            self.assert_rejected(settings(), **{**context(), key: value})
        for evidence in ({}, {"hashes": {}}, {"hashes": context()["evidence"]["hashes"],
                                                   "has_bbone": False}):
            self.assert_rejected(settings(), **{**context(), "evidence": evidence})

    def test_evidence_hashes_are_explicit_bounded_sha256(self):
        for hashes in ({"source": "a" * 64}, {**context()["evidence"]["hashes"], "source": "bad"},
                       {str(i): "a" * 64 for i in range(129)}):
            args = context()
            args["evidence"]["hashes"] = hashes
            self.assert_rejected(settings(), **args)

    def test_unsupported_skinning_flags_fail_closed(self):
        for flag in ("has_bbone", "preserve_volume"):
            for unsupported in (True, 0, None):
                args = context()
                args["evidence"][flag] = unsupported
                self.assert_rejected(settings(), **args)

    def test_fingerprint_is_order_independent_and_normalizes_numbers(self):
        a, b = settings(), settings()
        b["bone_mapping"] = dict(reversed(list(b["bone_mapping"].items())))
        b["unit_scale_m"] = 1.0
        b["character_frame"] = [float(value) for value in IDENTITY]
        a["clips"].append({**a["clips"][0], "name": "Idle", "action_id": "idle"})
        b["clips"] = list(reversed(a["clips"]))
        self.assertEqual(export_plan.plan_fingerprint(a, **context()),
                         export_plan.plan_fingerprint(b, **context()))

    def test_fingerprint_binds_every_session_and_input_identity(self):
        _, digest = export_plan.plan_fingerprint(settings(), **context())
        changes = [{**context(), "profile_revision": 3}, {**context(), "scene_token": "scene-2"},
                   {**context(), "character_id": RIG}, {**context(), "rig_id": CHARACTER},
                   {**context(), "weight_candidate_id": CHARACTER}]
        changed_evidence = context()
        changed_evidence["evidence"]["hashes"]["source"] = "b" * 64
        changes.append(changed_evidence)
        for args in changes:
            self.assertNotEqual(digest, export_plan.plan_fingerprint(settings(), **args)[1])
        for patch in ({"unit_scale_m": .01}, {"clips": []}, {"morph_mapping": {}},
                      {"character_frame": [*IDENTITY[:3], 2, *IDENTITY[4:]]}):
            self.assertNotEqual(digest, export_plan.plan_fingerprint({**settings(), **patch},
                                                                  **context())[1])


if __name__ == "__main__":
    unittest.main()

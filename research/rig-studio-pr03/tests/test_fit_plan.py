"""First human fit plan must expose missing anatomy and never claim a rig exists."""
import copy
import unittest
import uuid

from rig_studio import core, fit_plan, landmarks, modules


IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
ROTATED = [0, -1, 0, 3, 1, 0, 0, 4, 0, 0, 1, 5, 0, 0, 0, 1]
COORDS = {"pelvis": [0, 0, 1], "neck": [0, 0, 1.65], "head": [0, 0, 1.77]}
for _side, _sign in (("L", 1), ("R", -1)):
    for _name, _point in (("shoulder", [0.2, 0, 1.62]), ("elbow", [0.45, 0, 1.3]),
                          ("wrist", [0.65, 0, 1.0]), ("hip", [0.1, 0, 0.98]),
                          ("knee", [0.12, -0.05, 0.5]), ("ankle", [0.12, 0, 0.1])):
        COORDS[_name + "." + _side] = [_point[0] * _sign, _point[1], _point[2]]


def profile_with_roles(count=15):
    store, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "Fit"})
    profile = store["characters"][response["result"]["character_id"]]
    anchor = str(uuid.uuid4())
    profile["settings"]["model"] = {"version": 1, "source": {"objects": [{
        "uuid": anchor, "role": "body", "topology_hash": "a" * 64,
        "positions_hash": "b" * 64, "matrix_hash": "c" * 64}],
        "fingerprint": "d" * 64, "unit_scale_m": 1, "up_axis": "Z"},
        "height": {"measured_m": 2, "minimum_m": 0, "maximum_m": 2},
        "target_height_m": None}
    profile["settings"]["landmark_space"] = landmarks.initial_space(profile)
    for role in list(fit_plan.REQUIRED_ROLES)[:count]:
        key = str(uuid.uuid5(uuid.UUID(profile["id"]), role))
        profile["landmarks"][key] = {"id": key, "type": landmarks.TYPE, "version": 1,
            "space": landmarks.SPACE_MARKER, "name": role, "role": role,
            "position": list(COORDS[role]), "locked": True}
    profile["modules"] = modules.template(profile, "human")["modules"]
    profile["modules"] = modules.auto_bind_roles(profile)["modules"]
    assert core.validate_profile(profile)["valid"]
    return profile


class FitPlanTests(unittest.TestCase):
    def test_dependency_ignores_unrelated_profile_fields_but_request_binds_revision(self):
        profile = profile_with_roles()
        original = fit_plan.preview(profile, IDENTITY)
        changed = copy.deepcopy(profile)
        changed["revision"] += 1
        changed["name"] = "Renamed"
        changed["export_target"] = "godot"
        changed["settings"]["face"] = {"unrelated_mapping": True}
        changed["settings"]["notes"] = "Unrelated to the rig"
        fresh = fit_plan.preview(changed, IDENTITY)
        self.assertEqual(original["dependency_fingerprint"], fresh["dependency_fingerprint"])
        self.assertNotEqual(original["plan_fingerprint"], fresh["plan_fingerprint"])

    def test_dependency_includes_complete_model_height_target_and_source_contract(self):
        profile = profile_with_roles()
        original = fit_plan.preview(profile, IDENTITY)
        for field, value in (("measured_m", 2.01), ("minimum_m", -.01), ("maximum_m", 2.01)):
            changed = copy.deepcopy(profile)
            changed["settings"]["model"]["height"][field] = value
            self.assertNotEqual(original["dependency_fingerprint"],
                                fit_plan.preview(changed, IDENTITY)["dependency_fingerprint"])
        for mutate in (
            lambda p: p["settings"]["model"].__setitem__("target_height_m", 2),
            lambda p: p["settings"]["model"]["source"]["objects"][0].__setitem__("matrix_hash", "e" * 64),
            lambda p: p["settings"]["landmark_space"].__setitem__("source_fingerprint", "e" * 64),
        ):
            changed = copy.deepcopy(profile)
            mutate(changed)
            self.assertNotEqual(original["dependency_fingerprint"],
                                fit_plan.preview(changed, IDENTITY)["dependency_fingerprint"])

    def test_incomplete_profile_reports_exact_missing_roles_without_mutation(self):
        profile = profile_with_roles(3)
        before = copy.deepcopy(profile)
        plan = fit_plan.preview(profile, IDENTITY)
        self.assertFalse(plan["ready_for_candidate"])
        self.assertEqual(len(plan["missing_roles"]), 12)
        self.assertFalse(plan["candidate_generated"])
        self.assertEqual(profile, before)

    def test_complete_core_roles_return_transformed_points_and_unverified_estimates(self):
        profile = profile_with_roles()
        plan = fit_plan.preview(profile, ROTATED)
        self.assertTrue(plan["ready_for_candidate"])
        self.assertEqual(plan["missing_bindings"], [])
        self.assertEqual(plan["joint_world"]["pelvis"], [3, 4, 6])
        self.assertEqual(len(plan["estimates"]), 7)
        self.assertTrue(all(item["status"] == "unverified" for item in plan["estimates"]))
        self.assertFalse(plan["anatomy_verified"])
        self.assertFalse(plan["weights_verified"])
        self.assertFalse(plan["candidate_generated"])
        self.assertEqual(plan["plan_fingerprint"], fit_plan.preview(profile, ROTATED)["plan_fingerprint"])

    def test_wrong_side_and_reflection_rejected_before_build(self):
        profile = profile_with_roles()
        shoulder = next(row for row in profile["landmarks"].values() if row.get("role") == "shoulder.L")
        shoulder["position"][0] = -0.2
        with self.assertRaises(core.StudioError) as error:
            fit_plan.preview(profile, IDENTITY)
        self.assertEqual(error.exception.code, "fit_geometry")
        profile = profile_with_roles()
        reflected = [-1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        with self.assertRaises(core.StudioError) as error:
            fit_plan.preview(profile, reflected)
        self.assertEqual(error.exception.code, "fit_frame")

    def test_scaled_anchor_uses_world_height_for_segment_ratios(self):
        profile = profile_with_roles()
        # Registered measured height is in scene/world meters, while points
        # remain in the body's local frame.
        profile["settings"]["model"]["height"] = {
            "measured_m": 4, "minimum_m": 0, "maximum_m": 4}
        scaled = [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1]
        plan = fit_plan.preview(profile, scaled)
        self.assertTrue(plan["ready_for_candidate"])
        self.assertEqual(plan["joint_world"]["pelvis"], [0, 0, 2])
        self.assertAlmostEqual(plan["segment_height_ratios"]["torso"], 0.325)

    def test_target_height_scales_about_registered_nonzero_base_plane(self):
        profile = profile_with_roles()
        profile["settings"]["model"]["height"].update(
            measured_m=2, minimum_m=.25, maximum_m=2.25)
        profile["settings"]["model"]["target_height_m"] = 1
        plan = fit_plan.preview(profile, IDENTITY)
        self.assertEqual(plan["height_pivot_world"], [0, 0, .25])
        self.assertEqual(plan["height_scale_ratio"], .5)
        self.assertAlmostEqual(plan["joint_world"]["pelvis"][2], .625)
        self.assertAlmostEqual(plan["joint_world"]["head"][2], 1.01)

    def test_manual_wrong_binding_is_reported(self):
        profile = profile_with_roles()
        arm = next(row for row in profile["modules"].values() if row["name"] == "Arm.L.1")
        del arm["landmark_refs"]["elbow"]
        plan = fit_plan.preview(profile, IDENTITY)
        self.assertFalse(plan["ready_for_candidate"])
        self.assertEqual(len(plan["missing_bindings"]), 1)
        self.assertEqual(plan["missing_bindings"][0]["role"], "elbow.L")

    def test_explicit_auxiliary_points_override_estimates(self):
        profile = profile_with_roles()
        for kind, side, slot, position in (("clavicle", "L", "base", [0.05, 0, 1.65]),
                                           ("leg", "R", "toe", [-0.12, -0.2, 0.08])):
            row = next(item for item in profile["modules"].values()
                       if item["module_type"] == kind and item["side"] == side)
            key = str(uuid.uuid4())
            profile["landmarks"][key] = {"id": key, "type": landmarks.TYPE, "version": 1,
                "space": landmarks.SPACE_MARKER, "name": slot, "role": None,
                "position": position, "locked": True}
            row["landmark_refs"][slot] = key
        plan = fit_plan.preview(profile, IDENTITY)
        self.assertTrue(plan["ready_for_candidate"])
        self.assertEqual(plan["explicit_auxiliary"]["clavicle_base.L"], [0.05, 0, 1.65])
        self.assertEqual(plan["explicit_auxiliary"]["toe.R"], [-0.12, -0.2, 0.08])
        self.assertEqual(len(plan["estimates"]), 5)
        self.assertNotIn("clavicle_base.L", {item["name"] for item in plan["estimates"]})


if __name__ == "__main__":
    unittest.main()

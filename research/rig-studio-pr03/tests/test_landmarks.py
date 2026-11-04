import copy
import importlib.util
from pathlib import Path
import sys
import unittest
import uuid
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rig_studio import core, landmarks, model


class _IdentityMatrix:
    def __matmul__(self, value):
        return value

    def inverted(self):
        return self


class LandmarkFixture:
    def setUp(self):
        self.store, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "Joint test"})
        self.id = response["result"]["character_id"]
        self.anchor = str(uuid.uuid4())
        self.source = {"version": 1, "source": {"objects": [{"uuid": self.anchor, "role": "body",
            "topology_hash": "a" * 64, "positions_hash": "b" * 64, "matrix_hash": "c" * 64}],
            "fingerprint": "d" * 64, "unit_scale_m": 0.01, "up_axis": "Z"},
            "height": {"measured_m": 2, "minimum_m": 0, "maximum_m": 2}, "target_height_m": None}
        self.write({"settings": {"model": self.source}})
        self.point = {"id": "joint", "type": "joint_point", "version": 1, "name": "Elbow",
                      "position": [1, 2, 3], "locked": False, "space": landmarks.SPACE_MARKER}

    @property
    def profile(self):
        return self.store["characters"][self.id]

    def update(self, changes, action=None):
        return core.apply(self.store, {"command": "profile.update", "character_id": self.id,
            "expected_revision": self.profile["revision"], "patch": changes}, landmark_action=action)

    def write(self, changes, action=None):
        candidate, response = self.update(changes, action)
        self.assertTrue(response["ok"], response)
        self.store = candidate

    def add(self):
        settings = copy.deepcopy(self.profile["settings"])
        settings["landmark_space"] = landmarks.initial_space(self.profile)
        self.write({"settings": settings, "landmarks": {"joint": self.point}})

    def reject(self, changes, code, action=None):
        original = copy.deepcopy(self.store)
        candidate, response = self.update(changes, action)
        self.assertIs(candidate, self.store)
        self.assertEqual(self.store, original)
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], code, response)


class LandmarkTests(LandmarkFixture, unittest.TestCase):
    def test_preflight_validates_model_only_once_before_resolving_anchor(self):
        anchor = SimpleNamespace(matrix_world=_IdentityMatrix())
        context = object()
        registered = copy.deepcopy(self.source)

        def validating_map(profile, context):
            model.current_model(profile, context)
            return {self.anchor: anchor}

        with patch.object(model, "current_model", return_value=registered) as validate, \
                patch.object(model, "authoring_uuid_map", side_effect=validating_map), \
                patch.object(model, "_authoring_uuid_map_for_validated_model", create=True,
                             return_value={self.anchor: anchor}) as resolve:
            self.assertIs(landmarks.preflight(self.profile, context), anchor)
        validate.assert_called_once_with(self.profile, context)
        resolve.assert_called_once_with(self.profile, registered)

    def test_preflight_rejects_stale_working_before_resolving_anchor(self):
        with patch.object(model, "current_model", side_effect=core.StudioError(
                "stale_working", "Working content changed")) as validate, \
                patch.object(model, "_authoring_uuid_map_for_validated_model", create=True) as resolve:
            with self.assertRaises(core.StudioError) as raised:
                landmarks.preflight(self.profile, object())
        self.assertEqual(raised.exception.code, "stale_working")
        validate.assert_called_once()
        resolve.assert_not_called()

    def test_optional_humanoid_role_is_validated_and_legacy_unroled_is_nullable(self):
        self.add()
        fake_mathutils = ModuleType("mathutils")
        fake_mathutils.Vector = lambda value: tuple(value)
        anchor = SimpleNamespace(matrix_world=_IdentityMatrix())
        with patch.object(landmarks, "preflight", return_value=anchor), \
                patch.dict(sys.modules, {"mathutils": fake_mathutils}):
            result = landmarks.inspect(self.profile, object())
        self.assertTrue(result["compatible"])
        self.assertIsNone(result["points"][0]["role"])

        imported = copy.deepcopy(self.profile)
        imported["landmarks"]["joint"]["role"] = "shoulder.L"
        self.store, response = core.apply(self.store, {"command": "profile.import", "character_id": self.id,
            "expected_revision": self.profile["revision"], "profile_json": core.dumps(imported)})
        self.assertTrue(response["ok"], response)
        with patch.object(landmarks, "preflight", return_value=anchor), \
                patch.dict(sys.modules, {"mathutils": fake_mathutils}):
            result = landmarks.inspect(self.profile, object())
        self.assertEqual(result["points"][0]["role"], "shoulder.L")

    def test_add_accepts_optional_role_and_rejects_duplicates(self):
        self.add()
        anchor = SimpleNamespace(matrix_world=_IdentityMatrix())
        fake_mathutils = ModuleType("mathutils")
        fake_mathutils.Vector = lambda value: tuple(value)
        command = {"command": "landmark.add", "character_id": self.id,
                   "expected_revision": self.profile["revision"], "expected_scene_token": "token",
                   "name": "Shoulder", "position": [1, 2, 3], "role": "shoulder.L"}
        unroled_command = dict(command)
        del unroled_command["role"]
        with patch.dict(sys.modules, {"mathutils": fake_mathutils}):
            unroled_patch = landmarks.transition(self.profile, unroled_command, anchor)
        unroled = next(row for row in unroled_patch["landmarks"].values() if row["name"] == "Shoulder")
        self.assertNotIn("role", unroled)
        candidate, response = core.apply(self.store, {"command": "profile.update", "character_id": self.id,
            "expected_revision": self.profile["revision"], "patch": unroled_patch}, landmark_action="landmark.add")
        self.assertTrue(response["ok"], response)

        with patch.dict(sys.modules, {"mathutils": fake_mathutils}):
            patch_data = landmarks.transition(self.profile, command, anchor)
        row = next(row for row in patch_data["landmarks"].values() if row.get("role"))
        self.assertEqual(row["role"], "shoulder.L")
        candidate, response = core.apply(self.store, {"command": "profile.update", "character_id": self.id,
            "expected_revision": self.profile["revision"], "patch": patch_data}, landmark_action="landmark.add")
        self.assertTrue(response["ok"], response)

        for invalid_role in ("not-a-role", None):
            duplicate = dict(command, role=invalid_role)
            with self.assertRaises(core.StudioError) as caught:
                landmarks.transition(self.profile, duplicate, anchor)
            self.assertEqual(caught.exception.code, "schema")
        updated = copy.deepcopy(self.profile)
        updated["landmarks"]["joint"]["role"] = "shoulder.L"
        self.store, response = core.apply(self.store, {"command": "profile.import", "character_id": self.id,
            "expected_revision": self.profile["revision"], "profile_json": core.dumps(updated)})
        self.assertTrue(response["ok"], response)
        with self.assertRaises(core.StudioError) as caught:
            landmarks.transition(self.profile, command, anchor)
        self.assertEqual(caught.exception.code, "duplicate_landmark_role")

    def test_roles_are_unique_on_import_and_stable_in_generic_updates(self):
        self.point["role"] = "shoulder.L"
        self.add()
        imported = copy.deepcopy(self.profile)
        imported["landmarks"]["other"] = dict(self.point, id="other", role="shoulder.L")
        candidate, response = core.apply(self.store, {"command": "profile.import", "character_id": self.id,
            "expected_revision": self.profile["revision"], "profile_json": core.dumps(imported)})
        self.assertIs(candidate, self.store)
        self.assertEqual(response["error"]["code"], "duplicate_landmark_role")

        self.reject({"landmarks": {"joint": dict(self.point, role="elbow.L")}}, "landmark_role")
        restored = copy.deepcopy(self.profile)
        restored["landmarks"] = {"joint": dict(self.point, role="elbow.L")}
        candidate, response = core.apply(self.store, {"command": "profile.import", "character_id": self.id,
            "expected_revision": self.profile["revision"], "profile_json": core.dumps(restored)})
        self.assertTrue(response["ok"], response)
        self.assertEqual(candidate["characters"][self.id]["landmarks"]["joint"]["role"], "elbow.L")

    def test_space_is_exact_and_copied(self):
        space = landmarks.initial_space(self.profile)
        self.assertEqual(space, {"version": 1, "units": "blender_units", "anchor_uuid": self.anchor,
            "source_fingerprint": "d" * 64, "frame": self.profile["frame"]})
        space["frame"]["units"] = "millimeters"
        self.assertEqual(self.profile["frame"]["units"], "meters")
        self.add()
        for key, value in (("version", True), ("units", "meters"), ("anchor_uuid", "bad"),
                           ("source_fingerprint", "bad"), ("frame", {})):
            candidate = copy.deepcopy(self.profile)
            candidate["settings"]["landmark_space"][key] = value
            with self.assertRaises(core.StudioError):
                core.validate_profile(candidate)

    def test_point_schema_and_missing_space(self):
        self.reject({"landmarks": {"joint": self.point}}, "schema")
        self.add()
        for key, value in (("version", 2), ("name", " "), ("locked", 1), ("position", [1, 2])):
            row = dict(self.point, **{key: value})
            self.reject({"landmarks": {"joint": row}}, "schema")

    def test_space_cannot_be_reset_or_forged(self):
        settings = copy.deepcopy(self.profile["settings"])
        settings["landmark_space"] = dict(landmarks.initial_space(self.profile), source_fingerprint="e" * 64)
        self.reject({"settings": settings}, "landmark_space")
        self.add()
        self.reject({"settings": {"model": self.source}, "landmarks": {}}, "landmark_space")
        self.write({"landmarks": {}})
        self.reject({"settings": {"model": self.source}}, "landmark_space")

    def test_lock_cannot_be_bypassed_by_patch_or_retyping(self):
        self.add()
        locked = dict(self.point, locked=True)
        self.reject({"landmarks": {"joint": locked}}, "landmark_locked")
        self.write({"landmarks": {"joint": locked}}, "landmark.lock")
        for row in (dict(locked, position=[0, 0, 0]), dict(locked, locked=False),
                    dict(locked, type="legacy"), dict(locked, name="Changed")):
            self.reject({"landmarks": {"joint": row}}, "landmark_locked")
        self.reject({"landmarks": {}}, "landmark_locked")
        self.reject({"landmarks": {"joint": dict(self.point, position=[0, 0, 0])}},
                    "landmark_locked", "landmark.lock")
        self.write({"landmarks": {"joint": self.point}}, "landmark.lock")

    def test_referenced_remove_fails_without_cascade(self):
        self.add()
        self.write({"modules": {"arm": {"id": "arm", "type": "arm", "version": 1,
                                      "landmark_ids": ["joint"]}}})
        self.reject({"landmarks": {}}, "dangling_ref", "landmark.remove")

    def test_legacy_is_preserved_and_not_interpreted(self):
        legacy = {"id": "old", "type": "generic", "version": 9, "position": [7, 8, 9],
                  "metadata": {"uninterpreted": True}}
        self.write({"landmarks": {"old": legacy}})
        self.assertEqual(landmarks.points(self.profile), {})
        self.assertNotIn("landmark_space", self.profile["settings"])
        self.write({"name": "Still legacy"})
        self.assertEqual(self.profile["landmarks"]["old"], legacy)

    def test_legacy_joint_point_type_collisions_stay_uninterpreted(self):
        legacy = {"old" + str(version): {"id": "old" + str(version), "type": "joint_point",
            "version": version, "position": [7, 8, 9], "metadata": {"arbitrary": True}}
            for version in (1, 9)}
        self.write({"landmarks": legacy})
        self.assertEqual(landmarks.points(self.profile), {})
        exported = core.dumps(self.profile)
        self.assertEqual(core.loads(exported)["landmarks"], legacy)
        settings = copy.deepcopy(self.profile["settings"])
        settings["landmark_space"] = landmarks.initial_space(self.profile)
        self.write({"landmarks": dict(legacy, joint=self.point), "settings": settings})
        self.assertEqual(set(landmarks.points(self.profile)), {"joint"})
        self.assertEqual({key: self.profile["landmarks"][key] for key in legacy}, legacy)
        profile_without_space = copy.deepcopy(self.profile)
        del profile_without_space["settings"]["landmark_space"]
        self.assertEqual(landmarks.points(profile_without_space), {})

    def test_removing_marker_cannot_bypass_a_lock(self):
        self.add()
        self.write({"landmarks": {"joint": dict(self.point, locked=True)}}, "landmark.lock")
        legacy = dict(self.profile["landmarks"]["joint"])
        del legacy["space"]
        self.reject({"landmarks": {"joint": legacy}}, "landmark_locked")

    def test_refresh_does_not_rebase_frozen_space(self):
        self.add()
        frozen = copy.deepcopy(self.profile["settings"]["landmark_space"])
        settings = copy.deepcopy(self.profile["settings"])
        settings["model"]["source"]["fingerprint"] = "e" * 64
        self.write({"settings": settings})
        self.assertEqual(self.profile["settings"]["landmark_space"], frozen)
        with self.assertRaises(core.StudioError) as caught:
            landmarks.check_space(self.profile)
        self.assertEqual(caught.exception.code, "stale_landmarks")
        with patch.object(model, "current_model", return_value=settings["model"]):
            result = landmarks.inspect(self.profile, object())
        self.assertEqual(result["points"], [])
        self.assertFalse(result["compatible"])

    def test_frame_change_is_incompatible(self):
        self.add()
        candidate = copy.deepcopy(self.profile)
        candidate["frame"]["units"] = "centimeters"
        with self.assertRaises(core.StudioError) as caught:
            landmarks.check_space(candidate)
        self.assertEqual(caught.exception.code, "stale_landmarks")

    def test_finite_values_only(self):
        self.add()
        for bad in (float("nan"), float("inf"), -float("inf")):
            self.reject({"landmarks": {"joint": dict(self.point, position=[bad, 0, 0])}}, "nonfinite")

    def test_explicit_import_can_restore_locked_records(self):
        self.add()
        imported = copy.deepcopy(self.profile)
        imported["landmarks"]["joint"].update(locked=True, position=[8, 9, 10])
        candidate, response = core.apply(self.store, {"command": "profile.import", "character_id": self.id,
            "expected_revision": self.profile["revision"], "profile_json": core.dumps(imported)})
        self.assertTrue(response["ok"], response)
        self.assertEqual(candidate["characters"][self.id]["landmarks"]["joint"]["position"], [8, 9, 10])


class LandmarkAdapterTests(LandmarkFixture, unittest.TestCase):
    """Host dispatch checks without importing or starting Blender."""

    def setUp(self):
        super().setUp()
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        self.bpy = ModuleType("bpy")
        self.bpy.app = SimpleNamespace(handlers=handlers)
        self.modules = patch.dict(sys.modules, {"bpy": self.bpy, "bpy.app.handlers": handlers})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        spec = importlib.util.spec_from_file_location("rig_studio._landmark_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        scene = SimpleNamespace(rig_studio_profiles=core.dumps(self.store), as_pointer=lambda: 123)
        self.context = SimpleNamespace(scene=scene)

    def host_command(self, op, **values):
        response = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
        self.assertTrue(response["ok"], response)
        read = response["result"]
        return dict(command=op, character_id=self.id, expected_revision=read["profile"]["revision"],
                    expected_scene_token=read["scene_token"], **values)

    def test_host_mutations_require_both_tokens_before_preflight(self):
        for field in ("expected_scene_token", "expected_revision"):
            cmd = self.host_command("landmark.add", name="Elbow", position=[1, 2, 3])
            del cmd[field]
            before = self.context.scene.rig_studio_profiles
            with patch.object(landmarks, "preflight") as check:
                response = self.adapter.execute(cmd, self.context)
            self.assertFalse(response["ok"])
            check.assert_not_called()
            self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_host_landmark_write_revalidates_working_content_before_transition(self):
        cmd = self.host_command("landmark.add", name="Elbow", position=[1, 2, 3])
        before = self.context.scene.rig_studio_profiles
        with patch.object(model, "current_model", side_effect=core.StudioError(
                "stale_working", "Working content changed")) as validate, \
                patch.object(landmarks, "transition") as transition:
            response = self.adapter.execute(cmd, self.context)
        self.assertEqual(response["error"]["code"], "stale_working", response)
        validate.assert_called_once()
        transition.assert_not_called()
        self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_host_import_checks_compatibility_before_write(self):
        self.add()
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        cmd = self.host_command("profile.import", profile_json=core.dumps(self.profile))
        before = self.context.scene.rig_studio_profiles
        with patch.object(landmarks, "preflight", side_effect=core.StudioError("stale_landmarks", "Frozen source changed")):
            response = self.adapter.execute(cmd, self.context)
        self.assertEqual(response["error"]["code"], "stale_landmarks")
        self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_generic_joint_patch_checks_host_before_write(self):
        self.add()
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        rows = copy.deepcopy(self.profile["landmarks"])
        rows["joint"]["position"] = [5, 6, 7]
        cmd = self.host_command("profile.update", patch={"landmarks": rows})
        before = self.context.scene.rig_studio_profiles
        with patch.object(landmarks, "preflight", side_effect=core.StudioError("stale_source", "Changed mesh")):
            response = self.adapter.execute(cmd, self.context)
        self.assertEqual(response["error"]["code"], "stale_source")
        self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_generic_writes_affecting_managed_points_require_scene_token(self):
        self.add()
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        rows = copy.deepcopy(self.profile["landmarks"])
        rows["joint"]["position"] = [5, 6, 7]
        commands = [self.host_command("profile.update", patch={"landmarks": rows}),
                    self.host_command("profile.import", profile_json=core.dumps(self.profile)),
                    self.host_command("profile.restore")]
        for cmd in commands:
            del cmd["expected_scene_token"]
            before = self.context.scene.rig_studio_profiles
            with patch.object(landmarks, "preflight") as check:
                response = self.adapter.execute(cmd, self.context)
            self.assertEqual(response["error"]["code"], "stale_session", response)
            check.assert_not_called()
            self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_generic_managed_writes_reject_token_after_aba_invalidation(self):
        self.add()
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        rows = copy.deepcopy(self.profile["landmarks"])
        rows["joint"]["position"] = [5, 6, 7]
        commands = [self.host_command("profile.update", patch={"landmarks": rows}),
                    self.host_command("profile.import", profile_json=core.dumps(self.profile)),
                    self.host_command("profile.restore")]
        before = self.context.scene.rig_studio_profiles
        self.adapter.invalidate_scene_sessions()
        for cmd in commands:
            with patch.object(landmarks, "preflight") as check:
                response = self.adapter.execute(cmd, self.context)
            self.assertEqual(response["error"]["code"], "stale_session", response)
            check.assert_not_called()
            self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_legacy_joint_point_patch_keeps_prior_token_contract(self):
        legacy = {"old": {"id": "old", "type": "joint_point", "version": 9, "position": [1, 2, 3]}}
        cmd = self.host_command("profile.update", patch={"landmarks": legacy})
        del cmd["expected_scene_token"]
        with patch.object(landmarks, "preflight") as check:
            response = self.adapter.execute(cmd, self.context)
        self.assertTrue(response["ok"], response)
        check.assert_not_called()
        self.assertEqual(response["result"]["profile"]["landmarks"], legacy)


if __name__ == "__main__":
    unittest.main()

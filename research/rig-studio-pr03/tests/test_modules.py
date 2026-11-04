"""RS3 typed module graph, templates and guarded host commands."""
import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from rig_studio import core, landmarks, modules


class ModuleGraphTests(unittest.TestCase):
    def setUp(self):
        self.store, result = core.apply(core.empty_store(),
                                        {"command": "profile.create", "name": "Pilot"})
        self.id = result["result"]["character_id"]
        self.profile = copy.deepcopy(self.store["characters"][self.id])

    def plan(self, template_id="human"):
        return modules.template(self.profile, template_id)

    def with_plan(self, template_id="human"):
        candidate = copy.deepcopy(self.profile)
        candidate["modules"] = self.plan(template_id)["modules"]
        return candidate

    def with_points(self, template_id="human"):
        profile = self.with_plan(template_id)
        anchor = str(uuid.uuid4())
        profile["settings"]["model"] = {"version": 1, "source": {"objects": [{
            "uuid": anchor, "role": "body", "topology_hash": "a" * 64,
            "positions_hash": "b" * 64, "matrix_hash": "c" * 64}],
            "fingerprint": "d" * 64, "unit_scale_m": 1, "up_axis": "Z"},
            "height": {"measured_m": 2, "minimum_m": 0, "maximum_m": 2},
            "target_height_m": None}
        profile["settings"]["landmark_space"] = landmarks.initial_space(profile)
        for key, role in (("shoulder-left", "shoulder.L"), ("elbow-left", "elbow.L"),
                          ("elbow-right", "elbow.R"), ("free", None)):
            row = {"id": key, "type": landmarks.TYPE, "version": 1,
                   "space": landmarks.SPACE_MARKER, "name": key,
                   "position": [0, 0, 0], "locked": False}
            if role:
                row["role"] = role
            profile["landmarks"][key] = row
        profile["landmarks"]["legacy"] = {"id": "legacy", "type": "old.point",
            "version": 1, "position": [0, 0, 0]}
        self.assertTrue(core.validate_profile(profile)["valid"])
        return profile

    def test_template_is_repeatable_and_reports_missing_bindings(self):
        for name, expected in (("human", 14), ("biped_animal", 15),
                               ("synthetic_six_limb", 20)):
            with self.subTest(name=name):
                first = self.plan(name)
                self.assertEqual(first, self.plan(name))
                self.assertEqual(first["report"]["typed_count"], expected)
                self.assertFalse(first["report"]["landmark_ids_present"])
                self.assertFalse(first["report"]["anatomy_verified"])
                self.assertFalse(first["report"]["rig_generated"])
                candidate = self.with_plan(name)
                self.assertTrue(core.validate_profile(candidate)["valid"])
        six = self.plan("synthetic_six_limb")["modules"]
        self.assertEqual(sum(row["module_type"] == "arm" for row in six.values()), 4)
        self.assertEqual(sum(row["module_type"] == "clavicle" for row in six.values()), 4)
        self.assertEqual(sum(row["module_type"] == "leg" for row in six.values()), 2)

    def test_legacy_rows_are_preserved_and_not_buildable(self):
        self.profile["modules"] = {"legacy": {"id": "legacy", "type": "historic.arm", "version": 1}}
        report = modules.validate(self.profile)
        self.assertEqual(report["legacy_count"], 1)
        self.assertFalse(report["landmark_ids_present"])
        self.assertTrue(core.validate_profile(self.profile)["valid"])
        with self.assertRaises(core.StudioError) as error:
            modules.template(self.profile, "human")
        self.assertEqual(error.exception.code, "module_conflict")

    def test_port_types_cardinality_root_and_cycle(self):
        profile = self.with_plan()
        records = profile["modules"]
        arm = next(row for row in records.values() if row["module_type"] == "arm")
        arm["parent_port"] = "leg"
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "port_type")
        profile = self.with_plan()
        records = profile["modules"]
        spine = next(row for row in records.values() if row["module_type"] == "spine")
        neck = next(row for row in records.values() if row["module_type"] == "neck")
        neck["parent_port"] = "spine"
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "port_type")
        # The generic validator must also reject cycles in typed attachments.
        profile = self.with_plan()
        records = profile["modules"]
        root = next(row for row in records.values() if row["module_type"] == "root")
        head = next(row for row in records.values() if row["module_type"] == "head")
        root["parent_id"] = head["id"]
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "cycle")
        profile = self.with_plan()
        records = profile["modules"]
        pelvis = next(row for row in records.values() if row["module_type"] == "pelvis")
        second = copy.deepcopy(pelvis)
        second["id"] = "second-pelvis"
        records[second["id"]] = second
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "port_capacity")

    def test_typed_unknown_version_remains_readable_not_ready(self):
        profile = self.with_plan()
        row = next(value for value in profile["modules"].values()
                   if value["module_type"] == "arm")
        row["version"] = 2
        self.assertTrue(core.validate_profile(profile)["valid"])
        report = modules.validate(profile)
        self.assertIn(row["id"], report["unsupported"])
        self.assertFalse(report["landmark_ids_present"])
        profile = self.with_plan()
        row = next(value for value in profile["modules"].values()
                   if value["module_type"] == "arm")
        row["module_type"] = ["malformed"]
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "schema")

    def test_wrong_config_and_missing_landmark_rejected(self):
        profile = self.with_plan()
        arm = next(row for row in profile["modules"].values()
                   if row["module_type"] == "arm")
        arm["config"]["twist_segments"] = -1
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "schema")
        profile = self.with_plan()
        arm = next(row for row in profile["modules"].values()
                   if row["module_type"] == "arm")
        arm["landmark_refs"]["elbow"] = "does-not-exist"
        with self.assertRaises(core.StudioError) as error:
            core.validate_profile(profile)
        self.assertEqual(error.exception.code, "dangling_ref")

    def test_bind_managed_point_with_role_and_side_guards(self):
        profile = self.with_points()
        arm = next(row for row in profile["modules"].values()
                   if row["module_type"] == "arm" and row["name"] == "Arm.L.1")
        with self.assertRaises(core.StudioError) as error:
            modules.bind_landmark(profile, arm["id"], "elbow", "legacy")
        self.assertEqual(error.exception.code, "unmanaged_landmark")
        with self.assertRaises(core.StudioError) as error:
            modules.bind_landmark(profile, arm["id"], "elbow", "elbow-right")
        self.assertEqual(error.exception.code, "landmark_role")
        with self.assertRaises(core.StudioError) as error:
            modules.bind_landmark(profile, arm["id"], "unknown", "elbow-left")
        self.assertEqual(error.exception.code, "module_slot")
        plan = modules.bind_landmark(profile, arm["id"], "elbow", "elbow-left")
        self.assertEqual(plan["modules"][arm["id"]]["landmark_refs"]["elbow"], "elbow-left")
        self.assertNotIn("elbow", arm["landmark_refs"])
        profile["modules"] = plan["modules"]
        with self.assertRaises(core.StudioError) as error:
            modules.bind_landmark(profile, arm["id"], "wrist", "elbow-left")
        self.assertEqual(error.exception.code, "landmark_role")
        # An unroled point is permitted for custom limbs; a second slot still
        # cannot reference the same point within this module.
        profile["modules"] = modules.bind_landmark(profile, arm["id"], "wrist", "free")["modules"]
        with self.assertRaises(core.StudioError) as error:
            modules.bind_landmark(profile, arm["id"], "shoulder", "free")
        self.assertEqual(error.exception.code, "duplicate_module_point")

    def test_existing_unmanaged_or_role_conflict_cannot_claim_readiness(self):
        profile = self.with_points()
        arm = next(row for row in profile["modules"].values()
                   if row["module_type"] == "arm" and row["name"] == "Arm.L.1")
        arm["landmark_refs"]["elbow"] = "legacy"
        arm["landmark_refs"]["wrist"] = "elbow-right"
        report = modules.validate(profile)
        self.assertFalse(report["landmark_ids_present"])
        self.assertIn({"module_id": arm["id"], "slot": "elbow"}, report["unmanaged_landmarks"])
        self.assertIn({"module_id": arm["id"], "slot": "wrist"}, report["role_conflicts"])

    def test_unbind_preserves_points_and_other_links_and_rejects_empty_slot(self):
        profile = self.with_points()
        arm = next(row for row in profile["modules"].values() if row["name"] == "Arm.L.1")
        profile["modules"] = modules.bind_landmark(profile, arm["id"], "elbow", "elbow-left")["modules"]
        profile["modules"] = modules.bind_landmark(profile, arm["id"], "wrist", "free")["modules"]
        before = copy.deepcopy(profile)
        plan = modules.unbind_landmark(profile, arm["id"], "elbow")
        self.assertEqual(profile, before)
        self.assertEqual(plan["modules"][arm["id"]]["landmark_refs"], {"wrist": "free"})
        self.assertEqual(plan["binding"]["landmark_id"], "elbow-left")
        self.assertIn({"module_id": arm["id"], "slot": "elbow"}, plan["report"]["missing_landmarks"])
        profile["modules"] = plan["modules"]
        self.assertEqual(profile["landmarks"], before["landmarks"])
        for module_id, slot, code in ((arm["id"], "elbow", "module_slot_empty"),
                                     (arm["id"], "unknown", "module_slot"),
                                     ("missing", "elbow", "module_missing")):
            with self.subTest(code=code), self.assertRaises(core.StudioError) as error:
                modules.unbind_landmark(profile, module_id, slot)
            self.assertEqual(error.exception.code, code)

    def test_auto_bind_roles_preserves_manual_and_skips_repeated_limbs(self):
        profile = self.with_points()
        plan = modules.auto_bind_roles(profile)
        self.assertEqual(len(plan["assigned"]), 4)
        self.assertEqual(sum(row["role"] == "shoulder.L" for row in plan["assigned"]), 2)
        self.assertFalse(plan["report"]["anatomy_verified"])
        self.assertEqual(profile["modules"], self.with_points()["modules"])
        left_arm = next(row for row in profile["modules"].values() if row["name"] == "Arm.L.1")
        left_arm["landmark_refs"]["elbow"] = "free"
        plan = modules.auto_bind_roles(profile)
        self.assertEqual(plan["modules"][left_arm["id"]]["landmark_refs"]["elbow"], "free")
        self.assertIn("manual_binding", {row["reason"] for row in plan["skipped"]})
        six = self.with_points("synthetic_six_limb")
        plan = modules.auto_bind_roles(six)
        self.assertFalse(any(row["role"] == "elbow.L" for row in plan["assigned"]))
        self.assertIn("repeated_limb", {row["reason"] for row in plan["skipped"]})


class ModuleAdapterTests(ModuleGraphTests):
    def setUp(self):
        super().setUp()
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        bpy = ModuleType("bpy")
        bpy.app = SimpleNamespace(handlers=handlers)
        self.modules_patch = patch.dict(sys.modules, {"bpy": bpy, "bpy.app.handlers": handlers})
        self.modules_patch.start()
        self.addCleanup(self.modules_patch.stop)
        spec = importlib.util.spec_from_file_location("rig_studio._module_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.context = SimpleNamespace(scene=SimpleNamespace(
            rig_studio_profiles=core.dumps(self.store), as_pointer=lambda: 2991))

    def test_preview_then_apply_one_atomic_profile_write(self):
        read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
        shared = {"character_id": self.id, "expected_revision": 0,
                  "expected_scene_token": read["result"]["scene_token"],
                  "template_id": "biped_animal"}
        before = self.context.scene.rig_studio_profiles
        preview = self.adapter.execute(dict(shared, command="module.template.preview"), self.context)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(self.context.scene.rig_studio_profiles, before)
        applied = self.adapter.execute(dict(shared, command="module.template.apply"), self.context)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["result"]["profile"]["revision"], 1)
        self.assertEqual(applied["result"]["profile"]["modules"], preview["result"]["modules"])
        self.assertEqual(self.adapter.execute(dict(shared, command="module.template.apply"),
                         self.context)["error"]["code"], "stale_session")
        self.assertEqual(len(core.read_store(self.context.scene.rig_studio_profiles)["journal"]), 2)

    def test_module_bind_checks_session_and_writes_one_profile_revision(self):
        profile = self.with_points()
        self.store["characters"][self.id] = profile
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        arm = next(row for row in profile["modules"].values()
                   if row["module_type"] == "arm" and row["name"] == "Arm.L.1")
        read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
        command = {"command": "module.bind", "character_id": self.id,
                   "expected_revision": profile["revision"],
                   "expected_scene_token": read["result"]["scene_token"],
                   "module_id": arm["id"], "slot": "elbow", "landmark_id": "elbow-left"}
        before = self.context.scene.rig_studio_profiles
        with patch.object(self.adapter.landmarks, "preflight", return_value=object()):
            result = self.adapter.execute(command, self.context)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"]["profile"]["revision"], profile["revision"] + 1)
        self.assertEqual(result["result"]["binding"]["landmark_id"], "elbow-left")
        self.assertNotEqual(self.context.scene.rig_studio_profiles, before)
        with patch.object(self.adapter.landmarks, "preflight", return_value=object()):
            stale = self.adapter.execute(command, self.context)
        self.assertEqual(stale["error"]["code"], "stale_session")

    def test_auto_bind_preview_is_read_only_then_one_revision(self):
        profile = self.with_points()
        self.store["characters"][self.id] = profile
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
        base = {"character_id": self.id, "expected_revision": profile["revision"],
                "expected_scene_token": read["result"]["scene_token"]}
        before = self.context.scene.rig_studio_profiles
        with patch.object(self.adapter.landmarks, "preflight", return_value=object()):
            preview = self.adapter.execute(dict(base, command="module.auto_bind.preview"), self.context)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(len(preview["result"]["assigned"]), 4)
        self.assertEqual(self.context.scene.rig_studio_profiles, before)
        with patch.object(self.adapter.landmarks, "preflight", return_value=object()):
            applied = self.adapter.execute(dict(base, command="module.auto_bind.apply"), self.context)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["result"]["profile"]["revision"], profile["revision"] + 1)
        self.assertEqual(applied["result"]["assigned"], preview["result"]["assigned"])
        with patch.object(self.adapter.landmarks, "preflight", return_value=object()):
            stale = self.adapter.execute(dict(base, command="module.auto_bind.apply"), self.context)
        self.assertEqual(stale["error"]["code"], "stale_session")

    def test_bind_unbind_then_remove_with_stale_and_source_guards(self):
        profile = self.with_points()
        self.store["characters"][self.id] = profile
        self.context.scene.rig_studio_profiles = core.dumps(self.store)
        arm = next(row for row in profile["modules"].values() if row["name"] == "Arm.L.1")

        def command(op, **fields):
            read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
            return {"command": op, "character_id": self.id,
                    "expected_revision": read["result"]["profile"]["revision"],
                    "expected_scene_token": read["result"]["scene_token"], **fields}

        with patch.object(self.adapter.landmarks, "preflight", return_value=object()) as preflight:
            bind = self.adapter.execute(command("module.bind", module_id=arm["id"],
                slot="elbow", landmark_id="elbow-left"), self.context)
            self.assertTrue(bind["ok"], bind)
            remove = command("landmark.remove", landmark_id="elbow-left")
            before = self.context.scene.rig_studio_profiles
            blocked = self.adapter.execute(remove, self.context)
            self.assertEqual(blocked["error"]["code"], "dangling_ref")
            self.assertEqual(self.context.scene.rig_studio_profiles, before)
            unbind = command("module.unbind", module_id=arm["id"], slot="elbow")
            for field in ("character_id", "expected_revision", "expected_scene_token", "module_id", "slot"):
                incomplete = dict(unbind)
                del incomplete[field]
                self.assertEqual(self.adapter.execute(incomplete, self.context)["error"]["code"], "schema")
            stale_revision = dict(unbind, expected_revision=unbind["expected_revision"] - 1)
            self.assertEqual(self.adapter.execute(stale_revision, self.context)["error"]["code"], "stale_revision")
            stale_token = dict(unbind, expected_scene_token="old-token")
            self.assertEqual(self.adapter.execute(stale_token, self.context)["error"]["code"], "stale_session")
            with patch.object(self.adapter.landmarks, "preflight",
                              side_effect=core.StudioError("source_changed", "Source changed")):
                self.assertEqual(self.adapter.execute(unbind, self.context)["error"]["code"], "source_changed")
            self.assertEqual(self.context.scene.rig_studio_profiles, before)
            unbound = self.adapter.execute(unbind, self.context)
            self.assertTrue(unbound["ok"], unbound)
            after = unbound["result"]["profile"]
            self.assertEqual(after["revision"], profile["revision"] + 2)
            self.assertIn("elbow-left", after["landmarks"])
            self.assertNotIn("elbow", after["modules"][arm["id"]]["landmark_refs"])
            self.assertIn({"module_id": arm["id"], "slot": "elbow"},
                          unbound["result"]["module_report"]["missing_landmarks"])
            after_unbind = self.context.scene.rig_studio_profiles
            self.assertEqual(self.adapter.execute(unbind, self.context)["error"]["code"], "stale_session")
            empty = command("module.unbind", module_id=arm["id"], slot="elbow")
            self.assertEqual(self.adapter.execute(empty, self.context)["error"]["code"], "module_slot_empty")
            self.assertEqual(self.context.scene.rig_studio_profiles, after_unbind)
            self.assertEqual(self.adapter.execute(remove, self.context)["error"]["code"], "stale_session")
            removed = self.adapter.execute(command("landmark.remove", landmark_id="elbow-left"), self.context)
            self.assertTrue(removed["ok"], removed)
            self.assertNotIn("elbow-left", removed["result"]["profile"]["landmarks"])
            self.assertEqual(removed["result"]["profile"]["revision"], profile["revision"] + 3)
            self.assertGreater(preflight.call_count, 2)

    def test_unbind_is_discoverable(self):
        _, response = core.apply(self.store, {"command": "capabilities"})
        self.assertIn("module.unbind", response["result"]["commands"])


if __name__ == "__main__":
    unittest.main()

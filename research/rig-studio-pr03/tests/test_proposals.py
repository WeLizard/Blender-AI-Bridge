"""Read-only joint suggestions and explicit acceptance."""
import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from rig_studio import core, landmarks
from test_landmarks import LandmarkFixture, _IdentityMatrix


def suggestion(role="shoulder.L"):
    return {"command": "landmark.propose", "role": role, "xyz_world": [1, 2, 3],
            "source": {"kind": "skintokens", "sha256": "a" * 64,
                       "joint": "LeftShoulder", "xyz_source": [1, 2, 3],
                       "world_from_source": [1, 0, 0, 0,
                                             0, 1, 0, 0,
                                             0, 0, 1, 0,
                                             0, 0, 0, 1]}}


class ProposalTests(LandmarkFixture, unittest.TestCase):
    def command(self, **overrides):
        return dict(suggestion(), character_id=self.id,
                    expected_revision=self.profile["revision"],
                    expected_scene_token="scene-token", **overrides)

    def test_add_proposal_is_transient_and_has_explicit_accept_command(self):
        before = copy.deepcopy(self.profile)
        result = landmarks.propose(self.profile, self.command())
        self.assertEqual(self.profile, before)
        self.assertFalse(result["saved"])
        self.assertEqual(result["accept_command"]["command"], "landmark.add")
        self.assertEqual(result["accept_command"]["role"], "shoulder.L")
        self.assertEqual(result["accept_command"]["position"], [1, 2, 3])

    def test_existing_unlocked_role_proposes_move_and_locked_role_rejects(self):
        self.point["role"] = "shoulder.L"
        self.add()
        result = landmarks.propose(self.profile, self.command())
        self.assertEqual(result["accept_command"]["command"], "landmark.move")
        self.assertEqual(result["accept_command"]["landmark_id"], "joint")
        records = copy.deepcopy(self.profile["landmarks"])
        records["joint"]["locked"] = True
        self.write({"landmarks": records}, action="landmark.lock")
        with self.assertRaises(core.StudioError) as error:
            landmarks.propose(self.profile, self.command())
        self.assertEqual(error.exception.code, "landmark_locked")

    def test_source_transform_and_digest_must_match(self):
        command = self.command()
        command["source"]["world_from_source"][3] = 2
        with self.assertRaises(core.StudioError) as error:
            landmarks.propose(self.profile, command)
        self.assertEqual(error.exception.code, "landmark_space")
        command = self.command()
        command["source"]["world_from_source"][0] = 0
        with self.assertRaises(core.StudioError) as error:
            landmarks.propose(self.profile, command)
        self.assertEqual(error.exception.code, "source_invalid")
        command = self.command()
        command["source"]["sha256"] = "bad"
        with self.assertRaises(core.StudioError) as error:
            landmarks.propose(self.profile, command)
        self.assertEqual(error.exception.code, "schema")


class ProposalAdapterTests(LandmarkFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        bpy = ModuleType("bpy")
        bpy.app = SimpleNamespace(handlers=handlers)
        self.modules = patch.dict(sys.modules, {"bpy": bpy, "bpy.app.handlers": handlers})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        spec = importlib.util.spec_from_file_location("rig_studio._proposal_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.context = SimpleNamespace(scene=SimpleNamespace(
            rig_studio_profiles=core.dumps(self.store), as_pointer=lambda: 991))

    def test_proposal_does_not_write_and_acceptance_uses_existing_guard(self):
        read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
        command = dict(suggestion(), character_id=self.id,
                       expected_revision=self.profile["revision"],
                       expected_scene_token=read["result"]["scene_token"])
        before = self.context.scene.rig_studio_profiles
        anchor = SimpleNamespace(matrix_world=_IdentityMatrix())
        fake_mathutils = ModuleType("mathutils")
        fake_mathutils.Vector = lambda value: tuple(value)
        with patch.object(landmarks, "preflight", return_value=anchor), \
             patch.dict(sys.modules, {"mathutils": fake_mathutils}):
            result = self.adapter.execute(command, self.context)
            self.assertTrue(result["ok"], result)
            self.assertEqual(self.context.scene.rig_studio_profiles, before)
            accepted = self.adapter.execute(result["result"]["accept_command"], self.context)
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(accepted["result"]["profile"]["revision"], self.profile["revision"] + 1)

    def test_stale_scene_token_rejects_before_source_preflight(self):
        read = self.adapter.execute({"command": "profile.read", "character_id": self.id}, self.context)
        command = dict(suggestion(), character_id=self.id,
                       expected_revision=self.profile["revision"],
                       expected_scene_token=read["result"]["scene_token"])
        self.adapter.invalidate_scene_sessions()
        with patch.object(landmarks, "preflight") as preflight:
            response = self.adapter.execute(command, self.context)
        self.assertEqual(response["error"]["code"], "stale_session")
        preflight.assert_not_called()


if __name__ == "__main__":
    unittest.main()

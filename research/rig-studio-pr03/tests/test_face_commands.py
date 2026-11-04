"""RS5-A adapter guards and atomic settings writes without Blender."""
import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
import uuid
from unittest.mock import patch

from rig_studio import core, face_inventory, face_mapping, model
from test_fit_plan import profile_with_roles
from test_face_inventory import fixture as face_fixture, SOURCE as FACE_SOURCE


class FaceCommands(unittest.TestCase):
    def setUp(self):
        handlers = ModuleType("bpy.app.handlers")
        handlers.persistent = lambda fn: fn
        bpy = ModuleType("bpy")
        bpy.app = NS(handlers=handlers)
        self.modules = patch.dict(sys.modules, {"bpy": bpy, "bpy.app.handlers": handlers})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        spec = importlib.util.spec_from_file_location("rig_studio._face_adapter_test",
            Path(__file__).resolve().parents[1] / "rig_studio" / "adapter.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        profile = profile_with_roles()
        profile["settings"]["unrelated"] = {"keep": [1, 2, 3]}
        self.cid = profile["id"]
        self.sid = profile["settings"]["model"]["source"]["objects"][0]["uuid"]
        store = core.empty_store()
        store["characters"][self.cid] = profile
        store["revision_high_water"][self.cid] = profile["revision"]
        self.context = NS(scene=NS(rig_studio_profiles=core.dumps(store),
                                  as_pointer=lambda: 55, objects={"Face": object()}))
        self.collected = {"inventory": {self.sid: {"shape_keys": ["Basis", "Blink"]}},
            "source_evidence": {"schema_version": 1, "fingerprint": "a" * 64,
                                "sources": [{"uuid": self.sid, "object": {"name": "Face"},
                                             "coordinates": "x" * 1_100_000}]},
            "evaluation": {"fingerprint": "b" * 64}, "unsupported": []}
        self.collect = patch.object(face_inventory, "collect", side_effect=lambda *_: copy.deepcopy(self.collected))
        self.collect.start()
        self.addCleanup(self.collect.stop)
        self.mapping = {"schema_version": 1, "vocabulary": "arkit52_v1", "channels": {
            "eyeBlinkLeft": [{"source_uuid": self.sid, "shape_key_name": "Blink"}]}}

    def execute(self, command):
        return self.adapter.execute(command, self.context)

    def command(self, name, **extra):
        read = self.execute({"command": "profile.read", "character_id": self.cid})["result"]
        return {"command": name, "character_id": self.cid,
                "expected_revision": read["profile"]["revision"],
                "expected_scene_token": read["scene_token"], **extra}

    def preview(self):
        result = self.execute(self.command("face.mapping.preview", mapping=self.mapping))
        self.assertTrue(result["ok"], result)
        return result["result"]

    def apply_command(self):
        return self.command("face.mapping.apply", mapping=self.mapping,
                            expected_plan_fingerprint=self.preview()["plan_fingerprint"])

    def test_preview_is_bounded_and_inspect_is_read_only(self):
        before = self.context.scene.rig_studio_profiles
        result = self.preview()
        self.assertLess(len(core.dumps(result)), 20_000)
        self.assertEqual(result["source_evidence"], {"schema_version": 1, "fingerprint": "a" * 64})
        inspect = self.execute({"command": "face.inspect", "character_id": self.cid})
        self.assertTrue(inspect["ok"], inspect)
        self.assertFalse(inspect["result"]["mapping_valid"])
        self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_apply_persists_versioned_mapping_and_preserves_other_settings(self):
        result = self.execute(self.apply_command())
        self.assertTrue(result["ok"], result)
        profile = result["result"]["profile"]
        self.assertEqual(profile["revision"], 1)
        self.assertEqual(profile["settings"]["unrelated"], {"keep": [1, 2, 3]})
        self.assertEqual(profile["settings"]["face"]["mapping"], self.mapping)
        self.assertEqual(profile["settings"]["face"]["source_evidence"]["fingerprint"], "a" * 64)
        inspect = self.execute({"command": "face.inspect", "character_id": self.cid})["result"]
        self.assertTrue(inspect["mapping_valid"])
        self.assertEqual(len(inspect["unmapped_channels"]), 51)
        self.assertFalse(inspect["facial_rig_generated"])

    def test_unknown_fields_and_missing_guard_reject_without_writes(self):
        before = self.context.scene.rig_studio_profiles
        for change, code in (({"extra": 1}, "schema"), ({"expected_revision": 99}, "stale_revision"),
                             ({"expected_scene_token": "old"}, "stale_session"),
                             ({"expected_plan_fingerprint": "0" * 64}, "stale_plan")):
            command = self.apply_command()
            command.update(change)
            self.assertEqual(self.execute(command)["error"]["code"], code)
        command = self.apply_command()
        del command["expected_scene_token"]
        self.assertEqual(self.execute(command)["error"]["code"], "schema")
        self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_structural_edits_invalidate_preview_and_loaded_mapping(self):
        command = self.apply_command()
        self.collected["source_evidence"]["fingerprint"] = "c" * 64
        self.assertEqual(self.execute(command)["error"]["code"], "stale_plan")
        self.assertTrue(self.execute(self.apply_command())["ok"])
        self.collected["source_evidence"]["fingerprint"] = "d" * 64
        inspect = self.execute({"command": "face.inspect", "character_id": self.cid})["result"]
        self.assertFalse(inspect["mapping_valid"])
        self.assertEqual(inspect["conflicts"][0]["code"], "face_stale_source")

    def test_unsupported_is_visible_and_blocks_apply_only(self):
        self.collected["unsupported"] = [{"path": "key.driver", "reason": "unknown RNA"}]
        preview = self.preview()
        self.assertFalse(preview["ready_for_apply"])
        before = self.context.scene.rig_studio_profiles
        self.assertEqual(self.execute(self.apply_command())["error"]["code"], "face_unsupported")
        self.assertTrue(self.execute({"command": "face.inspect", "character_id": self.cid})["ok"])
        self.assertEqual(self.context.scene.rig_studio_profiles, before)

    def test_commit_failure_restores_store_and_scene_token(self):
        command = self.apply_command()
        before = self.context.scene.rig_studio_profiles
        with patch.object(self.adapter, "_record_scene_write", side_effect=RuntimeError("write fail")):
            self.assertEqual(self.execute(command)["error"]["code"], "host_error")
        self.assertEqual(self.context.scene.rig_studio_profiles, before)
        self.assertTrue(self.execute(command)["ok"])

    def test_saved_schema_is_validated_even_on_general_profile_update(self):
        store = core.read_store(self.context.scene.rig_studio_profiles)
        settings = copy.deepcopy(store["characters"][self.cid]["settings"])
        settings["face"] = {}
        response = self.execute(self.command("profile.update", patch={"settings": settings}))
        self.assertFalse(response["ok"])

    def test_plan_is_bound_to_character_and_renamed_basis_is_rejected(self):
        store = core.read_store(self.context.scene.rig_studio_profiles)
        other = copy.deepcopy(store["characters"][self.cid])
        other["id"] = str(uuid.uuid4())
        store["characters"][other["id"]] = other
        store["revision_high_water"][other["id"]] = other["revision"]
        self.context.scene.rig_studio_profiles = core.dumps(store)
        command = self.apply_command()
        command["character_id"] = other["id"]
        self.assertEqual(self.execute(command)["error"]["code"], "stale_plan")
        self.collected["source_evidence"]["sources"][0]["keys"] = {"reference_key": "Blink"}
        self.assertEqual(self.execute(self.command("face.mapping.preview", mapping=self.mapping))["error"]["code"],
                         "face_basis")


class FaceEvidenceContracts(unittest.TestCase):
    def test_evaluated_transform_and_driven_metadata_are_explicitly_unsupported(self):
        obj = face_fixture()
        obj.animation_data = NS(bl_rna=NS(identifier="AnimData", properties=[]),
                                drivers=[NS(data_path="location")])
        obj.data.shape_keys.animation_data = NS(bl_rna=NS(identifier="AnimData", properties=[]),
                                                drivers=[NS(data_path='key_blocks["Smile"].slider_max')])
        first = face_inventory.collect(FACE_SOURCE, objects=[obj])
        obj.matrix_world[0][1] = 3
        obj.data.shape_keys.key_blocks[1].slider_max = 3
        second = face_inventory.collect(FACE_SOURCE, objects=[obj])
        self.assertTrue(first["unsupported"])
        self.assertEqual(first["source_evidence"], second["source_evidence"])
        self.assertNotEqual(first["evaluation"], second["evaluation"])

    def test_referenced_shape_mask_membership_and_weights_invalidate_evidence(self):
        obj = face_fixture()
        obj.vertex_groups = [NS(name="Mask", index=0), NS(name="Unrelated", index=1)]
        obj.data.vertices[0].groups = [NS(group=0, weight=1.), NS(group=1, weight=.2)]
        obj.data.shape_keys.key_blocks[1].vertex_group = "Mask"
        first = face_inventory.collect(FACE_SOURCE, objects=[obj])["source_evidence"]["fingerprint"]
        obj.data.vertices[0].groups[0].weight = .0
        second = face_inventory.collect(FACE_SOURCE, objects=[obj])["source_evidence"]["fingerprint"]
        self.assertNotEqual(first, second)
        obj.data.vertices[0].groups[1].weight = .9
        self.assertEqual(second, face_inventory.collect(FACE_SOURCE, objects=[obj])["source_evidence"]["fingerprint"])


if __name__ == "__main__":
    unittest.main()

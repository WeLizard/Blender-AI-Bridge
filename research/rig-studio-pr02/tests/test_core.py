import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
import tomllib
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rig_studio import core, model


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.store = core.empty_store()
        self.store, result = core.apply(self.store, {"command": "profile.create", "name": "Нейри"})
        self.assertTrue(result["ok"], result)
        self.id = result["result"]["character_id"]

    def update(self, patch, revision=None):
        return core.apply(self.store, {"command": "profile.update", "character_id": self.id,
                                      "expected_revision": self.store["characters"][self.id]["revision"]
                                      if revision is None else revision, "patch": patch})

    def rejected(self, command, code):
        before = copy.deepcopy(self.store)
        result_store, response = core.apply(self.store, command)
        self.assertIs(result_store, self.store)
        self.assertEqual(self.store, before)
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], code, response)

    def test_no_bpy_import(self):
        result = subprocess.run([sys.executable, "-c", "import rig_studio, rig_studio.core, sys; "
                                 "assert 'bpy' not in sys.modules"], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_update_is_immutable(self):
        original = copy.deepcopy(self.store)
        candidate, response = self.update({"name": "Коля"})
        self.assertTrue(response["ok"])
        self.assertEqual(self.store, original)
        self.assertEqual(candidate["characters"][self.id]["revision"], 1)
        self.assertEqual(candidate["previous"][self.id], original["characters"][self.id])
        response["result"]["profile"]["name"] = "external change"
        self.assertEqual(candidate["characters"][self.id]["name"], "Коля")

    def test_create_does_not_alias_command_frame(self):
        frame = {"units": "meters", "up_axis": "Z", "forward_axis": "-Y", "symmetry_axis": "X"}
        candidate, response = core.apply(core.empty_store(), {"command": "profile.create", "name": "x", "frame": frame})
        self.assertTrue(response["ok"])
        frame["units"] = "bad"
        self.assertEqual(candidate["characters"][response["result"]["character_id"]]["frame"]["units"], "meters")

    def test_read_inspect_export_validate_do_not_write(self):
        for command in ({"command": "profile.read"}, {"command": "profile.read", "character_id": self.id},
                        {"command": "profile.validate", "character_id": self.id},
                        {"command": "profile.export", "character_id": self.id}, {"command": "capabilities"}):
            result_store, result = core.apply(self.store, command)
            self.assertIs(result_store, self.store)
            self.assertTrue(result["ok"], result)

    def test_profile_setup_is_journal_label_not_advertised_command(self):
        _, response = core.apply(self.store, {"command": "capabilities"})
        self.assertTrue(response["ok"], response)
        self.assertNotIn("profile.setup", response["result"]["commands"])
        journal_label = copy.deepcopy(self.store)
        journal_label["journal"][-1]["command"] = "profile.setup"
        self.assertTrue(core.validate_store(journal_label))

    def test_stale_missing_revision_and_invalid_patch(self):
        for revision, patch, code in ((1, {"name": "Дымок"}, "stale_revision"),
                                      (None, {"name": "Дымок"}, "schema"),
                                      (0, {"id": str(uuid.uuid4())}, "schema"),
                                      (0, {"name": " "}, "schema")):
            self.rejected({"command": "profile.update", "character_id": self.id,
                           "expected_revision": revision, "patch": patch}, code)

    def test_import_export_and_id_conflict(self):
        _, response = core.apply(self.store, {"command": "profile.export", "character_id": self.id})
        exported = response["result"]["profile_json"]
        candidate, response = core.apply(core.empty_store(), {"command": "profile.import", "profile_json": exported})
        self.assertTrue(response["ok"])
        self.assertEqual(candidate["characters"][self.id], self.store["characters"][self.id])
        self.rejected({"command": "profile.import", "profile_json": exported,
                       "character_id": str(uuid.uuid4()), "expected_revision": 0}, "schema")
        self.rejected({"command": "profile.import", "profile_json": exported}, "schema")
        candidate, response = core.apply(self.store, {"command": "profile.import", "profile_json": exported,
                                                     "expected_revision": 0})
        self.assertTrue(response["ok"])
        self.assertEqual(candidate["characters"][self.id]["revision"], 1)

    def test_restore_scoped_and_monotonic(self):
        self.store, result = core.apply(self.store, {"command": "profile.create", "name": "Шустрик"})
        other_id = result["result"]["character_id"]
        other = copy.deepcopy(self.store["characters"][other_id])
        self.store, _ = self.update({"name": "changed"})
        candidate, result = core.apply(self.store, {"command": "profile.restore", "character_id": self.id,
                                                   "expected_revision": 1})
        self.assertTrue(result["ok"])
        self.assertEqual(candidate["characters"][self.id]["name"], "Нейри")
        self.assertEqual(candidate["characters"][self.id]["revision"], 2)
        self.assertEqual(candidate["characters"][other_id], other)
        self.assertNotIn(self.id, candidate["previous"])
        self.store = candidate
        self.rejected({"command": "profile.restore", "character_id": self.id,
                       "expected_revision": 2}, "no_snapshot")

    def test_restore_create_deletes_only_created_character(self):
        candidate, result = core.apply(self.store, {"command": "profile.restore", "character_id": self.id,
                                                   "expected_revision": 0})
        self.assertTrue(result["ok"])
        self.assertFalse(candidate["characters"])
        self.assertFalse(candidate["previous"])
        self.assertEqual(candidate["revision_high_water"][self.id], 1)

    def test_deleted_identity_reimport_rejects_aba_across_restart_and_journal_loss(self):
        _, response = core.apply(self.store, {"command": "profile.export", "character_id": self.id})
        exported = core.loads(response["result"]["profile_json"])
        exported["name"] = "different incarnation"
        self.store, result = core.apply(self.store, {"command": "profile.restore", "character_id": self.id,
                                                   "expected_revision": 0})
        self.assertTrue(result["ok"])
        self.store["journal"] = []  # The ABA guard must not depend on bounded history.
        self.store = core.read_store(core.dumps(self.store, core.MAX_STORE_BYTES))
        self.store, result = core.apply(self.store, {"command": "profile.import", "profile_json": core.dumps(exported)})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.store["characters"][self.id]["revision"], 2)
        self.rejected({"command": "profile.update", "character_id": self.id,
                       "expected_revision": 0, "patch": {"name": "old writer"}}, "stale_revision")
        self.store, result = core.apply(self.store, {"command": "profile.restore", "character_id": self.id,
                                                   "expected_revision": 2})
        self.assertTrue(result["ok"])
        self.store = core.read_store(core.dumps(self.store, core.MAX_STORE_BYTES))
        self.store, result = core.apply(self.store, {"command": "profile.import", "profile_json": core.dumps(exported)})
        self.assertTrue(result["ok"])
        self.assertEqual(self.store["characters"][self.id]["revision"], 4)
        self.rejected({"command": "profile.update", "character_id": self.id,
                       "expected_revision": 2, "patch": {"name": "another old writer"}}, "stale_revision")

    def test_known_identity_limit_does_not_evict_tombstones(self):
        for index in range(core.MAX_KNOWN_IDS - 1):
            self.store["revision_high_water"][str(uuid.UUID(int=index + 1))] = 0
        self.rejected({"command": "profile.create", "name": "new"}, "payload_limit")
        profile = copy.deepcopy(self.store["characters"][self.id])
        profile["id"] = str(uuid.uuid4())
        self.rejected({"command": "profile.import", "profile_json": core.dumps(profile)}, "payload_limit")
        exported = core.dumps(self.store["characters"][self.id])
        self.store, response = core.apply(self.store, {"command": "profile.restore", "character_id": self.id,
                                                      "expected_revision": 0})
        self.assertTrue(response["ok"])
        candidate, response = core.apply(self.store, {"command": "profile.import", "profile_json": exported})
        self.assertTrue(response["ok"])
        self.assertEqual(len(candidate["revision_high_water"]), core.MAX_KNOWN_IDS)
        self.assertEqual(candidate["characters"][self.id]["revision"], 2)

    def test_corrupt_high_water_and_exhausted_identity_rejected(self):
        self.store["revision_high_water"][self.id] = 1
        self.rejected({"command": "profile.read"}, "schema")
        self.store["revision_high_water"][self.id] = 0
        profile_json = core.dumps(self.store["characters"][self.id])
        self.store["characters"] = {}
        self.store["previous"] = {}
        self.store["revision_high_water"][self.id] = 2**53 - 1
        self.rejected({"command": "profile.import", "profile_json": profile_json}, "revision_limit")

    def test_records_references_symmetry_and_cycle(self):
        modules = {"arm": {"id": "arm", "type": "arm", "version": 1, "landmark_ids": ["elbow"]}}
        landmarks = {"elbow": {"id": "elbow", "type": "joint", "version": 1, "position": [0, 1, 2]}}
        candidate, result = self.update({"modules": modules, "landmarks": landmarks})
        self.assertTrue(result["ok"], result)
        self.assertEqual(candidate["characters"][self.id]["modules"], modules)
        for patch, code in (({"modules": modules}, "dangling_ref"),
                            ({"modules": {"a": {"id": "a", "type": "x", "version": 1, "parent_id": "b"},
                                          "b": {"id": "b", "type": "x", "version": 1, "depends_on": ["a"]}}}, "cycle"),
                            ({"modules": {"a": {"id": "a", "type": "x", "version": 1, "mirror_id": []}}}, "dangling_ref"),
                            ({"landmarks": landmarks, "regions": {"elbow": {"id": "elbow", "type": "mask", "version": 1}}}, "duplicate_id")):
            self.rejected({"command": "profile.update", "character_id": self.id,
                           "expected_revision": 0, "patch": patch}, code)

    def test_invalid_json_schema_nonfinite_and_limits(self):
        profile = copy.deepcopy(self.store["characters"][self.id])
        bad_schema = dict(profile, schema_version=2)
        for text, code in (("{", "invalid_json"), ('{"x":1,"x":2}', "duplicate_id"),
                           ('{"x":NaN}', "nonfinite"), ('{"x":1e999}', "nonfinite"),
                           (json.dumps(bad_schema), "schema_version"),
                           (" " * (core.MAX_JSON_BYTES + 1), "payload_limit")):
            self.rejected({"command": "profile.import", "profile_json": text}, code)
        self.rejected({"command": "profile.update", "character_id": self.id, "expected_revision": 0,
                       "patch": {"settings": {"x": float("nan")}}}, "nonfinite")
        recursive = {}
        recursive["loop"] = recursive
        self.rejected(recursive, "invalid_json")
        self.rejected({"command": "opaque.exec", "code": "print(1)"}, "unknown_command")

    def test_frame_and_deep_hierarchy(self):
        self.rejected({"command": "profile.update", "character_id": self.id, "expected_revision": 0,
                       "patch": {"frame": {"units": "meters", "up_axis": "Z", "forward_axis": "-Z", "symmetry_axis": "X"}}}, "schema")
        modules = {str(i): {"id": str(i), "type": "chain", "version": 1,
                            "parent_id": str(i - 1) if i else None} for i in range(1100)}
        _, result = self.update({"modules": modules})
        self.assertTrue(result["ok"], result)

    def test_export_target_and_bone_names_are_settings_only(self):
        for target in core.EXPORT_TARGETS:
            candidate, result = self.update({"export_target": target, "settings": {"bone_names": {
                "arm.L.elbow": "Custom_Elbow_Left", "root": "MyRoot"}}})
            self.assertTrue(result["ok"], result)
            profile = candidate["characters"][self.id]
            self.assertEqual(profile["export_target"], target)
            self.assertEqual(profile["settings"]["bone_names"]["arm.L.elbow"], "Custom_Elbow_Left")
            self.assertEqual(profile["modules"], {})
            self.assertEqual(core.read_store(core.dumps(candidate, core.MAX_STORE_BYTES)), candidate)
        for patch in ({"export_target": "unsupported"}, {"settings": {"bone_names": []}},
                      {"settings": {"bone_names": {"root": " "}}}):
            self.rejected({"command": "profile.update", "character_id": self.id,
                           "expected_revision": 0, "patch": patch}, "schema")
        candidate, result = core.apply(core.empty_store(), {"command": "profile.create", "name": "x", "export_target": "godot"})
        self.assertTrue(result["ok"])
        self.assertEqual(candidate["characters"][result["result"]["character_id"]]["export_target"], "godot")

    def test_journal_bounded_no_recursive_history(self):
        for i in range(105):
            self.store, result = self.update({"name": str(i)})
            self.assertTrue(result["ok"])
        self.assertEqual(len(self.store["journal"]), 100)
        self.assertNotIn("previous", self.store["previous"][self.id])
        self.assertNotIn("patch", self.store["journal"][0])
        reloaded = core.read_store(core.dumps(self.store, core.MAX_STORE_BYTES))
        self.assertEqual(reloaded, self.store)

    def test_corrupt_store_rejected_without_mutation(self):
        self.store["previous"][self.id] = dict(self.store["characters"][self.id], id=str(uuid.uuid4()))
        self.rejected({"command": "profile.read"}, "schema")

    def test_typed_model_contract_and_body_height(self):
        digest = "a" * 64
        source_id = str(uuid.uuid4())
        model = {"version": 1, "source": {"objects": [{"uuid": source_id, "role": "body",
                  "topology_hash": digest, "positions_hash": digest, "matrix_hash": digest}],
                  "fingerprint": digest, "unit_scale_m": 0.01, "up_axis": "-Y"},
                 "height": {"minimum_m": -0.25, "maximum_m": 0.75, "measured_m": 1.0},
                 "target_height_m": None}
        candidate, result = self.update({"settings": {"model": model}})
        self.assertTrue(result["ok"], result)
        self.assertEqual(candidate["characters"][self.id]["settings"]["model"], model)
        for changed, code in (({"target_height_m": -1}, "schema"),
                              ({"source": dict(model["source"], objects=model["source"]["objects"] * 2)},
                               "duplicate_id"),
                              ({"source": dict(model["source"], objects=[dict(
                                  model["source"]["objects"][0], role="other")])}, "schema")):
            invalid = dict(model, **changed)
            self.rejected({"command": "profile.update", "character_id": self.id,
                           "expected_revision": 0, "patch": {"settings": {"model": invalid}}}, code)


class ExtensionTests(unittest.TestCase):
    def test_nested_addon_modules_are_included(self):
        from scripts import build_extension

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "scripts").mkdir()
            package = root / "rig_studio"
            nested = package / "suggest"
            nested.mkdir(parents=True)
            for name in ("__init__.py", "README.md", "LICENSE"):
                (root / name).write_text(name, encoding="utf-8")
            (root / "blender_manifest.toml").write_text('version = "0.2.3"\n', encoding="utf-8")
            (package / "core.py").write_text("CORE = True\n", encoding="utf-8")
            (nested / "__init__.py").write_text("", encoding="utf-8")
            (nested / "skintokens.py").write_text("SUGGEST = True\n", encoding="utf-8")
            hidden = package / ".studio-cache"
            hidden.mkdir()
            (hidden / "scratch.py").write_text("", encoding="utf-8")
            with patch.object(build_extension, "__file__", str(root / "scripts" / "build_extension.py")):
                output = build_extension.build(root / "out")
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
            self.assertIn("rig_studio/suggest/__init__.py", names)
            self.assertIn("rig_studio/suggest/skintokens.py", names)
            self.assertNotIn("rig_studio/.studio-cache/scratch.py", names)

    def test_source_uuid_conflicts_are_scoped(self):
        first, unrelated = str(uuid.uuid4()), str(uuid.uuid4())

        class FakeObject(dict):
            def __init__(self, name, source_id):
                super().__init__(rig_studio_source_uuid=source_id)
                self.name = name

        objects = [FakeObject("body", first), FakeObject("other A", unrelated),
                   FakeObject("other B", unrelated)]
        fake_bpy = SimpleNamespace(data=SimpleNamespace(objects=objects))
        with patch.dict(sys.modules, {"bpy": fake_bpy}):
            self.assertIs(model._uuid_map({first})[first], objects[0])
            with self.assertRaises(core.StudioError) as error:
                model._uuid_map({unrelated})
            self.assertEqual(error.exception.code, "duplicate_id")
            objects.append(FakeObject("body copy", first))
            with self.assertRaises(core.StudioError) as error:
                model._uuid_map({first})
            self.assertEqual(error.exception.code, "duplicate_id")

    def test_deterministic_zip_and_standalone_contents(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            command = [sys.executable, str(root / "scripts" / "build_extension.py"), "--outdir", temp]
            subprocess.run(command, check=True, capture_output=True)
            version = tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8"))["version"]
            output = Path(temp) / f"rig_studio-{version}.zip"
            first = hashlib.sha256(output.read_bytes()).hexdigest()
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(first, hashlib.sha256(output.read_bytes()).hexdigest())
            with zipfile.ZipFile(output) as archive:
                self.assertIn("blender_manifest.toml", archive.namelist())
                self.assertIn("LICENSE", archive.namelist())
                self.assertIn("__init__.py", archive.namelist())
                self.assertIn("rig_studio/core.py", archive.namelist())
                self.assertIn("rig_studio/model.py", archive.namelist())
                self.assertIn("rig_studio/workspace.py", archive.namelist())
                self.assertFalse(any("tests" in name or ".studio-cache" in name for name in archive.namelist()))


if __name__ == "__main__":
    unittest.main()

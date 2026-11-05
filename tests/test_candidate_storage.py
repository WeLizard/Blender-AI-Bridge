"""Portable owned configuration and pinned candidate lifecycle regressions."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

TOOLS = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools"


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        parent = types.ModuleType("storage_fixture")
        parent.__path__ = [str(TOOLS.parent)]
        sys.modules["storage_fixture"] = parent
        package = types.ModuleType("storage_fixture.tools")
        package.__path__ = [str(TOOLS)]
        contract = types.ModuleType("storage_fixture.tools.contract")
        contract._request = lambda: "request"
        contract._error = lambda code, message: {"error": code, "message": message}
        contract._result = lambda value: value
        vision = types.ModuleType("storage_fixture.tools.vision_contract")
        vision.envelope = lambda request, status, data, content: data
        fake = types.SimpleNamespace(utils=types.SimpleNamespace(
            user_resource=lambda kind: str(self.root / "config")))
        self.modules = patch.dict(sys.modules, {"storage_fixture.tools": package,
            "storage_fixture.tools.contract": contract, "storage_fixture.tools.vision_contract": vision, "bpy": fake})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.env = patch.dict(os.environ)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("BLENDER_AI_BRIDGE_CANDIDATE_ROOT", None)
        spec = importlib.util.spec_from_file_location("storage_fixture.tools.candidate_tasks", TOOLS / "candidate_tasks.py")
        self.tasks = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.tasks
        spec.loader.exec_module(self.tasks)
        from s3_test_support import install_principal
        install_principal(self,"storage_fixture")
        self.config = self.tasks.candidate_config
        self.tasks.worker_admission.GUARDS.clear()
        self.tasks.worker_admission.register("candidate", self.tasks._blocker)

    def configure(self, name="A"):
        value = str(self.root / name)
        self.config.set_root(value)
        return Path(value)

    def test_missing_empty_and_relative_configuration_refuse(self):
        for value in (None, "", "relative", "relative/folder"):
            if value is not None:
                os.environ[self.tasks.ROOT_ENV] = value
            with self.assertRaises(self.tasks.Refusal) as error:
                self.tasks.store()
            self.assertEqual(error.exception.code, "CONFIG_REQUIRED")

    def test_owned_config_persists_without_user_preferences(self):
        sentinel = self.root / "config" / "userpref.blend"
        sentinel.parent.mkdir()
        sentinel.write_bytes(b"other addon preferences must survive")
        chosen = self.configure()
        self.assertEqual(self.tasks.store().root, chosen.resolve())
        document = json.loads(self.config.config_path().read_text())
        self.assertEqual(document, {"version": 1, "candidate_storage_root": str(chosen)})
        self.assertEqual(sentinel.read_bytes(), b"other addon preferences must survive")
        self.assertEqual(self.config.get_root(), str(chosen))

    def test_explicit_invalid_environment_does_not_fall_back(self):
        self.configure()
        for value in ("", "relative"):
            os.environ[self.tasks.ROOT_ENV] = value
            with self.assertRaises(self.tasks.Refusal) as error:
                self.tasks.store()
            self.assertEqual(error.exception.code, "CONFIG_REQUIRED")
        os.environ[self.tasks.ROOT_ENV] = str(self.root / "override")
        self.assertEqual(self.tasks.store().root, (self.root / "override").resolve())

    @unittest.skipUnless(os.name == "nt", "Native Windows path semantics")
    def test_native_other_drive_is_accepted_without_creating_it(self):
        with self.assertRaises(ValueError):
            self.config.absolute_root("//relative")
        # Test native UNC syntax without contacting a nonexistent network share.
        native_unc = Path("//server/share/candidates")
        with patch.object(Path, "resolve", return_value=native_unc):
            self.assertEqual(self.config.absolute_root(str(native_unc)), native_unc)
        os.environ[self.tasks.ROOT_ENV] = "C:/portable-candidate-test"
        self.assertEqual(self.tasks._storage_root(), Path("C:/portable-candidate-test").resolve())

    def test_corrupt_or_unknown_config_is_not_overwritten(self):
        path = self.config.config_path()
        path.parent.mkdir()
        for content in ('not json', '{"version":99,"candidate_storage_root":""}'):
            path.write_text(content)
            with self.assertRaises(ValueError):
                self.config.set_root(str(self.root / "A"))
            self.assertEqual(path.read_text(), content)

    def test_pinned_store_serves_guard_and_tick_after_override_change(self):
        self.configure()
        db = self.tasks.store()
        record, _ = db.reserve("translate", "key", {})
        record["state"] = "running"
        db.write(record)
        os.environ[self.tasks.ROOT_ENV] = str(self.root / "B")
        with self.assertRaises(self.tasks.Refusal) as error:
            self.tasks.store()
        self.assertEqual(error.exception.code, "CONFIG_CHANGED_RESTART_REQUIRED")
        self.assertIn(record["job_id"], self.tasks._blocker())
        self.tasks.ACTIVE[record["job_id"]] = {"owned": True}
        with patch.object(self.tasks, "_refresh") as refresh:
            self.tasks.tick()
            self.assertIs(refresh.call_args.args[0], db)
        with patch.object(self.tasks, "_reap") as reap:
            self.tasks.shutdown()
            reap.assert_called_once()
        self.assertEqual(db.read(record["job_id"])["state"], "failed")
        self.assertFalse((self.root / "B").exists())

    def test_setting_refuses_unresolved_persisted_root_before_session_pin(self):
        chosen = self.configure()
        db = self.tasks.journal.Store(chosen)
        db.reserve("translate", "key", {})
        with self.assertRaises(ValueError):
            self.config.set_root(str(self.root / "B"))
        self.assertEqual(self.config.get_root(), str(chosen))
        self.assertFalse((self.root / "B").exists())

    def test_setting_refuses_active_worker_and_pinned_unresolved_root(self):
        chosen = self.configure()
        db = self.tasks.store()
        self.tasks.ACTIVE["owned"] = {}
        with self.assertRaises(ValueError):
            self.configure("B")
        self.tasks.ACTIVE.clear()
        db.reserve("translate", "key", {})
        with self.assertRaises(ValueError):
            self.configure("B")
        self.assertEqual(self.config.get_root(), str(chosen))

    def test_child_temporary_environment_is_inside_job(self):
        self.configure()
        db = self.tasks.store()
        record, _ = db.reserve("translate", "key", {})
        record["creator"]=self.tasks.client_context.snapshot()
        self.tasks.bpy.app = types.SimpleNamespace(binary_path="test-blender")
        process = Mock(pid=123)
        reader = Mock()
        with patch.object(self.tasks.subprocess, "Popen", return_value=process) as launch, \
                patch.object(self.tasks.threading, "Thread", return_value=reader):
            self.tasks._launch(db, record)
        expected = db.directory(record["job_id"]) / "tmp"
        self.assertTrue(expected.is_dir())
        self.assertEqual({launch.call_args.kwargs["env"][k] for k in ("TEMP", "TMP", "TMPDIR")}, {str(expected)})
        self.assertEqual(len(list(db.records())), 1)

    def test_idle_root_change_requires_restart_after_pin(self):
        self.configure()
        self.tasks.store()
        chosen = self.configure("B")
        with self.assertRaises(self.tasks.Refusal) as error:
            self.tasks.store()
        self.assertEqual(error.exception.code, "CONFIG_CHANGED_RESTART_REQUIRED")
        self.assertEqual(self.config.get_root(), str(chosen))


if __name__ == "__main__":
    unittest.main()

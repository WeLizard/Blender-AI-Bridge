"""Heavy admission follows process ownership, never an early receipt or label."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools"


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        parent = types.ModuleType("ownership_fixture")
        parent.__path__ = [str(ROOT.parent)]
        sys.modules["ownership_fixture"] = parent
        package = types.ModuleType("ownership_fixture.tools")
        package.__path__ = [str(ROOT)]
        contract = types.ModuleType("ownership_fixture.tools.contract")
        contract._request = lambda: "request"
        contract._result = lambda data: data
        contract._error = lambda *args: {"error": args[0]}
        render = types.ModuleType("ownership_fixture.tools.render")
        render._scene_revision = lambda: "revision"
        vision = types.ModuleType("ownership_fixture.tools.vision_contract")
        vision.envelope = lambda request, status, data, content: data
        modules = {"ownership_fixture.tools": package, "ownership_fixture.tools.contract": contract,
                   "ownership_fixture.tools.render": render, "ownership_fixture.tools.vision_contract": vision,
                   "bpy": types.SimpleNamespace()}
        self.modules = patch.dict(sys.modules, modules)
        self.modules.start()
        self.addCleanup(self.modules.stop)
        spec = importlib.util.spec_from_file_location("ownership_fixture.tools.render_jobs", ROOT / "render_jobs.py")
        self.jobs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.jobs)
        from s3_test_support import install_principal
        install_principal(self,"ownership_fixture")
        self.jobs.JOB_ROOT = Path(self.tmp.name)

    def record(self, **extra):
        record = {"job_id": "a"*16, "status": "running", "pid": 123, "creator":self.jobs.client_context.snapshot(), **extra}
        self.jobs._job_path(record["job_id"]).mkdir()
        self.jobs._create_record(record)
        return record

    def attach(self, process):
        identifier="a"*16
        row=self.jobs._read_record(identifier)
        process._bridge_legacy_writer={'job_id':identifier,'root':str(self.jobs.JOB_ROOT.resolve()),
            'writer_host_epoch':row['writer_host_epoch'],'creator':row['creator'],'compat_identity':row['compat_identity']}
        self.jobs.ACTIVE[identifier]=process
        return process

    def test_live_owned_child_blocks_even_with_terminal_record(self):
        self.record(status="timeout")
        self.jobs.ACTIVE["a"*16] = types.SimpleNamespace(poll=lambda: None)
        self.assertIsNotNone(self.jobs._admission_blocker())

    def test_timeout_waits_kills_and_reaps_before_releasing_slot(self):
        events = []
        class Process:
            returncode = None
            def poll(self): return self.returncode
            def terminate(self): events.append("terminate")
            def kill(self): events.append("kill")
            def wait(self, timeout):
                events.append("wait")
                if events.count("wait") == 1:
                    raise subprocess.TimeoutExpired("a"*16, timeout)
                self.returncode = -9
                return -9
        process = Process()
        row=self.record(deadline=1, timeout_seconds=1)
        self.attach(process)
        record = self.jobs._refresh(row)
        self.assertEqual(events, ["terminate", "wait", "kill", "wait", "wait"])
        self.assertEqual(record["status"], "timeout")
        self.assertEqual(process.returncode, -9)
        self.assertIsNone(self.jobs._admission_blocker())

    def test_receipt_without_owned_handle_cannot_release_slot_or_cancel(self):
        record = self.record()
        (self.jobs._job_path("a"*16) / "result.json").write_text(json.dumps({"ok": True}))
        self.assertEqual(self.jobs._refresh(record)["status"], "running")
        self.assertEqual(self.jobs.cancel_render_job("a"*16)["error"], "CAPABILITY_UNAVAILABLE")
        self.assertIsNotNone(self.jobs._admission_blocker())

    def test_unconfirmed_exit_after_kill_keeps_admission_blocked(self):
        class Process:
            def poll(self): return None
            def terminate(self): pass
            def kill(self): pass
            def wait(self, timeout): raise subprocess.TimeoutExpired("a"*16, timeout)
        row=self.record(deadline=1)
        self.attach(Process())
        record = self.jobs._refresh(row)
        self.assertEqual(record["status"], "running")
        self.assertNotIn("finished_at", record)
        self.assertIsNotNone(self.jobs._admission_blocker())


if __name__ == "__main__":
    unittest.main()

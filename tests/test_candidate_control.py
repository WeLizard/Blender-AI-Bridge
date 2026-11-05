"""Candidate control regressions: real journal/handlers, explicit bpy doubles.

RealProcessTests additionally starts an owned Python child, not Blender. Nothing
loads user preferences, opens an authoring project or contacts another service.
"""
import ast
from contextlib import nullcontext
import importlib
import json
import os
from pathlib import Path
import subprocess
import signal
import traceback
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools"


class Process:
    def __init__(self, code=None):
        self.returncode = code
        self.events = []
        self.pid = 123456
        self.fail_signal = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.events.append("terminate")
        if self.fail_signal:
            raise PermissionError("stop denied")

    def kill(self):
        self.events.append("kill")
        if self.fail_signal:
            raise PermissionError("stop denied")

    def wait(self, timeout):
        self.events.append(("wait", timeout))
        if self.returncode is None:
            raise subprocess.TimeoutExpired("owned fixture", timeout)
        return self.returncode


class Reader:
    def __init__(self, alive=False):
        self.alive = alive
        self.waits = []

    def join(self, timeout):
        self.waits.append(timeout)

    def is_alive(self):
        return self.alive


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        parent_name = "baib_control_fixture_" + uuid.uuid4().hex
        parent = types.ModuleType(parent_name)
        parent.__path__ = [str(ROOT.parent)]
        sys.modules[parent_name] = parent
        self.addCleanup(sys.modules.pop, parent_name, None)
        name = parent_name + ".tools"
        package = types.ModuleType(name)
        package.__path__ = [str(ROOT)]
        contract = types.ModuleType(name + ".contract")
        contract._request = lambda: "fixture-request"
        contract._error = lambda code, message: {"error": code, "message": message}
        contract._result = lambda result: result
        vision = types.ModuleType(name + ".vision_contract")
        vision.envelope = lambda request, status, data, content: data
        bpy = types.SimpleNamespace(
            context=types.SimpleNamespace(scene=types.SimpleNamespace(as_pointer=lambda: 123)),
            data=types.SimpleNamespace(filepath="", is_dirty=True))
        modules = patch.dict(sys.modules, {name: package, name + ".contract": contract,
                        name + ".vision_contract": vision, "bpy": bpy})
        modules.start()
        self.addCleanup(modules.stop)
        self.tasks = importlib.import_module(name + ".candidate_tasks")
        self.control = self.tasks.candidate_control
        environment = patch.dict(os.environ, {self.tasks.ROOT_ENV: str(self.root / "journal")})
        environment.start()
        self.addCleanup(environment.stop)
        from s3_test_support import install_principal,stamp_store
        install_principal(self,parent_name)
        self.db = self.tasks.store()
        stamp_store(self,self.db,self.tasks.client_context)
        self.clock = patch.object(self.control.time, "monotonic", return_value=100.)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_exited_child_with_draining_reader_never_blocks_cancel(self):
        record = self.job(code=0)
        owned = self.tasks.ACTIVE[record["job_id"]]
        owned["reader"].alive = True
        result = self.tasks.candidate_cancel(job_id=record["job_id"])
        self.assertEqual(result["cancellation_outcome"], "pending")
        self.assertFalse(any(event[0] == "wait" and event[1] > 0 for event in owned["process"].events if isinstance(event, tuple)))
        self.assertFalse(any(wait > 0 for wait in owned["reader"].waits))
        self.assertEqual(self.db.read(record["job_id"])["state"], "running")
        self.assertIn(record["job_id"], self.tasks.ACTIVE)

    def job(self, status="running", owned=True, code=None):
        record, _ = self.db.reserve("translate", uuid.uuid4().hex,
            {"source_token": "token", "target": "Cube", "delta_xyz": [1., 0., 0.]})
        record.update(state=status, verdict="not_verified", target="Cube", delta_xyz=[1., 0., 0.],
                      source={"epoch": self.tasks.EPOCH}, pid=999999,
                      job_secret="do-not-expose", before={"private_mesh": "do-not-expose"},
                      output_path="private-output", nonce="private-nonce")
        self.db.write(record)
        if owned:
            self.tasks.ACTIVE[record["job_id"]] = {
                "process": Process(code), "reader": Reader(), "deadline": 1000.}
        return record

    def cancel(self, record):
        return self.tasks.candidate_cancel(job_id=record["job_id"])

    def status(self, record):
        return self.tasks.candidate_status(job_id=record["job_id"])


class CancelTests(Fixture):
    def test_nonblocking_cancel_then_durable_exit(self):
        record = self.job()
        owned = self.tasks.ACTIVE[record["job_id"]]
        result = self.cancel(record)
        self.assertEqual(result["state"], "cancelling")
        self.assertEqual(result["cancellation_outcome"], "pending")
        self.assertEqual(owned["process"].events, ["terminate"])
        self.assertEqual(owned["reader"].waits, [])
        self.assertTrue(self.tasks._blocker())
        owned["process"].returncode = -15
        result = self.status(record)
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(result["verdict"], "not_verified")
        self.assertEqual(owned["process"].events[-1], ("wait", 0))
        self.assertEqual(owned["reader"].waits, [0])
        self.assertFalse(self.tasks.ACTIVE)
        self.assertIsNone(self.tasks._blocker())
        self.assertEqual(self.db.read(record["job_id"])["state"], "cancelled")

    def test_repeated_request_sends_one_terminate_and_one_kill(self):
        record = self.job()
        process = self.tasks.ACTIVE[record["job_id"]]["process"]
        for _ in range(3):
            self.assertEqual(self.cancel(record)["state"], "cancelling")
        self.assertEqual(process.events, ["terminate"])
        self.now.return_value = 104.
        for _ in range(3):
            self.assertEqual(self.cancel(record)["state"], "cancelling")
        self.assertEqual(process.events, ["terminate", "kill"])
        self.now.return_value = 120.
        self.assertEqual(self.status(record)["cancel_phase"], "stop_unconfirmed")
        self.assertTrue(self.tasks._blocker())
        self.assertEqual(process.events, ["terminate", "kill"])

    def test_log_reader_holds_admission_after_process_exit(self):
        record = self.job()
        owned = self.tasks.ACTIVE[record["job_id"]]
        self.cancel(record)
        owned["process"].returncode = -15
        owned["reader"].alive = True
        self.now.return_value = 120.
        self.assertEqual(self.status(record)["cancel_phase"], "draining_log")
        self.assertTrue(self.tasks._blocker())
        self.assertEqual(owned["reader"].waits, [0])
        owned["reader"].alive = False
        self.assertEqual(self.status(record)["state"], "cancelled")

    def test_failed_initial_journal_write_never_signals(self):
        record = self.job()
        process = self.tasks.ACTIVE[record["job_id"]]["process"]
        with patch.object(self.db, "write", side_effect=OSError("disk denied")):
            self.assertEqual(self.cancel(record)["error"], "INTEGRITY_ERROR")
        self.assertEqual(process.events, [])
        self.assertEqual(self.db.read(record["job_id"])["state"], "running")
        self.assertTrue(self.tasks._blocker())

    def test_final_journal_failure_keeps_handle_then_retry_finishes(self):
        record = self.job()
        owned = self.tasks.ACTIVE[record["job_id"]]
        self.cancel(record)
        owned["process"].returncode = -15
        with patch.object(self.db, "write", side_effect=OSError("disk denied")):
            self.assertEqual(self.status(record)["error"], "INTEGRITY_ERROR")
        self.assertIn(record["job_id"], self.tasks.ACTIVE)
        self.assertEqual(self.db.read(record["job_id"])["state"], "cancelling")
        self.assertEqual(self.status(record)["state"], "cancelled")
        self.assertNotIn(record["job_id"], self.tasks.ACTIVE)

    def test_lost_handle_never_signals_stored_pid(self):
        record = self.job(owned=False)
        with patch("os.kill") as kill, patch.object(self.tasks, "_launch") as launch:
            self.assertEqual(self.cancel(record)["error"], "OWNERSHIP_UNKNOWN")
            kill.assert_not_called()
            launch.assert_not_called()
        self.assertEqual(self.db.read(record["job_id"])["state"], "interrupted")
        self.assertTrue(self.tasks._blocker())

    def test_reload_pending_cancel_is_unknown_not_cancelled(self):
        record = self.job()
        self.cancel(record)
        self.tasks.ACTIVE.clear()  # Simulated loss of Popen, no actual child here.
        self.tasks.invalidate()
        result = self.status(record)
        self.assertEqual(result["state"], "interrupted")
        self.assertEqual(result["cancel_phase"], "ownership_unknown")
        self.assertFalse(result["source_session_matches"])
        self.assertTrue(self.tasks._blocker())

    def test_cancelled_replay_after_reload_has_no_effect(self):
        record = self.job()
        process = self.tasks.ACTIVE[record["job_id"]]["process"]
        self.cancel(record)
        process.returncode = -15
        self.status(record)
        self.tasks.invalidate()
        self.tasks._STORE = None
        before = self.db.path(record["job_id"]).read_bytes()
        result = self.cancel(record)
        self.assertEqual(result["cancellation_outcome"], "cancelled")
        self.assertEqual(self.db.path(record["job_id"]).read_bytes(), before)

    def test_completion_already_observed_is_not_relabelled_cancelled(self):
        record = self.job(code=0)
        process = self.tasks.ACTIVE[record["job_id"]]["process"]
        result = {"candidate_sha256": "hash", "measurement": {"verified": True}}
        with patch.object(self.tasks, "_validate_result", return_value=(result, "report")):
            response = self.cancel(record)
        self.assertEqual(response["state"], "verified")
        self.assertEqual(response["cancellation_outcome"], "already_finished")
        self.assertNotIn("terminate", process.events)
        self.assertFalse(self.db.read(record["job_id"]).get("cancel_requested"))

    def test_cancel_intent_wins_later_zero_exit_without_certification(self):
        record = self.job()
        process = self.tasks.ACTIVE[record["job_id"]]["process"]
        self.cancel(record)
        process.returncode = 0
        with patch.object(self.tasks, "_validate_result") as verify:
            self.assertEqual(self.status(record)["state"], "cancelled")
            verify.assert_not_called()

    def test_finished_tasks_and_output_artifacts_are_unchanged(self):
        for status in ("verified", "accepted", "rejected", "failed"):
            with self.subTest(status=status):
                record = self.job(status=status, owned=False)
                path = self.db.directory(record["job_id"]) / "candidate.blend"
                path.write_bytes(b"completed candidate")
                before = self.db.path(record["job_id"]).read_bytes()
                self.assertEqual(self.cancel(record)["cancellation_outcome"], "already_finished")
                self.assertEqual(self.db.path(record["job_id"]).read_bytes(), before)
                self.assertEqual(path.read_bytes(), b"completed candidate")

    def test_preparing_interrupted_and_publication_are_not_cancellable(self):
        for status in ("preparing", "interrupted", "publishing"):
            with self.subTest(status=status):
                record = self.job(status=status, owned=False)
                self.assertIn(self.cancel(record)["error"], {"OWNERSHIP_UNKNOWN", "NOT_CANCELLABLE"})
                self.assertEqual(self.db.read(record["job_id"])["state"], status)

    def test_internal_accept_id_is_not_a_worker_target(self):
        record, _ = self.db.reserve("accept", "intent", {"job_id": "a" * 32})
        self.assertEqual(self.cancel(record)["error"], "INVALID_INPUT")

    def test_cancelled_or_pending_job_cannot_be_accepted(self):
        record = self.job()
        self.cancel(record)
        with patch.object(self.tasks, "_validate_result") as verify, patch.object(self.tasks.os, "link") as link:
            result = self.tasks.candidate_accept(job_id=record["job_id"],
                expected_result_sha256="fake", output_path=str(self.root / "new.blend"), operation_key="accept")
            self.assertEqual(result["error"], "NOT_VERIFIED")
            verify.assert_not_called()
            link.assert_not_called()

    def test_translate_retry_returns_cancelled_without_launch_or_source_access(self):
        record = self.job()
        self.cancel(record)
        self.tasks.ACTIVE[record["job_id"]]["process"].returncode = -15
        self.status(record)
        self.tasks.TOKENS.clear()
        with patch.object(self.tasks, "_launch") as launch, patch.object(self.tasks.state, "collect") as collect:
            result = self.tasks.candidate_translate(**record["payload"], operation_key=record["operation_key"])
            self.assertEqual(result["state"], "cancelled")
            launch.assert_not_called()
            collect.assert_not_called()

    def test_cancel_does_not_require_current_source_to_match(self):
        record = self.job()
        self.tasks.invalidate()
        with patch.object(self.tasks, "_source", side_effect=AssertionError("must not read source")):
            self.assertEqual(self.cancel(record)["state"], "cancelling")

    def test_signal_errors_do_not_free_admission(self):
        record = self.job()
        self.tasks.ACTIVE[record["job_id"]]["process"].fail_signal = True
        self.assertEqual(self.cancel(record)["cancel_phase"], "signal_failed")
        self.now.return_value = 104.
        self.assertEqual(self.status(record)["cancel_phase"], "signal_failed")
        self.assertTrue(self.tasks._blocker())

    def test_changed_storage_refuses_new_cancel_but_timer_services_old_store(self):
        record = self.job()
        self.cancel(record)
        self.tasks.ACTIVE[record["job_id"]]["process"].returncode = -15
        with patch.dict(os.environ, {self.tasks.ROOT_ENV: str(self.root / "other")}):
            self.assertEqual(self.cancel(record)["error"], "CONFIG_CHANGED_RESTART_REQUIRED")
            self.tasks.tick()
        self.assertEqual(self.db.read(record["job_id"])["state"], "cancelled")
        self.assertFalse((self.root / "other").exists())

    def test_cancel_final_write_failure_tick_never_waits_and_keeps_admission(self):
        record = self.job()
        self.cancel(record)
        owned = self.tasks.ACTIVE[record["job_id"]]
        owned["process"].returncode = -15
        with patch.object(self.db, "write", side_effect=OSError("disk write failure")):
            self.tasks.tick()
        self.assertIn(record["job_id"], self.tasks.ACTIVE)
        self.assertTrue(self.tasks._blocker())
        self.assertFalse(any(event[0] == "wait" and event[1] > 0 for event in owned["process"].events if isinstance(event, tuple)))
        self.assertFalse(any(wait > 0 for wait in owned["reader"].waits))
        self.tasks.tick()
        self.assertEqual(self.db.read(record["job_id"])["state"], "cancelled")
        self.assertNotIn(record["job_id"], self.tasks.ACTIVE)

    def test_tick_stop_error_keeps_process_handle(self):
        record = self.job()
        self.db.path(record["job_id"]).write_text("corrupt")
        with patch.object(self.tasks, "_reap", side_effect=subprocess.TimeoutExpired("owned", 3)):
            self.assertEqual(self.tasks.tick(), .25)
        self.assertIn(record["job_id"], self.tasks.ACTIVE)
        self.assertTrue(self.tasks._blocker())

    def test_shutdown_error_keeps_handle(self):
        record = self.job()
        with patch.object(self.tasks, "_reap", side_effect=OSError("cannot stop")):
            with self.assertRaises(OSError):
                self.tasks.shutdown()
        self.assertIn(record["job_id"], self.tasks.ACTIVE)

    def test_shutdown_preserves_cancelled_semantics(self):
        record = self.job()
        self.cancel(record)
        self.tasks.ACTIVE[record["job_id"]]["process"].returncode = -15
        self.tasks.shutdown()
        self.assertEqual(self.db.read(record["job_id"])["state"], "cancelled")
        self.assertFalse(self.tasks.ACTIVE)

    def test_owned_child_blocks_even_if_record_is_terminal(self):
        record = self.job(status="failed")
        self.assertTrue(self.tasks._blocker())
        with self.assertRaises(self.tasks.Refusal):
            self.tasks._admit()
        self.assertIn(record["job_id"], self.tasks.ACTIVE)

    def test_terminal_receipt_with_live_child_is_not_false_already_finished(self):
        record = self.job(status="failed")
        self.assertEqual(self.cancel(record)["error"], "INTEGRITY_ERROR")
        self.assertTrue(self.tasks._blocker())

    def test_invalid_job_id_cannot_name_a_pid_or_path(self):
        for job_id in (123456, "../outside", "g" * 32, "a" * 33):
            with self.subTest(job_id=job_id):
                self.assertEqual(self.tasks.candidate_cancel(job_id=job_id)["error"], "INVALID_INPUT")

    def test_cancelled_record_cannot_hide_owned_live_child(self):
        record = self.job(status="cancelled")
        self.assertEqual(self.status(record)["error"], "INTEGRITY_ERROR")
        self.assertTrue(self.tasks._blocker())

    def test_successful_final_write_then_retained_handle_is_settled(self):
        record = self.job(status="cancelled", code=-15)
        self.assertEqual(self.status(record)["state"], "cancelled")
        self.assertFalse(self.tasks.ACTIVE)


class ListTests(Fixture):
    def test_page_only_translation_ids_without_sensitive_fields(self):
        records = [self.job(status="failed", owned=False) for _ in range(5)]
        self.db.reserve("accept", "accept", {"job_id": records[0]["job_id"]})
        expected = sorted(record["job_id"] for record in records)
        actual = []
        cursor = ""
        for _ in range(4):
            page = self.tasks.candidate_list(limit=2, after_job_id=cursor)
            self.assertFalse(page["consistent_snapshot"])
            self.assertFalse(page["results_revalidated"])
            actual.extend(item["job_id"] for item in page["items"])
            serialized = json.dumps(page)
            for forbidden in ("do-not-expose", "private-output", "private-nonce", "999999", "payload", "operation_key"):
                self.assertNotIn(forbidden, serialized)
            if not page["has_more"]:
                break
            cursor = page["next_after_job_id"]
        self.assertEqual(actual, expected)

    def test_empty_page_and_cursor_after_last(self):
        self.assertEqual(self.tasks.candidate_list()["items"], [])
        self.job(status="failed", owned=False)
        page = self.tasks.candidate_list(after_job_id="f" * 32)
        self.assertFalse(page["has_more"])
        self.assertEqual(page["items"], [])

    def test_invalid_limit_and_cursor(self):
        for limit in (True, 0, 51, 1.5, "20"):
            self.assertEqual(self.tasks.candidate_list(limit=limit)["error"], "INVALID_INPUT")
        for cursor in (1, "../other", "A" * 32):
            self.assertEqual(self.tasks.candidate_list(after_job_id=cursor)["error"], "INVALID_INPUT")

    def test_listing_does_not_refresh_running_or_claim_verification(self):
        record = self.job(owned=False)
        before = self.db.path(record["job_id"]).read_bytes()
        with patch.object(self.tasks, "_refresh", side_effect=AssertionError("no refresh")):
            page = self.tasks.candidate_list()
        self.assertEqual(page["items"][0]["state"], "running")
        self.assertFalse(page["items"][0]["process_owned"])
        self.assertEqual(self.db.path(record["job_id"]).read_bytes(), before)

    def test_old_source_epoch_is_explicit(self):
        self.job(status="cancelled", owned=False)
        self.tasks.invalidate()
        page = self.tasks.candidate_list()
        self.assertFalse(page["items"][0]["source_session_matches"])
        self.assertEqual(page["items"][0]["state"], "cancelled")

    def test_tampered_record_is_not_silently_skipped(self):
        record = self.job(status="failed", owned=False)
        p = self.db.path(record["job_id"])
        p.write_bytes(p.read_bytes().replace(b'"failed"', b'"accepted"'))
        self.assertEqual(self.tasks.candidate_list()["error"], "INTEGRITY_ERROR")

    def test_scan_and_byte_budgets(self):
        self.job(status="failed", owned=False)
        with patch.object(self.control, "MAX_DIRECTORY_ENTRIES", 1):
            self.assertEqual(self.tasks.candidate_list()["error"], "LIMIT_EXCEEDED")
        with patch.object(self.control, "MAX_PAGE_RECORD_BYTES", 1):
            self.assertEqual(self.tasks.candidate_list()["error"], "LIMIT_EXCEEDED")

    def test_symlink_is_refused(self):
        destination = self.root / "outside"
        destination.mkdir()
        try:
            (self.db.root / ("a" * 32)).symlink_to(destination, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        self.assertEqual(self.tasks.candidate_list()["error"], "INTEGRITY_ERROR")


class RegistryTests(Fixture):
    def setUp(self):
        super().setUp()
        schema = importlib.import_module(self.tasks.__package__ + ".schema")
        # Execute exact registry dispatcher functions, without importing its full
        # bpy-dependent tool catalogue. This is not HTTP/MCP client conformance.
        tree = ast.parse((ROOT / "__init__.py").read_text(encoding="utf-8"))
        nodes = [n for n in tree.body if
                 isinstance(n, ast.FunctionDef) and n.name in
                 {"call_tool", "list_tools", "_log_operation", "_text"} or
                 isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CONTRACT_TOOLS" for t in n.targets)]
        from s3_test_support import WRAPPING_AUTHORITY
        self.ns = {"nullcontext":nullcontext,"authority_guard":WRAPPING_AUTHORITY,"json": json, "time": time, "traceback": traceback, "schema": schema,
                   "TOOLS": self.tasks.TOOLS, "ToolError": type("ToolError", (ValueError,), {}),
                   "contract": types.SimpleNamespace(_error=lambda code, msg, details=None: {"error": code, "details": details}),
                   "operations": types.SimpleNamespace(record_operation=lambda *_: None),
                   "slots": types.SimpleNamespace(initialize=lambda: None, admission=lambda name: nullcontext())}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT / "__init__.py"), "exec"), self.ns)

    def test_new_tools_are_registered_with_closed_schemas(self):
        tools = {t["name"]: t for t in self.ns["list_tools"]()}
        self.assertEqual(len(tools), 6)
        for name in ("candidate_list", "candidate_cancel"):
            self.assertIn(name, self.ns["CONTRACT_TOOLS"])
            self.assertFalse(tools[name]["inputSchema"]["additionalProperties"])
        self.assertTrue(tools["candidate_list"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["candidate_cancel"]["annotations"]["readOnlyHint"])

    def test_untrusted_pid_path_script_are_refused_before_signalling(self):
        record = self.job()
        for key, value in (("pid", 999999), ("path", "/foreign"), ("script", "anything")):
            result = self.ns["call_tool"]("candidate_cancel", {"job_id": record["job_id"], key: value})
            self.assertEqual(result["error"], "INVALID_INPUT")
            self.assertTrue(result["details"]["violations"])
        self.assertEqual(self.tasks.ACTIVE[record["job_id"]]["process"].events, [])

    def test_list_arguments_and_real_handler_dispatch(self):
        for args in ({"limit": True}, {"limit": 51}, {"offset": 5}):
            self.assertEqual(self.ns["call_tool"]("candidate_list", args)["error"], "INVALID_INPUT")
        record = self.job(status="failed", owned=False)
        result = self.ns["call_tool"]("candidate_list", {})
        self.assertEqual(result["structuredContent"]["items"][0]["job_id"], record["job_id"])


class RealProcessTests(Fixture):
    def test_owned_real_subprocess_is_stopped_reaped_and_logged(self):
        self.clock.stop()  # Real monotonic time for the process integration test.
        record = self.job(owned=False)
        directory = self.db.directory(record["job_id"])
        process = subprocess.Popen([sys.executable, "-c", "import time; print('fixture', flush=True); time.sleep(60)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False)
        from s3_test_support import retain_owned
        retain_process = retain_owned(self,process)
        reader = threading.Thread(target=self.tasks._drain, args=(process.stdout, directory / "worker.log"), daemon=True)
        retain_process(reader)
        reader.start()
        def cleanup():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            reader.join(timeout=5)
        self.addCleanup(cleanup)
        self.tasks.ACTIVE[record["job_id"]] = {"process": process, "reader": reader, "deadline": time.monotonic() + 60}
        result = self.cancel(record)
        deadline = time.monotonic() + 5
        while result["state"] == "cancelling" and time.monotonic() < deadline:
            time.sleep(.01)
            result = self.status(record)
        self.assertEqual(result["state"], "cancelled")
        self.assertIsNotNone(process.poll())
        self.assertFalse(reader.is_alive())
        self.assertFalse(self.tasks.ACTIVE)
        self.assertTrue((directory / "worker.log").is_file())
        self.assertEqual(self.tasks.journal.Store(self.db.root).read(record["job_id"])["state"], "cancelled")

    @unittest.skipUnless(os.name == "posix", "POSIX SIGTERM/SIGKILL behaviour")
    def test_ignoring_terminate_child_is_killed_only_after_grace(self):
        self.clock.stop()
        record = self.job(owned=False)
        directory = self.db.directory(record["job_id"])
        ready = directory / "ready"
        code = "import signal,time,pathlib,sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); pathlib.Path(sys.argv[1]).write_text('ready'); time.sleep(60)"
        process = subprocess.Popen([sys.executable, "-c", code, str(ready)], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False)
        from s3_test_support import retain_owned
        retain_process = retain_owned(self,process)
        reader = threading.Thread(target=self.tasks._drain, args=(process.stdout, directory / "worker.log"), daemon=True)
        retain_process(reader)
        reader.start()
        def cleanup():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            reader.join(timeout=5)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 3
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertTrue(ready.exists())
        self.tasks.ACTIVE[record["job_id"]] = {"process": process, "reader": reader, "deadline": time.monotonic() + 60}
        with patch.object(self.control, "TERMINATE_GRACE", .03):
            result = self.cancel(record)
            self.assertEqual(result["state"], "cancelling")
            deadline = time.monotonic() + 5
            while result["state"] == "cancelling" and time.monotonic() < deadline:
                time.sleep(.01)
                result = self.status(record)
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assertFalse(self.tasks.ACTIVE)



if __name__ == "__main__":
    unittest.main()

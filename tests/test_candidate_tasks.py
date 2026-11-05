"""Candidate verification and durable publication regressions, without bpy."""
import copy
import importlib.util
from pathlib import Path
import tempfile
import os
import sys
import types
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools"


def load(test, name):
    path = ROOT / (name + ".py")
    test.assertTrue(path.is_file(), "Typed candidate implementation is missing")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def state():
    return {"version": "SUPPORTED_STATE_V1", "scene": {"name": "Scene"},
            "objects": [{"name": "Cube", "location": [0., 0., 0.],
                         "matrix_world": [[1., 0., 0., 0.], [0., 1., 0., 0.],
                                          [0., 0., 1., 0.], [0., 0., 0., 1.]],
                         "vertices": [[-1., -1., -1.], [1., 1., 1.]],
                         "edges": [[0, 1]], "polygons": [], "protected": {"mesh": "Cube"}},
                        {"name": "Protected", "location": [4., 0., 0.],
                         "matrix_world": [[1., 0., 0., 4.], [0., 1., 0., 0.],
                                          [0., 0., 1., 0.], [0., 0., 0., 1.]],
                         "vertices": [[0., 0., 0.]], "edges": [], "polygons": [],
                         "protected": {"mesh": "Protected"}}]}


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.mod = load(self, "candidate_state")

    def test_saved_candidate_must_match_independent_expected_translation(self):
        before = state()
        after = self.mod.expected_translation(before, "Cube", [1., 2., 3.])
        report = self.mod.verify_translation(before, after, "Cube", [1., 2., 3.])
        self.assertTrue(report["verified"])
        self.assertEqual(report["before"]["aabb_min"], [-1., -1., -1.])
        self.assertEqual(report["after"]["aabb_min"], [0., 1., 2.])
        after["objects"][0]["location"][0] += .25
        self.assertFalse(self.mod.verify_translation(before, after, "Cube", [1., 2., 3.])["verified"])

    def test_topology_and_other_object_are_protected(self):
        before = state()
        for mutate in (lambda s: s["objects"][0]["edges"].append([1, 0]),
                       lambda s: s["objects"][1]["vertices"][0].__setitem__(0, 7.)):
            after = self.mod.expected_translation(before, "Cube", [1., 0., 0.])
            mutate(after)
            self.assertFalse(self.mod.verify_translation(before, after, "Cube", [1., 0., 0.])["verified"])

    def test_nonfinite_delta_is_refused(self):
        with self.assertRaises(ValueError):
            self.mod.expected_translation(state(), "Cube", [float("nan"), 0., 0.])

    def test_schema_refuses_nonfinite_numeric_arguments(self):
        schema = load(self, "schema")
        for value in (float("nan"), float("inf"), -float("inf")):
            self.assertTrue(schema.validate(value, {"type": "number"}))

    def test_empty_native_sequencer_normalizes_but_strips_channels_refuse(self):
        editor = types.SimpleNamespace(keys=lambda: [], strips=[], strips_all=[], active_strip=None,
            meta_stack=[], channels=[types.SimpleNamespace(number=i, name="Channel " + str(i), lock=False, mute=False)
                                     for i in range(129)])
        self.assertEqual(self.mod.sequencer(None), self.mod.sequencer(editor))
        editor.strips.append(object())
        with self.assertRaises(self.mod.Unsupported):
            self.mod.sequencer(editor)
        editor.strips.clear()
        editor.channels[-1].mute = True
        with self.assertRaises(self.mod.Unsupported):
            self.mod.sequencer(editor)

    def test_empty_runtime_buffers_do_not_admit_image_assets_or_pixels(self):
        def image():
            return types.SimpleNamespace(name="Render Result", type="RENDER_RESULT", source="VIEWER",
                has_data=False, filepath="", packed_file=None, packed_files=[], library=None,
                override_library=None, asset_data=None, keys=lambda: [])
        self.assertEqual(self.mod.runtime_images([]), self.mod.runtime_images([image()]))
        for key, value in (("source", "FILE"), ("source", "GENERATED"), ("has_data", True),
                           ("filepath", "external.png"), ("packed_file", object()),
                           ("name", "Other"), ("keys", lambda: ["custom"])):
            invalid = image()
            setattr(invalid, key, value)
            with self.assertRaises(self.mod.Unsupported):
                self.mod.runtime_images([invalid])


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.mod = load(self, "candidate_store")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.mod.Store(self.root)

    def test_reservation_survives_reload_and_conflicting_payload_refuses(self):
        first, fresh = self.store.reserve("translate", "key", {"delta": [1, 0, 0]})
        self.assertTrue(fresh)
        again, fresh = self.mod.Store(self.root).reserve("translate", "key", {"delta": [1, 0, 0]})
        self.assertFalse(fresh)
        self.assertEqual(first["job_id"], again["job_id"])
        with self.assertRaises(ValueError):
            self.store.reserve("translate", "key", {"delta": [2, 0, 0]})

    def test_modified_record_is_not_trusted(self):
        record, _ = self.store.reserve("translate", "key", {"delta": [1, 0, 0]})
        path = self.store.path(record["job_id"])
        path.write_bytes(path.read_bytes().replace(b"preparing", b"verified"))
        with self.assertRaises(ValueError):
            self.store.read(record["job_id"])


class HostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        parent = types.ModuleType("candidate_fixture")
        parent.__path__ = [str(ROOT.parent)]
        sys.modules["candidate_fixture"] = parent
        package = types.ModuleType("candidate_fixture.tools")
        package.__path__ = [str(ROOT)]
        contract = types.ModuleType("candidate_fixture.tools.contract")
        contract._request = lambda: "request"
        contract._error = lambda code, message: {"error": code, "message": message}
        contract._result = lambda result: result
        vision = types.ModuleType("candidate_fixture.tools.vision_contract")
        vision.envelope = lambda request, status, data, content: data
        fake_bpy = types.SimpleNamespace(context=types.SimpleNamespace(
            scene=types.SimpleNamespace(as_pointer=lambda: 123)),
            data=types.SimpleNamespace(filepath="", is_dirty=True),
            app=types.SimpleNamespace(handlers=types.SimpleNamespace(save_pre=[], save_post=[], save_post_fail=[])))
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, {"candidate_fixture.tools": package, "candidate_fixture.tools.contract": contract,
            "candidate_fixture.tools.vision_contract": vision, "bpy": fake_bpy}).start()
        spec = importlib.util.spec_from_file_location("candidate_fixture.tools.candidate_tasks", ROOT / "candidate_tasks.py")
        self.tasks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tasks)
        patch.dict(self.tasks.worker_admission.GUARDS, {"candidate": self.tasks._blocker}, clear=True).start()
        patch.dict(os.environ, {self.tasks.ROOT_ENV: str(self.root / "journal")}).start()
        self.tasks.store = lambda: self.tasks.journal.Store(self.root / "journal")
        patch.object(self.tasks.state, "collect", return_value=state()).start()
        from s3_test_support import install_principal,stamp_store
        install_principal(self,"candidate_fixture")
        self.db = self.tasks.store()
        stamp_store(self,self.db,self.tasks.client_context)
        self.tasks.store=lambda:self.db

    def verified(self):
        t = self.tasks
        record, _ = self.db.reserve("translate", "move", {"target": "Cube"})
        record.update(source=t._identity(), before=state(), before_sha256=t.state.digest(state()),
                      target="Cube", delta_xyz=[.1, .2, .3], job_secret="ab" * 32, nonce="nonce")
        directory = self.db.directory(record["job_id"])
        (directory / "source.blend").write_bytes(b"source fixture")
        (directory / "config.json").write_bytes(b"{}")
        (directory / "candidate.blend").write_bytes(b"verified fixture")
        record.update(snapshot_sha256=t.journal.sha(directory / "source.blend"),
                      config_sha256=t.journal.sha(directory / "config.json"))
        after = t.state.expected_translation(state(), "Cube", record["delta_xyz"])
        result = {"job_id": record["job_id"], "nonce": record["nonce"], "ok": True,
                  "config_sha256": record["config_sha256"], "after": after,
                  "measurement": t.state.verify_translation(state(), after, "Cube", record["delta_xyz"]),
                  "candidate_sha256": t.journal.sha(directory / "candidate.blend")}
        t.journal.atomic(directory / "result.json", t.journal.signed(result, bytes.fromhex(record["job_secret"])))
        record.update(state="verified", verdict="verified", candidate_sha256=result["candidate_sha256"],
                      result_sha256=t.journal.sha(directory / "result.json"))
        self.db.write(record)
        return record

    def test_tampered_report_before_first_status_is_refused(self):
        record = self.verified()
        path = self.db.directory(record["job_id"]) / "result.json"
        path.write_bytes(path.read_bytes().replace(b'"ok":true', b'"ok":false'))
        self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["error"], "INTEGRITY_ERROR")

    def test_tampered_candidate_and_wrong_delta_cannot_be_verified(self):
        record = self.verified()
        (self.db.directory(record["job_id"]) / "candidate.blend").write_bytes(b"tampered")
        self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["error"], "INTEGRITY_ERROR")

    def test_authenticated_worker_success_cannot_override_wrong_measured_delta(self):
        record = self.verified()
        path = self.db.directory(record["job_id"]) / "result.json"
        result = self.tasks.journal.verify(self.tasks.journal.read_json(path), bytes.fromhex(record["job_secret"]))
        result["after"]["objects"][0]["location"][0] += .5
        result["ok"] = True
        result["measurement"]["verified"] = True
        self.tasks.journal.atomic(path, self.tasks.journal.signed(result, bytes.fromhex(record["job_secret"])))
        self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["error"], "VERIFICATION_FAILED")

    def test_wrong_nonce_or_snapshot_bytes_refuse_worker_receipt(self):
        record = self.verified()
        path = self.db.directory(record["job_id"]) / "result.json"
        result = self.tasks.journal.verify(self.tasks.journal.read_json(path), bytes.fromhex(record["job_secret"]))
        result["nonce"] = "another-job"
        self.tasks.journal.atomic(path, self.tasks.journal.signed(result, bytes.fromhex(record["job_secret"])))
        self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["error"], "INTEGRITY_ERROR")

    def test_cancelled_save_cannot_launch_a_worker(self):
        inspected = self.tasks.candidate_inspect()
        with patch.object(self.tasks, "_save_copy", return_value={"CANCELLED"}), patch.object(self.tasks, "_launch") as launch:
            result = self.tasks.candidate_translate(source_token=inspected["source_token"], target="Cube",
                delta_xyz=[1, 0, 0], operation_key="cancelled")
        self.assertEqual(result["error"], "SNAPSHOT_FAILED")
        launch.assert_not_called()

    def test_save_handler_refused_before_any_snapshot(self):
        self.tasks.bpy.app.handlers.save_pre.append(lambda: None)
        with patch.object(self.tasks, "_save_copy") as save:
            self.assertEqual(self.tasks.candidate_inspect()["error"], "UNSUPPORTED")
            save.assert_not_called()

    def test_mutual_admission_blocks_before_snapshot(self):
        self.tasks.worker_admission.register("legacy_fixture", lambda: "unattached legacy child")
        inspected = self.tasks.candidate_inspect()
        with patch.object(self.tasks, "_save_copy") as save:
            self.assertEqual(self.tasks.candidate_translate(source_token=inspected["source_token"],
                target="Cube", delta_xyz=[1, 0, 0], operation_key="busy")["error"], "BUSY")
            save.assert_not_called()

    def test_stale_source_refuses_publication(self):
        record = self.verified()
        changed = state()
        changed["objects"][1]["location"][0] += 1
        with patch.object(self.tasks.state, "collect", return_value=changed):
            result = self.tasks.candidate_accept(job_id=record["job_id"],
                expected_result_sha256=record["result_sha256"], output_path=str(self.root / "new.blend"), operation_key="accept")
        self.assertEqual(result["error"], "STALE_SOURCE")
        self.assertFalse((self.root / "new.blend").exists())

    def test_restart_refuses_rebinding_and_unknown_child_never_restarts(self):
        record = self.verified()
        self.tasks.invalidate()
        result = self.tasks.candidate_accept(job_id=record["job_id"], expected_result_sha256=record["result_sha256"],
                output_path=str(self.root / "new.blend"), operation_key="accept")
        self.assertEqual(result["error"], "RESTART_REQUIRES_REVALIDATION")
        record["state"] = "running"
        self.db.write(record)
        with patch.object(self.tasks, "_launch") as launch:
            self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["state"], "interrupted")
            launch.assert_not_called()

    def test_accept_is_exclusive_and_repeated_key_returns_same_outcome(self):
        record = self.verified()
        path = self.root / "new.blend"
        args = dict(job_id=record["job_id"], expected_result_sha256=record["result_sha256"],
                    output_path=str(path), operation_key="accept")
        path.write_bytes(b"owner")
        self.assertEqual(self.tasks.candidate_accept(**args)["error"], "OUTPUT_EXISTS")
        self.assertEqual(path.read_bytes(), b"owner")
        path.unlink()
        self.assertEqual(self.tasks.candidate_accept(**args)["state"], "accepted")
        self.assertEqual(self.tasks.candidate_accept(**args)["state"], "accepted")
        self.assertEqual(path.read_bytes(), b"verified fixture")

    def test_crash_after_link_reconciles_without_republishing(self):
        record = self.verified()
        path = self.root / "new.blend"
        payload = {"job_id": record["job_id"], "expected_result_sha256": record["result_sha256"], "output_path": str(path)}
        intent, _ = self.db.reserve("accept", "accept", payload)
        intent["state"] = "publishing"
        self.db.write(intent)
        record.update(state="publishing", accept_id=intent["job_id"])
        self.db.write(record)
        path.write_bytes(b"verified fixture")
        with patch.object(self.tasks.os, "link") as link:
            self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["state"], "accepted")
            link.assert_not_called()

    def test_crash_before_link_never_retries_ambiguous_intent(self):
        record = self.verified()
        path = self.root / "new.blend"
        payload = {"job_id": record["job_id"], "expected_result_sha256": record["result_sha256"], "output_path": str(path)}
        intent, _ = self.db.reserve("accept", "accept", payload)
        intent["state"] = "publishing"
        self.db.write(intent)
        record.update(state="publishing", accept_id=intent["job_id"])
        self.db.write(record)
        with patch.object(self.tasks.os, "link") as link:
            self.assertEqual(self.tasks.candidate_accept(job_id=record["job_id"], expected_result_sha256=record["result_sha256"],
                output_path=str(path), operation_key="accept")["error"], "NOT_VERIFIED")
            link.assert_not_called()

    def test_accepted_intent_recovers_failed_translation_record_write(self):
        record = self.verified()
        path = self.root / "recovered.blend"
        args = dict(job_id=record["job_id"], expected_result_sha256=record["result_sha256"],
                    output_path=str(path), operation_key="recover")
        write = self.tasks.journal.Store.write
        def fail_final_translation(db, item):
            if item["job_id"] == record["job_id"] and item["state"] == "accepted":
                raise OSError("injected final record write failure")
            return write(db, item)
        with patch.object(self.tasks.journal.Store, "write", fail_final_translation):
            self.assertEqual(self.tasks.candidate_accept(**args)["error"], "INTEGRITY_ERROR")
        self.assertEqual(path.read_bytes(), b"verified fixture")
        with patch.object(self.tasks.os, "link") as link:
            for _ in range(2):
                self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["state"], "accepted")
                self.assertEqual(self.tasks.candidate_accept(**args)["state"], "accepted")
            link.assert_not_called()

    def test_reconciliation_recovers_its_own_final_record_write_failure(self):
        record = self.verified()
        path = self.root / "reconciled.blend"
        payload = {"job_id": record["job_id"], "expected_result_sha256": record["result_sha256"], "output_path": str(path)}
        intent, _ = self.db.reserve("accept", "reconcile", payload)
        intent["state"] = "publishing"
        self.db.write(intent)
        record.update(state="publishing", accept_id=intent["job_id"])
        self.db.write(record)
        path.write_bytes(b"verified fixture")
        write = self.tasks.journal.Store.write
        def fail_final_translation(db, item):
            if item["job_id"] == record["job_id"] and item["state"] == "accepted":
                raise OSError("injected reconcile record write failure")
            return write(db, item)
        with patch.object(self.tasks.journal.Store, "write", fail_final_translation):
            self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["error"], "INTEGRITY_ERROR")
        with patch.object(self.tasks.os, "link") as link:
            self.assertEqual(self.tasks.candidate_status(job_id=record["job_id"])["state"], "accepted")
            link.assert_not_called()

    def test_timeout_terminates_kills_waits_and_reaps_exact_owned_process(self):
        events = []
        class Process:
            returncode = -9
            def poll(self): return None
            def terminate(self): events.append("terminate")
            def kill(self): events.append("kill")
            def wait(self, timeout):
                events.append("wait")
                if events.count("wait") == 1:
                    raise subprocess.TimeoutExpired("fixed child", timeout)
        reader = types.SimpleNamespace(join=lambda timeout: events.append("join"), is_alive=lambda: False)
        self.assertEqual(self.tasks._reap({"process": Process(), "reader": reader}, stop=True), -9)
        self.assertEqual(events, ["terminate", "wait", "kill", "wait", "join"])


if __name__ == "__main__":
    unittest.main()

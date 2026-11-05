"""Managed policy, durable storage and actual threaded control authority."""

import importlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import subprocess
import time
import os
import threading
import types
from unittest.mock import patch
import unittest
import uuid

P = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools"


def load(name):
    spec = importlib.util.spec_from_file_location(name, P / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Policy(unittest.TestCase):
    def test_unknown_and_unsafe_tools_refused(self):
        module = load("slot_policy")
        for name in (
            "execute_bpy_script",
            "submit_render_job",
            "candidate_translate",
            "submit_comfy_workflow",
            "new_unknown_tool",
            "restore_checkpoint",
            "enable_addon",
            "open_project",
        ):
            self.assertEqual(module.classify(name), "forbidden")
        self.assertEqual(module.classify("slot_transform"), "cpu_sync")
        for name in ("render_viewport", "render_scene_image", "capture_views"):
            self.assertEqual(module.classify(name), "gpu_sync")


class Durable(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        name = "slot_fixture_" + uuid.uuid4().hex
        package = types.ModuleType(name)
        package.__path__ = [str(P)]
        sys.modules[name] = package
        self.addCleanup(sys.modules.pop, name, None)
        self.module = importlib.import_module(name + ".slot_store")
        self.db = self.module.Store(self.temp.name)

    def test_receipt_replay_and_payload_conflict_and_client_namespace(self):
        path, a, fresh = self.db.operation(
            "client-a", "open", "key", {"source": "live"}
        )
        self.assertTrue(fresh)
        _, b, fresh = self.db.operation("client-a", "open", "key", {"source": "live"})
        self.assertFalse(fresh)
        self.assertEqual(a, b)
        with self.assertRaisesRegex(ValueError, "OPERATION_CONFLICT"):
            self.db.operation("client-a", "open", "key", {"source": "different"})
        _, c, _ = self.db.operation("client-b", "open", "key", {"source": "live"})
        self.assertNotEqual(a["slot_id"], c["slot_id"])

    def test_tampered_receipt_is_not_trusted(self):
        path, _, _ = self.db.operation("a", "open", "key", {})
        path.write_text(path.read_text().replace('"reserved"', '"committed"'))
        with self.assertRaisesRegex(ValueError, "authentication"):
            self.db.operation("a", "open", "key", {})

    def test_pid_record_does_not_create_process_authority(self):
        identifier = uuid.uuid4().hex
        self.db.write({"slot_id": identifier, "state": "running", "pid": 1234})
        self.assertEqual(self.db.read(identifier)["pid"], 1234)
        self.assertFalse(hasattr(self.db, "terminate"))
        self.assertFalse(hasattr(self.db, "adopt"))


class Authority(unittest.TestCase):
    def setUp(self):
        self.module = load("heavy_admission")
        self.a = self.module.Authority(lambda *args: {"alive": True})
        self.addCleanup(self.a.close)
        self.ca = self.a.add("a")
        self.cb = self.a.add("b")

    def test_parent_and_children_share_one_authority(self):
        nonce = uuid.uuid4().hex
        self.module.request(self.ca, "acquire", {"nonce": nonce})
        with self.assertRaisesRegex(ValueError, "GPU_BUSY"):
            self.module.request(self.cb, "acquire", {"nonce": uuid.uuid4().hex})
        with self.assertRaisesRegex(ValueError, "GPU_BUSY"):
            self.a.acquire("coordinator", uuid.uuid4().hex)
        self.module.request(self.ca, "release", {"nonce": nonce})
        with self.module.claim(authority=self.a):
            self.assertEqual(self.a.lease["owner"], "coordinator")
        self.assertIsNone(self.a.lease)

    def test_no_lease_expiry_or_steal_and_only_confirmed_owner_exit_releases(self):
        nonce = uuid.uuid4().hex
        self.module.request(self.ca, "acquire", {"nonce": nonce})
        # Lost caller/timeout is not an authority release operation.
        self.a.exited("b")
        self.assertEqual(self.a.lease["owner"], "a")
        with self.assertRaisesRegex(ValueError, "GPU_OWNERSHIP_UNKNOWN"):
            self.a.release("b", nonce)
        self.a.exited("a")
        self.assertIsNone(self.a.lease)

    def test_fifo_idempotent_enqueue_grant_cancel(self):
        a = uuid.uuid4().hex
        b = uuid.uuid4().hex
        self.assertEqual(
            self.module.request(self.ca, "enqueue", {"nonce": a, "job_id": "one"})[
                "position"
            ],
            1,
        )
        self.assertEqual(
            self.module.request(self.cb, "enqueue", {"nonce": b, "job_id": "two"})[
                "position"
            ],
            2,
        )
        self.assertEqual(
            self.module.request(self.ca, "enqueue", {"nonce": a, "job_id": "one"})[
                "position"
            ],
            1,
        )
        self.assertFalse(self.module.request(self.cb, "grant", {"nonce": b})["granted"])
        self.assertTrue(self.module.request(self.ca, "grant", {"nonce": a})["granted"])
        self.assertTrue(
            self.module.request(self.cb, "withdraw", {"nonce": b})["cancelled"]
        )
        self.assertFalse(
            self.module.request(self.ca, "withdraw", {"nonce": a})["cancelled"]
        )
        self.module.request(self.ca, "release", {"nonce": a})
        self.assertEqual(self.a.queue, [])

    def test_large_bounded_control_payload_reaches_callback(self):
        payload = {
            "visibility": {"Object-" + str(index): False for index in range(10000)}
        }
        self.assertGreater(len(__import__("json").dumps(payload).encode()), 65536)
        response = self.module.request(self.ca, "ping", payload)
        self.assertTrue(response["alive"])
        with self.assertRaisesRegex(ValueError, "CONTROL_PAYLOAD_TOO_LARGE"):
            self.module.request(
                self.ca, "ping", {"oversized": "x" * self.module.MAX_CONTROL_BYTES}
            )

    def test_authenticated_then_exited_owner_cannot_resurrect_queue_or_lease(self):
        nonce = uuid.uuid4().hex
        self.a.exited("a")
        for action in (
            lambda: self.a.enqueue("a", nonce),
            lambda: self.a.grant("a", nonce),
            lambda: self.a.acquire("a", nonce),
        ):
            with self.assertRaisesRegex(ValueError, "GPU_OWNER_NOT_ACTIVE"):
                action()
            self.assertEqual(self.a.queue, [])
            self.assertIsNone(self.a.lease)
        other = uuid.uuid4().hex
        self.a.acquire("b", other)
        with self.assertRaisesRegex(ValueError, "GPU_OWNERSHIP_UNKNOWN"):
            self.a.release("a", nonce)
        self.assertEqual(self.a.lease, {"owner": "b", "nonce": other})

    def test_invalid_capability_and_epoch_do_not_acquire(self):
        for control in (
            {**self.ca, "secret": "invalid"},
            {**self.ca, "epoch": "invalid"},
        ):
            with self.assertRaisesRegex(ValueError, "CONTROL_AUTH_FAILED"):
                self.module.request(control, "acquire", {"nonce": uuid.uuid4().hex})
        self.assertIsNone(self.a.lease)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        name = "slot_lifecycle_" + uuid.uuid4().hex
        parent = types.ModuleType(name)
        parent.__path__ = [str(P.parent)]
        package = types.ModuleType(name + ".tools")
        package.__path__ = [str(P)]
        contract = types.ModuleType(name + ".tools.contract")
        contract._error = lambda *args: {}
        contract._request = lambda: "request"
        contract._result = lambda value: value
        vision = types.ModuleType(name + ".tools.vision_contract")
        vision.envelope = lambda *args: {}
        render = types.ModuleType(name + ".tools.render")
        render._scene_revision = lambda *args, **kwargs: "portable-fixture-revision"
        actor = types.ModuleType(name + ".client_context")
        actor.identity = lambda: {"client_key": "owner"}
        server = types.ModuleType(name + ".server")
        server.STATE = {"instance_id": "fixture"}
        server.DISCOVERY_DIR = self.root / "discovery"
        bpy = types.SimpleNamespace(
            app=types.SimpleNamespace(binary_path=sys.executable),
            utils=types.SimpleNamespace(
                user_resource=lambda kind: str(self.root / "config")
            ),
        )
        modules = patch.dict(
            sys.modules,
            {
                name: parent,
                name + ".tools": package,
                name + ".tools.contract": contract,
                name + ".tools.vision_contract": vision,
                name + ".tools.render": render,
                name + ".client_context": actor,
                name + ".server": server,
                "bpy": bpy,
            },
        )
        modules.start()
        self.addCleanup(modules.stop)
        from s3_test_support import install_principal
        install_principal(self,name,actor)
        self.slots = importlib.import_module(name + ".tools.slots")
        self.store = importlib.import_module(name + ".tools.slot_store")
        self.db = self.store.Store(self.root / "slots")
        environment = patch.dict(
            __import__("os").environ,
            {
                "BLENDER_AI_BRIDGE_SLOT_ROOT": str(self.root / "slots"),
                "BLENDER_AI_BRIDGE_CANDIDATE_ROOT": str(self.root / "candidates"),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        # Admission metadata tests never load Blender's native renderer or user journals.
        render_jobs = importlib.import_module(name + ".tools.render_jobs")
        render_jobs.JOB_ROOT = self.root / "legacy-jobs"

    def test_admission_refusal_replays_durable_failure_without_missing_record(self):
        manager = self.slots.Manager.__new__(self.slots.Manager)
        manager.db = self.db
        manager.lock = threading.RLock()
        manager.active = {}
        manager.admission_state = lambda: {
            "managed": False,
            "recovery_blockers": (),
            "nonterminal_slots": (),
        }

        def refused():
            raise ValueError("SLOT_ADMISSION_REFUSED: fixture busy")

        manager.assert_entry = refused
        for unused in range(2):
            with self.assertRaisesRegex(
                ValueError, "SLOT_ADMISSION_REFUSED: fixture busy"
            ):
                manager.open("live", "", 30, "same-key")
        self.assertEqual(list(self.db.records()), [])

    def test_restart_unknown_slot_blocks_raw_dispatch_before_any_open(self):
        identifier = uuid.uuid4().hex
        self.db.write({"slot_id": identifier, "state": "ready", "pid": 12345})
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        self.assertEqual(manager.db.read(identifier)["state"], "ownership_unknown")
        self.assertTrue(self.slots.managed())
        self.assertEqual(manager.active, {})
        with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
            with self.slots.admission("render_viewport"):
                self.fail("GPU function ran after lost ownership")
        self.assertIsNone(manager.authority.lease)
        self.assertEqual(manager.authority.queue, [])
        capability = manager.authority.add("test-child")
        with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
            self.slots.heavy_admission.request(
                capability, "enqueue", {"nonce": uuid.uuid4().hex}
            )
        self.assertEqual(manager.authority.queue, [])
        with self.assertRaisesRegex(ValueError, "MANAGED_TOOL_FORBIDDEN"):
            with self.slots.admission("execute_bpy_script"):
                self.fail("unsafe dispatch")

    def test_config_rejects_overlap_and_unresolved_target_without_changing_json(self):
        config = self.slots.slot_config
        previous = config.config_path()
        self.assertFalse(previous.exists())
        with self.assertRaisesRegex(ValueError, "overlap"):
            config.set_root(str(self.root / "candidates" / "nested"))
        self.assertFalse(previous.exists())
        target = self.store.Store(self.root / "other-slots")
        target.write({"slot_id": uuid.uuid4().hex, "state": "ready", "pid": 999})
        with self.assertRaisesRegex(ValueError, "unresolved"):
            config.set_root(str(target.root))
        self.assertFalse(previous.exists())
        with patch.dict(__import__("os").environ, {config.ENV: ""}):
            with self.assertRaisesRegex(ValueError, "CONFIG_REQUIRED"):
                config.root()

    def test_second_process_cannot_mutate_live_coordinator_journal(self):
        identifier = uuid.uuid4().hex
        self.db.write({"slot_id": identifier, "state": "ready", "pid": 12345})
        record_path = self.db.records_dir / (identifier + ".json")
        original = record_path.read_bytes()
        holder_code = """import importlib.util,sys,time,os
spec=importlib.util.spec_from_file_location('owned_slot_lock',sys.argv[1]); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
lease=module.CoordinatorLock(sys.argv[2]); print('LOCKED '+str(os.get_inheritable(lease.handle.fileno())),flush=True); time.sleep(60)
"""
        holder = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                holder_code,
                str(P / "slot_lock.py"),
                str(self.db.root),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        from s3_test_support import retain_owned
        retain_holder = retain_owned(self,holder)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "LOCKED False")
            with self.assertRaisesRegex(ValueError, "SLOT_COORDINATOR_BUSY"):
                self.slots.Manager(self.db.root)
            self.assertEqual(record_path.read_bytes(), original)
        finally:
            holder.terminate()
            holder.wait(timeout=5)
            holder.stdout.close()
            holder.stderr.close()
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        self.assertEqual(manager.db.read(identifier)["state"], "ownership_unknown")
        self.assertEqual(manager.active, {})

    def test_slow_copy_cleanup_does_not_block_unrelated_ttl_and_keeps_root_lock(self):
        from_module = importlib.import_module(
            self.slots.__package__ + ".candidate_store"
        )
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        copy_id = uuid.uuid4().hex
        copy_dir = manager.copy_directory(copy_id)
        copy_dir.mkdir(parents=True)
        (copy_dir / "payload").write_bytes(b"owned")
        (manager.db.root / "copy-records").mkdir()
        from_module.atomic(
            manager.db.root / "copy-records" / (copy_id + ".json"),
            from_module.signed(
                {"copy_id": copy_id, "owner_client_key": "owner", "owner_principal_id": self.owner_id}, manager.db.key
            ),
        )
        identifier = uuid.uuid4().hex
        directory = manager.db.directory(identifier)
        directory.mkdir(parents=True)
        manager.db.write(
            {"slot_id": identifier, "state": "ready", "expires_at": time.time() + 0.2}
        )
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time;time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        from s3_test_support import retain_owned
        retain_child = retain_owned(self,child)
        reader = threading.Thread(
            target=self.slots._drain, args=(child.stdout, directory / "worker.log")
        )
        retain_child(reader)
        reader.start()
        with manager.lock:
            manager.active[identifier] = {
                "process": child,
                "reader": reader,
                "deadline": time.time() + 0.2,
                "phase": "running",
                "stop_at": None,
            }
        entered = threading.Event()
        release = threading.Event()
        results = []
        actual = self.slots.shutil.rmtree

        def slow(path, *args, **kwargs):
            if Path(path) == copy_dir:
                entered.set()
                release.wait(timeout=5)
            return actual(path, *args, **kwargs)

        with patch.object(self.slots.shutil, "rmtree", slow):
            worker = threading.Thread(
                target=lambda: results.append(manager.cleanup_copy(copy_id, self.owner_id))
            )
            worker.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                deadline = time.monotonic() + 3
                while identifier in manager.active and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertNotIn(identifier, manager.active)
                self.assertIsNotNone(child.poll())
                self.assertTrue(manager.cleanup_tasks)
                with self.assertRaisesRegex(ValueError, "SLOT_COORDINATOR_BUSY"):
                    self.slots.CoordinatorLock(manager.db.root)
            finally:
                release.set()
                worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results, [{"copy_id": copy_id, "cleaned": True}])
        self.assertEqual(manager.cleanup_tasks, {})

    def test_copy_reference_is_reserved_before_unlocked_file_copy(self):
        from_module = importlib.import_module(
            self.slots.__package__ + ".candidate_store"
        )
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        copy_id = uuid.uuid4().hex
        copy_dir = manager.copy_directory(copy_id)
        copy_dir.mkdir(parents=True)
        source = copy_dir / "source.blend"
        source.write_bytes(b"owned source snapshot")
        (manager.db.root / "copy-records").mkdir()
        record = {
            "copy_id": copy_id,
            "owner_client_key": "owner", "owner_principal_id": self.owner_id,
            "expires_at": time.time() + 60,
            "snapshot_sha256": from_module.sha(source),
            "lineage": {
                "source": {"filepath": ""},
                "snapshot_sha256": from_module.sha(source),
            },
        }
        from_module.atomic(
            manager.db.root / "copy-records" / (copy_id + ".json"),
            from_module.signed(record, manager.db.key),
        )
        entered = threading.Event()
        release = threading.Event()
        errors = []
        actual = self.slots.shutil.copyfile

        def slow(origin, target, *args, **kwargs):
            entered.set()
            release.wait(timeout=5)
            return actual(origin, target, *args, **kwargs)

        def opening():
            try:
                manager.open("copy:" + copy_id, "", 30, "preparing-copy")
            except OSError as exc:
                errors.append(str(exc))

        with patch.object(manager, "assert_entry", return_value=None), patch.object(
            self.slots.shutil, "copyfile", slow
        ), patch.object(
            self.slots.subprocess, "Popen", side_effect=OSError("owned launch fixture")
        ):
            worker = threading.Thread(target=__import__("contextvars").copy_context().run,args=(opening,))
            worker.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                preparing = next(iter(manager.db.records()))
                self.assertEqual(preparing["state"], "preparing")
                self.assertEqual(preparing["lineage"]["copy_id"], copy_id)
                with self.assertRaisesRegex(ValueError, "COPY_IN_USE"):
                    manager.cleanup_copy(copy_id, self.owner_id)
            finally:
                release.set()
                worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ["owned launch fixture"])
        self.assertTrue(source.is_file())

    def test_candidate_setter_rejects_slot_overlap_without_changing_config(self):
        config = self.slots.slot_config.candidate_config
        config.set_root(str(self.root / "safe-candidate"))
        before = config.config_path().read_bytes()
        for candidate in (
            self.root / "slots",
            self.root / "slots" / "nested",
            self.root,
        ):
            with self.assertRaisesRegex(ValueError, "overlap"):
                config.set_root(str(candidate))
            self.assertEqual(config.config_path().read_bytes(), before)
        with patch.dict(
            os.environ, {"BLENDER_AI_BRIDGE_CANDIDATE_ROOT": str(self.root / "slots")}
        ):
            with self.assertRaisesRegex(ValueError, "overlap"):
                config.set_root(str(self.root / "another-safe-candidate"))
        self.assertEqual(config.config_path().read_bytes(), before)

    def test_workspace_cleanup_worker_does_not_block_peer_ttl(self):
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        removing = uuid.uuid4().hex
        directory = manager.db.directory(removing)
        directory.mkdir(parents=True)
        (directory / "payload").write_bytes(b"owned")
        record = {"slot_id": removing, "state": "closed", "artifacts_retained": True}
        manager.db.write(record)
        identifier = uuid.uuid4().hex
        peer_dir = manager.db.directory(identifier)
        peer_dir.mkdir(parents=True)
        manager.db.write(
            {"slot_id": identifier, "state": "ready", "expires_at": time.time() + 0.2}
        )
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time;time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        from s3_test_support import retain_owned
        retain_child = retain_owned(self,child)
        reader = threading.Thread(
            target=self.slots._drain, args=(child.stdout, peer_dir / "worker.log")
        )
        retain_child(reader)
        reader.start()
        with manager.lock:
            manager.active[identifier] = {
                "process": child,
                "reader": reader,
                "deadline": time.time() + 0.2,
                "phase": "running",
                "stop_at": None,
            }
        entered = threading.Event()
        release = threading.Event()
        actual = self.slots.shutil.rmtree

        def slow(path, *args, **kwargs):
            if Path(path) == directory:
                entered.set()
                release.wait(timeout=5)
            return actual(path, *args, **kwargs)

        with patch.object(self.slots.shutil, "rmtree", slow):
            with manager.lock:
                manager.enqueue_workspace_cleanup(record)
            self.assertTrue(entered.wait(timeout=2))
            try:
                deadline = time.monotonic() + 3
                while identifier in manager.active and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertNotIn(identifier, manager.active)
                self.assertIsNotNone(child.poll())
                self.assertTrue(manager.cleanup_tasks)
                self.assertTrue(manager.managed())
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while manager.cleanup_tasks and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertFalse(manager.cleanup_tasks)
        self.assertFalse(manager.db.read(removing)["artifacts_retained"])

    def test_candidate_env_override_does_not_read_corrupt_persisted_config(self):
        config = self.slots.slot_config
        with patch.object(
            config.candidate_config,
            "get_root",
            side_effect=ValueError("corrupt persisted candidate JSON"),
        ):
            self.assertEqual(config.root(), self.root / "slots")

    def test_fast_status_on_http_thread_never_reads_bpy_config(self):
        package = self.slots.__package__
        helper = types.ModuleType(package + ".slot_render")
        helper.SCHEMA = {"properties": {}}
        with patch.dict(sys.modules, {package + ".slot_render": helper}):
            jobs = importlib.import_module(package + ".slot_jobs")
        self.slots.MANAGER = types.SimpleNamespace(
            job_control=lambda identity, action, payload: {
                "job": {"job_id": payload["job_id"], "state": "running"}
            }
        )
        self.addCleanup(setattr, self.slots, "MANAGER", None)
        values = []
        with patch.object(
            self.slots.slot_config,
            "config_path",
            side_effect=AssertionError("bpy config on HTTP thread"),
        ):
            thread = threading.Thread(
                target=lambda: values.append(
                    jobs.fast_call("slot_job_status", {"job_id": "a" * 32})
                )
            )
            thread.start()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(values), 1)

    def test_corrupt_restart_journal_is_sticky_fail_closed_without_thread_leak(self):
        identifier = uuid.uuid4().hex
        self.db.write({"slot_id": identifier, "state": "ready", "pid": 12345})
        path = self.db.records_dir / (identifier + ".json")
        path.write_text(
            path.read_text(encoding="utf-8").replace('"ready"', '"running"'),
            encoding="utf-8",
        )
        before = {thread.ident for thread in threading.enumerate()}
        with self.assertRaisesRegex(ValueError, "RECOVERY_EVIDENCE_UNAVAILABLE"):
            self.slots.initialize()
        self.assertIsNone(self.slots.MANAGER)
        self.assertTrue(self.slots.managed())
        for name in ("execute_bpy_script", "render_viewport"):
            with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
                with self.slots.admission(name):
                    self.fail("Tool ran with corrupt ownership journal")
        self.assertEqual(before, {thread.ident for thread in threading.enumerate()})
        with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
            self.slots.initialize()

    def test_closed_slot_running_job_restart_never_reaches_raw_or_gpu_handler(self):
        import ast
        import json
        import traceback

        identifier = uuid.uuid4().hex
        job_id = uuid.uuid4().hex
        self.db.write(
            {
                "slot_id": identifier,
                "state": "closed",
                "pid": 12345,
                "slot_owner_client_key": "owner", "slot_owner_principal_id": self.owner_id,
            }
        )
        directory = self.db.root / "jobs"
        directory.mkdir()
        journal = importlib.import_module(self.slots.__package__ + ".candidate_store")
        journal.atomic(
            directory / (job_id + ".json"),
            journal.signed(
                {
                    "job_id": job_id,
                    "slot_id": identifier,
                    "state": "running",
                    "client_key": "owner", "principal_id": self.owner_id,
                    "nonce": uuid.uuid4().hex,
                },
                self.db.key,
            ),
        )
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        self.assertEqual(manager.db.read(identifier)["state"], "closed")
        self.assertEqual(manager.read_job(job_id)["state"], "ownership_unknown")
        self.assertTrue(manager.managed())
        self.assertTrue(self.slots.managed())
        tree = ast.parse((P / "__init__.py").read_text(encoding="utf-8"))
        nodes = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in {"call_tool", "_text"}
        ]
        reached = []
        names = ("execute_bpy_script", "render_viewport")
        from s3_test_support import WRAPPING_AUTHORITY
        namespace = {"authority_guard":WRAPPING_AUTHORITY,
            "json": json,
            "time": time,
            "traceback": traceback,
            "slots": self.slots,
            "schema": types.SimpleNamespace(validate=lambda *args: []),
            "ToolError": type("ToolError", (Exception,), {}),
            "contract": types.SimpleNamespace(
                _error=lambda code, message, *args: {"error": code}
            ),
            "CONTRACT_TOOLS": set(names),
            "_log_operation": lambda *args: None,
            "TOOLS": {
                name: {"inputSchema": {}, "fn": lambda **args: reached.append(True)}
                for name in names
            },
        }
        exec(
            compile(
                ast.Module(body=nodes, type_ignores=[]), str(P / "__init__.py"), "exec"
            ),
            namespace,
        )
        for name in names:
            namespace["call_tool"](name, {})
        self.assertEqual(reached, [])
        self.assertEqual(manager.active, {})
        self.assertIsNone(manager.authority.lease)
        self.assertEqual(manager.authority.queue, [])

    def _load_jobs_without_native_renderer(self):
        helper = types.ModuleType(self.slots.__package__ + ".slot_render")
        helper.SCHEMA = {"properties": {}}
        with patch.dict(sys.modules, {self.slots.__package__ + ".slot_render": helper}):
            return importlib.import_module(self.slots.__package__ + ".slot_jobs")

    def test_orphan_job_keeps_status_inspectable_and_blocks_all_new_gpu_entry(self):
        journal = importlib.import_module(self.slots.__package__ + ".candidate_store")
        job_id = uuid.uuid4().hex
        missing_slot = uuid.uuid4().hex
        directory = self.db.root / "jobs"
        directory.mkdir()
        journal.atomic(
            directory / (job_id + ".json"),
            journal.signed(
                {
                    "job_id": job_id,
                    "slot_id": missing_slot,
                    "state": "running",
                    "client_key": "owner", "principal_id": self.owner_id,
                    "nonce": uuid.uuid4().hex,
                },
                self.db.key,
            ),
        )
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        self._load_jobs_without_native_renderer()
        self.assertTrue(manager.admission_state()["managed"])
        status = manager.job_control(
            None, "job_status", {"job_id": job_id, "client_key": "owner", "principal_id": self.owner_id}
        )
        self.assertEqual(status["job"]["state"], "ownership_unknown")
        manager.authority.add("new-child")
        nonce = uuid.uuid4().hex
        for action in (
            lambda: manager.authority.enqueue("new-child", nonce),
            lambda: manager.authority.grant("new-child", nonce),
            lambda: manager.authority.acquire("new-child", nonce),
        ):
            with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
                action()
        for action in ("job_cancel", "job_cleanup"):
            with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
                manager.job_control(
                    None, action, {"job_id": job_id, "client_key": "owner", "principal_id": self.owner_id}
                )
        with patch.object(
            self.slots.slot_snapshot, "live_copy"
        ) as snapshot, patch.object(self.slots.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
                manager.open("live", "", 30, "blocked-by-orphan-job")
            snapshot.assert_not_called()
            launch.assert_not_called()
        self.assertEqual(manager.active, {})
        self.assertIsNone(manager.authority.lease)
        self.assertEqual(manager.authority.queue, [])

    def test_untracked_cleanup_is_recovery_but_owned_preparing_is_not_unknown(self):
        journal = importlib.import_module(self.slots.__package__ + ".candidate_store")
        copy_id = uuid.uuid4().hex
        directory = self.db.root / "copy-records"
        directory.mkdir()
        record = {
            "copy_id": copy_id,
            "owner_client_key": "owner", "owner_principal_id": self.owner_id,
            "cleanup_state": "deleting",
            "cleanup_nonce": "old-consumer",
        }
        journal.atomic(
            directory / (copy_id + ".json"), journal.signed(record, self.db.key)
        )
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        state = manager.admission_state()
        self.assertTrue(state["managed"])
        self.assertTrue(
            any("copy cleanup" in reason for reason in state["recovery_blockers"])
        )
        with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
            manager.authority.enqueue("coordinator", uuid.uuid4().hex)
        record["cleanup_state"] = "cleanup_failed"
        journal.atomic(
            directory / (copy_id + ".json"), journal.signed(record, self.db.key)
        )
        preparing = uuid.uuid4().hex
        manager.db.write({"slot_id": preparing, "state": "preparing"})
        state = manager.admission_state()
        self.assertTrue(state["managed"])
        self.assertEqual(state["recovery_blockers"], ())
        nonce = uuid.uuid4().hex
        manager.authority.enqueue("coordinator", nonce)
        manager.authority.withdraw("coordinator", nonce)

    def test_corrupt_ledger_after_startup_stays_fail_closed(self):
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        identifier = uuid.uuid4().hex
        manager.db.write({"slot_id": identifier, "state": "closed"})
        path = manager.db.records_dir / (identifier + ".json")
        path.write_text(
            path.read_text(encoding="utf-8").replace('"closed"', '"ready"'),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
            manager.admission_state()
        self.assertTrue(self.slots.managed())
        for name in ("execute_bpy_script", "render_viewport"):
            with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
                with self.slots.admission(name):
                    self.fail("corrupt ledger effects")
        self.assertIsNone(manager.authority.lease)
        self.assertEqual(manager.authority.queue, [])

    def test_replay_copy_hash_pins_consumer_without_blocking_peer_ttl(self):
        journal = importlib.import_module(self.slots.__package__ + ".candidate_store")
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        path, intent, unused = manager.db.operation(
            self.owner_id, "copy", "replay", {"ttl_minutes": 30}
        )
        copy_id = intent["slot_id"]
        copy_dir = manager.copy_directory(copy_id)
        copy_dir.mkdir(parents=True)
        source = copy_dir / "source.blend"
        source.write_bytes(b"owned frozen snapshot")
        directory = manager.db.root / "copy-records"
        directory.mkdir()
        journal.atomic(
            directory / (copy_id + ".json"),
            journal.signed(
                {
                    "copy_id": copy_id,
                    "owner_client_key": "owner", "owner_principal_id": self.owner_id,
                    "snapshot_sha256": journal.sha(source),
                },
                manager.db.key,
            ),
        )
        peer = uuid.uuid4().hex
        peer_dir = manager.db.directory(peer)
        peer_dir.mkdir(parents=True)
        manager.db.write(
            {"slot_id": peer, "state": "ready", "expires_at": time.time() + 0.2}
        )
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time;time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        from s3_test_support import retain_owned
        retain_child = retain_owned(self,child)
        reader = threading.Thread(
            target=self.slots._drain, args=(child.stdout, peer_dir / "worker.log")
        )
        retain_child(reader)
        reader.start()
        with manager.lock:
            manager.active[peer] = {
                "process": child,
                "reader": reader,
                "deadline": time.time() + 0.2,
                "phase": "running",
                "stop_at": None,
            }
        entered = threading.Event()
        release = threading.Event()
        results = []
        actual = self.slots.sha

        def slow(path):
            if Path(path) == source:
                entered.set()
                release.wait(timeout=5)
            return actual(path)

        with patch.object(self.slots, "sha", slow):
            worker = threading.Thread(
                target=lambda: results.append(manager.save_copy(30, "replay"))
            )
            worker.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                with self.assertRaisesRegex(ValueError, "COPY_IN_USE"):
                    manager.cleanup_copy(copy_id, self.owner_id)
                deadline = time.monotonic() + 3
                while peer in manager.active and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertNotIn(peer, manager.active)
                self.assertIsNotNone(child.poll())
                self.assertTrue(manager.cleanup_tasks)
            finally:
                release.set()
                worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0]["copy_id"], copy_id)
        self.assertEqual(manager.cleanup_tasks, {})

    def test_restart_task_cannot_be_cancelled_or_cleaned_without_handles(self):
        identifier = uuid.uuid4().hex
        job_id = uuid.uuid4().hex
        self.db.write({"slot_id": identifier, "state": "ready", "pid": 12345})
        directory = self.db.root / "jobs"
        directory.mkdir()
        from_module = importlib.import_module(
            self.slots.__package__ + ".candidate_store"
        )
        record = {
            "job_id": job_id,
            "slot_id": identifier,
            "state": "running",
            "client_key": "owner", "principal_id": self.owner_id,
            "nonce": uuid.uuid4().hex,
        }
        from_module.atomic(
            directory / (job_id + ".json"), from_module.signed(record, self.db.key)
        )
        self.slots.initialize()
        manager = self.slots.MANAGER
        self.addCleanup(manager.shutdown)
        self.assertEqual(manager.read_job(job_id)["state"], "ownership_unknown")
        # Import the real task module with a schema-only renderer double, no bpy.
        helper = types.ModuleType(self.slots.__package__ + ".slot_render")
        helper.SCHEMA = {"properties": {}}
        with patch.dict(sys.modules, {self.slots.__package__ + ".slot_render": helper}):
            importlib.import_module(self.slots.__package__ + ".slot_jobs")
        for action in ("job_cancel", "job_cleanup"):
            with self.assertRaisesRegex(ValueError, "OWNERSHIP_UNKNOWN"):
                manager.job_control(
                    None, action, {"job_id": job_id, "client_key": "owner", "principal_id": self.owner_id}
                )
        self.assertEqual(manager.read_job(job_id)["state"], "ownership_unknown")
        self.assertIsNone(manager.authority.lease)
        self.assertEqual(manager.active, {})

    def test_publish_reconcile_rejects_new_stage_digest(self):
        manager = self.slots.Manager.__new__(self.slots.Manager)
        manager.db = self.db
        identifier = uuid.uuid4().hex
        directory = self.db.directory(identifier)
        directory.mkdir(parents=True)
        self.db.write(
            {"slot_id": identifier, "state": "ready", "slot_owner_client_key": "owner", "slot_owner_principal_id": self.owner_id}
        )
        destination = self.root / "published.blend"
        destination.write_bytes(b"old artifact")
        stage = directory / "publish.blend"
        stage.write_bytes(b"new artifact")
        args = {
            "output_path": str(destination),
            "operation_key": "publish",
            "objects": ["Cube"],
            "collection": "",
        }
        path, intent, _ = self.db.operation(
            self.owner_id, "publish", "publish", {"slot_id": identifier, **args}
        )
        intent.update(state="publishing", sha256=self.store.sha(destination))
        self.db.receipt(path, intent)
        with self.assertRaisesRegex(ValueError, "OPERATION_CONFLICT"):
            manager.publish(
                identifier, {"arguments": args, "sha256": self.store.sha(stage)}
            )
        self.assertEqual(destination.read_bytes(), b"old artifact")


if __name__ == "__main__":
    unittest.main()

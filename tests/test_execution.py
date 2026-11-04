"""The HTTP caller and Blender main-thread pump must agree about call effects."""

import importlib.util
from pathlib import Path
import threading
import unittest
import contextvars
import time


spec = importlib.util.spec_from_file_location(
    "bridge_execution", Path(__file__).resolve().parents[1] / "addon" / "blender_ai_bridge" / "execution.py"
)
execution = importlib.util.module_from_spec(spec)
spec.loader.exec_module(execution)


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        execution.clear()

    def test_context_is_captured_and_reset_after_mainthread_execution(self):
        actor = contextvars.ContextVar("test_actor", default="anonymous")
        results = []
        def caller():
            actor.set("creator-a")
            results.append(execution.submit(lambda: actor.get(), timeout=2))
        thread = threading.Thread(target=caller)
        thread.start()
        deadline = time.monotonic() + 1
        while not execution.pending_count() and time.monotonic() < deadline:
            time.sleep(.001)
        actor.set("main-b")
        execution.pump_once()
        thread.join(2)
        self.assertEqual(results, ["creator-a"])
        self.assertEqual(actor.get(), "main-b")

    def test_queued_timeout_never_runs(self):
        effects = []
        with self.assertRaises(execution.CallTimeout) as caught:
            execution.submit(lambda: effects.append("changed"), timeout=0.001)
        self.assertEqual(caught.exception.state, "cancelled")
        execution.pump_once()
        self.assertEqual(effects, [])
        self.assertEqual(execution.status(caught.exception.call_id)["effects"], "none")

    def test_running_timeout_has_retrievable_late_result(self):
        entered = threading.Event()
        release = threading.Event()
        timed_out = []

        def action():
            entered.set()
            release.wait(2)
            return {"value": 42}

        def caller():
            try:
                execution.submit(action, timeout=0.02)
            except execution.CallTimeout as exc:
                timed_out.append(exc)

        thread = threading.Thread(target=caller)
        thread.start()
        while not execution.pending_count():
            thread.join(0.001)
        pump = threading.Thread(target=execution.pump_once)
        pump.start()
        self.assertTrue(entered.wait(1))
        thread.join(1)
        self.assertEqual(timed_out[0].state, "running")
        self.assertEqual(execution.status(timed_out[0].call_id)["effects"], "unknown")
        release.set()
        pump.join(1)
        self.assertEqual(execution.status(timed_out[0].call_id)["result"], {"value": 42})

    def test_clear_wakes_waiter_as_cancelled(self):
        caught = []

        def caller():
            try:
                execution.submit(lambda: 1, timeout=2)
            except Exception as exc:
                caught.append(exc)

        thread = threading.Thread(target=caller)
        thread.start()
        while not execution.pending_count():
            thread.join(0.001)
        execution.clear()
        thread.join(1)
        self.assertIsInstance(caught[0], execution.CallCancelled)

    def test_operation_key_reuses_call_and_rejects_changed_payload(self):
        effects = []
        def action():
            effects.append(1)
            return "done"
        with self.assertRaises(execution.CallTimeout):
            execution.submit(action, timeout=0.001, operation_key="once", payload_hash="first")
        with self.assertRaises(execution.CallConflict):
            execution.submit(action, timeout=0.001, operation_key="once", payload_hash="changed")
        execution.pump_once()
        with self.assertRaises(execution.CallCancelled):
            execution.submit(action, timeout=0.001, operation_key="once", payload_hash="first")
        self.assertEqual(effects, [])

    def test_running_retry_with_same_key_returns_original_result(self):
        entered = threading.Event()
        release = threading.Event()
        outcomes = []
        effects = []

        def action():
            effects.append(1)
            entered.set()
            release.wait(2)
            return "original"

        def first():
            try:
                execution.submit(action, timeout=0.02, operation_key="running-retry", payload_hash="one")
            except execution.CallTimeout as exc:
                outcomes.append(exc)

        caller = threading.Thread(target=first)
        caller.start()
        while not execution.pending_count():
            caller.join(0.001)
        pump = threading.Thread(target=execution.pump_once)
        pump.start()
        self.assertTrue(entered.wait(1))
        caller.join(1)
        self.assertEqual(outcomes[0].state, "running")
        release.set()
        pump.join(1)
        self.assertEqual(execution.submit(action, timeout=0.1, operation_key="running-retry", payload_hash="one"), "original")
        self.assertEqual(effects, [1])


if __name__ == "__main__":
    unittest.main()

"""The HTTP caller and Blender main-thread pump must agree about call effects."""

import importlib.util
from pathlib import Path
import threading
import unittest
import contextvars
import time
import uuid
from unittest.mock import patch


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

    def test_pump_yields_at_time_budget_without_dropping_queued_calls(self):
        now = 0.0
        effects = []

        def action(label, seconds):
            nonlocal now
            effects.append(label)
            now += seconds

        calls = [
            execution.Call(action, (1, 0.003), {}),
            execution.Call(action, (2, 0.010), {}),
            execution.Call(action, (3, 0.0), {}),
        ]
        for call in calls:
            execution._QUEUE.put(call)

        with patch.object(execution.time, "perf_counter", lambda: now):
            self.assertEqual(execution.pump_once(), 1)
            self.assertEqual(effects, [1, 2])
            self.assertTrue(calls[0].event.is_set())
            self.assertTrue(calls[1].event.is_set())
            self.assertEqual(calls[2].state, "queued")
            self.assertFalse(calls[2].event.is_set())

            self.assertEqual(execution.pump_once(), 0)
            self.assertEqual(effects, [1, 2, 3])
            self.assertEqual(calls[2].state, "succeeded")

    def test_queued_timeout_never_runs(self):
        effects = []
        with self.assertRaises(execution.CallTimeout) as caught:
            execution.submit(lambda: effects.append("changed"), timeout=0.001)
        self.assertEqual(caught.exception.state, "cancelled")
        execution.pump_once()
        self.assertEqual(effects, [])
        self.assertEqual(execution.status(caught.exception.call_id)["effects"], "none")

    def test_running_timeout_has_retrievable_late_result(self):
        """Contract boundary, not wall-clock accuracy: timeout while already running."""
        entered = threading.Event()
        release = threading.Event()
        timed_out = []
        wait_timeouts = []
        barrier_errors = []
        original_call = execution.Call

        def action():
            entered.set()
            release.wait(2)
            return {"value": 42}

        def caller():
            try:
                execution.submit(action, timeout=0.02)
            except execution.CallTimeout as exc:
                timed_out.append(exc)

        def call_factory(*args, **kwargs):
            call = original_call(*args, **kwargs)
            actual_event = call.event
            actual_wait = actual_event.wait

            def wait_until_running(timeout=None):
                if actual_event.is_set():
                    return True
                wait_timeouts.append(timeout)
                if timeout != 0.02:
                    barrier_errors.append(f"unexpected wait timeout: {timeout!r}")
                if not entered.wait(1):
                    barrier_errors.append("pump did not enter the action before the bounded barrier expired")
                    return False
                if actual_event.is_set():
                    return True
                state = execution.status(call.id)["status"]
                if state != "running":
                    barrier_errors.append(f"action entered while call state was {state!r}")
                    return False
                if release.is_set():
                    barrier_errors.append("action was released before the running timeout boundary")
                    return actual_wait(timeout)
                return False

            actual_event.wait = wait_until_running
            return call

        thread = threading.Thread(target=caller)
        pump = threading.Thread(target=execution.pump_once)
        call_patch = patch.object(execution, "Call", call_factory)
        call_patch.start()
        try:
            thread.start()
            deadline = time.monotonic() + 1
            while not execution.pending_count() and time.monotonic() < deadline:
                thread.join(0.001)
            self.assertTrue(execution.pending_count(), "caller did not enqueue within the bounded startup window")
            pump.start()
            self.assertTrue(entered.wait(1))
            thread.join(1)
            self.assertFalse(thread.is_alive(), "caller did not observe the forced running-timeout boundary")
            self.assertEqual(wait_timeouts, [0.02])
            self.assertEqual(barrier_errors, [])
            self.assertEqual(timed_out[0].state, "running")
            self.assertEqual(execution.status(timed_out[0].call_id)["effects"], "unknown")
            release.set()
            pump.join(1)
            self.assertFalse(pump.is_alive(), "pump did not finish after release")
            self.assertEqual(execution.status(timed_out[0].call_id)["result"], {"value": 42})
        finally:
            release.set()
            if thread.ident is not None:
                thread.join(1)
            if pump.ident is not None:
                pump.join(1)
            call_patch.stop()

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
        """Contract boundary, not wall-clock accuracy: retry after running timeout."""
        entered = threading.Event()
        release = threading.Event()
        outcomes = []
        effects = []
        wait_timeouts = []
        barrier_errors = []
        original_call = execution.Call
        operation_key = "running-retry-" + uuid.uuid4().hex

        def action():
            effects.append(1)
            entered.set()
            release.wait(2)
            return "original"

        def first():
            try:
                execution.submit(action, timeout=0.02, operation_key=operation_key, payload_hash="one")
            except execution.CallTimeout as exc:
                outcomes.append(exc)

        def call_factory(*args, **kwargs):
            call = original_call(*args, **kwargs)
            actual_event = call.event
            actual_wait = actual_event.wait

            def wait_until_running(timeout=None):
                if actual_event.is_set():
                    return True
                wait_timeouts.append(timeout)
                if timeout != 0.02:
                    barrier_errors.append(f"unexpected wait timeout: {timeout!r}")
                if not entered.wait(1):
                    barrier_errors.append("pump did not enter the action before the bounded barrier expired")
                    return False
                if actual_event.is_set():
                    return True
                state = execution.status(call.id)["status"]
                if state != "running":
                    barrier_errors.append(f"action entered while call state was {state!r}")
                    return False
                if release.is_set():
                    barrier_errors.append("action was released before the running timeout boundary")
                    return actual_wait(timeout)
                return False

            actual_event.wait = wait_until_running
            return call

        caller = threading.Thread(target=first)
        pump = threading.Thread(target=execution.pump_once)
        call_patch = patch.object(execution, "Call", call_factory)
        call_patch.start()
        try:
            caller.start()
            deadline = time.monotonic() + 1
            while not execution.pending_count() and time.monotonic() < deadline:
                caller.join(0.001)
            self.assertTrue(execution.pending_count(), "caller did not enqueue within the bounded startup window")
            pump.start()
            self.assertTrue(entered.wait(1))
            caller.join(1)
            self.assertFalse(caller.is_alive(), "caller did not observe the forced running-timeout boundary")
            self.assertEqual(wait_timeouts, [0.02])
            self.assertEqual(barrier_errors, [])
            self.assertEqual(outcomes[0].state, "running")
            release.set()
            pump.join(1)
            self.assertFalse(pump.is_alive(), "pump did not finish after release")
            self.assertEqual(execution.submit(action, timeout=0.1, operation_key=operation_key, payload_hash="one"), "original")
            self.assertEqual(effects, [1])
        finally:
            release.set()
            if caller.ident is not None:
                caller.join(1)
            if pump.ident is not None:
                pump.join(1)
            call_patch.stop()


if __name__ == "__main__":
    unittest.main()

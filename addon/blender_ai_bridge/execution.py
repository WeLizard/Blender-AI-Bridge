# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread call pump and bounded, thread-safe call outcomes.

Only pump_once executes work. HTTP threads may inspect status without touching bpy.
"""

from __future__ import annotations

import contextvars
import queue
import threading
import time
import traceback
import uuid

_QUEUE: "queue.Queue[Call]" = queue.Queue()
_CALLS = {}
_KEYS = {}
_LOCK = threading.Lock()
_MAX_TERMINAL = 32
_TERMINAL_TTL = 900
_PUMP_BUDGET_SECONDS = 0.008


class CallTimeout(TimeoutError):
    def __init__(self, call_id, state, timeout):
        self.call_id = call_id
        self.state = state
        super().__init__(f"Tool did not finish within {timeout}s; call {call_id} is {state}")


class CallCancelled(RuntimeError):
    def __init__(self, call_id):
        self.call_id = call_id
        super().__init__(f"Call {call_id} was cancelled before execution")


class CallConflict(ValueError):
    pass


class Call:
    __slots__ = ("id", "fn", "args", "kwargs", "event", "result", "error", "traceback_text", "state", "finished_at", "operation_key", "payload_hash", "context", "actor")

    def __init__(self, fn, args, kwargs, operation_key=None, payload_hash=None, actor=None):
        self.id = uuid.uuid4().hex
        self.actor = dict(actor or {})
        self.context = contextvars.copy_context()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.event = threading.Event()
        self.result = None
        self.error = None
        self.traceback_text = None
        self.state = "queued"
        self.finished_at = None
        self.operation_key = operation_key
        self.payload_hash = payload_hash


def _prune_locked():
    now = time.monotonic()
    terminal = sorted(
        (call for call in _CALLS.values() if call.finished_at is not None),
        key=lambda call: call.finished_at,
    )
    expired = {call.id for call in terminal if now - call.finished_at > _TERMINAL_TTL}
    expired.update(call.id for call in terminal[:max(0, len(terminal) - _MAX_TERMINAL)])
    for call_id in expired:
        call = _CALLS.pop(call_id, None)
        if call is not None and call.operation_key is not None:
            _KEYS.pop(call.operation_key, None)


def _cancel_queued_locked(call):
    if call.state != "queued":
        return False
    call.state = "cancelled"
    call.finished_at = time.monotonic()
    call.context = None
    call.fn = None
    call.args = ()
    call.kwargs = {}
    call.event.set()
    return True


def submit(fn, args=(), kwargs=None, timeout=600, operation_key=None, payload_hash=None, actor=None):
    if operation_key is not None and (not isinstance(operation_key, str) or not operation_key or not payload_hash):
        raise ValueError("operation_key requires a nonempty key and payload_hash")
    with _LOCK:
        _prune_locked()
        existing_id = _KEYS.get(operation_key) if operation_key is not None else None
        if existing_id is not None:
            call = _CALLS[existing_id]
            if call.payload_hash != payload_hash:
                raise CallConflict("operation_key was already used with different tool arguments or scene")
        else:
            call = Call(fn, args, kwargs or {}, operation_key, payload_hash, actor)
            _CALLS[call.id] = call
            if operation_key is not None:
                _KEYS[operation_key] = call.id
            _QUEUE.put(call)
    completed = call.event.wait(timeout)
    with _LOCK:
        if not completed and call.state == "queued":
            _cancel_queued_locked(call)
            raise CallTimeout(call.id, "cancelled", timeout)
        if call.state == "running":
            raise CallTimeout(call.id, "running", timeout)
        if call.state == "cancelled":
            raise CallCancelled(call.id)
        error = call.error
        result = call.result
    if error is not None:
        raise error
    return result


def status(call_id):
    with _LOCK:
        _prune_locked()
        call = _CALLS.get(call_id)
        if call is None:
            return None
        payload = {
            "call_id": call.id,
            "creator": dict(call.actor),
            "status": call.state,
            "effects": "none" if call.state == "cancelled" else "unknown" if call.state in {"queued", "running"} else "possible",
        }
        if call.state == "succeeded":
            payload["result"] = call.result
        elif call.state == "failed":
            payload["error"] = f"{type(call.error).__name__}: {call.error}"
        return payload


def pending_count():
    return _QUEUE.qsize()


def pump_once(max_calls=16):
    deadline = time.perf_counter() + _PUMP_BUDGET_SECONDS
    for index in range(max_calls):
        # Always dequeue one item, then check before taking another from the FIFO.
        if index and time.perf_counter() >= deadline:
            break
        try:
            call = _QUEUE.get_nowait()
        except queue.Empty:
            return 0
        with _LOCK:
            if call.state == "cancelled":
                continue
            call.state = "running"
        try:
            result = call.context.run(call.fn, *call.args, **call.kwargs)
            error = None
            traceback_text = None
        except Exception as exc:
            result = None
            error = exc
            traceback_text = traceback.format_exc()
        with _LOCK:
            call.result = result
            call.error = error
            call.traceback_text = traceback_text
            call.state = "failed" if error is not None else "succeeded"
            call.finished_at = time.monotonic()
            call.context = None
            call.fn = None
            call.args = ()
            call.kwargs = {}
            call.event.set()
            _prune_locked()
    return _QUEUE.qsize()


def clear():
    with _LOCK:
        while True:
            try:
                call = _QUEUE.get_nowait()
            except queue.Empty:
                break
            _cancel_queued_locked(call)
        _prune_locked()

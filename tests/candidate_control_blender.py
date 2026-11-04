"""Native Windows child cancellation, creator identity and reader completion race."""
from pathlib import Path
import json
import os
import sys
import threading
import time
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy
import blender_ai_bridge
from blender_ai_bridge import client_context
from blender_ai_bridge.tools import call_tool, candidate_tasks as tasks
from candidate_blender import fixture

assert bpy.app.background and os.environ.get(tasks.ROOT_ENV)
checks = {}
release = threading.Event()
blender_ai_bridge.register()
def call(name, **arguments):
    response = call_tool(name, arguments)
    body = response.get("structuredContent") or {}
    return (body if response.get("isError") else body.get("data", body)), bool(response.get("isError"))
def okay(name, **arguments):
    result, error = call(name, **arguments)
    assert not error, result
    return result
def wait(job_id, terminal=True):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = okay("candidate_status", job_id=job_id)
        if result["state"] not in {"running", "cancelling"}: return result
        time.sleep(.02)
    raise AssertionError("owned native job did not settle")
source_tokens = {}
def submit(key):
    namespace = (client_context.identity()["client_key"], key)
    if namespace not in source_tokens:
        source_tokens[namespace] = okay("candidate_inspect")
    source = source_tokens[namespace]
    return okay("candidate_translate", source_token=source["source_token"], target="CandidateCube", delta_xyz=[.1, .2, .3], operation_key=key)
a = client_context.validate("native-a", "Creator", "1")
b = client_context.validate("native-b", "Inspector", "2")
try:
    fixture()
    with client_context.scope(a):
        client_context.set_lease("shared", "CreatorLease")
        first = submit("same-durable-key")
    with client_context.scope(b):
        client_context.set_lease("shared", "InspectorLease")
        cancelled = okay("candidate_cancel", job_id=first["job_id"])
        final = wait(first["job_id"])
        checks["native_owned_child_cancelled"] = final["state"] == "cancelled"
        checks["creator_not_relabelled_by_canceller"] = final["creator"]["client_key"] == "native-a" and final["creator"]["lease_label"] == "CreatorLease"
        rejected, error = call("candidate_accept", job_id=first["job_id"], expected_result_sha256="unused", output_path=str(Path(os.environ[tasks.ROOT_ENV]).parent/"must-not-exist.blend"), operation_key="cannot-accept")
        checks["cancelled_cannot_publish"] = error and rejected["errors"][0]["code"] == "NOT_VERIFIED"
    with client_context.scope(a):
        replay = submit("same-durable-key")
        checks["durable_own_replay"] = replay["job_id"] == first["job_id"] and replay["state"] == "cancelled"
    original = tasks._drain
    def delayed_reader(pipe, path):
        original(pipe, path)
        release.wait(timeout=30)
    with client_context.scope(b), patch.object(tasks, "_drain", delayed_reader):
        second = submit("same-durable-key")
        checks["durable_other_client_independent"] = second["job_id"] != first["job_id"]
        owned = tasks.ACTIVE[second["job_id"]]
        deadline = time.monotonic() + 30
        while owned["process"].poll() is None and time.monotonic() < deadline: time.sleep(.02)
        assert owned["process"].poll() == 0
        assert owned["reader"].is_alive()
        started = time.monotonic()
        pending = okay("candidate_cancel", job_id=second["job_id"])
        checks["exit_reader_race_nonblocking_pending"] = time.monotonic() - started < .25 and pending["state"] == "running" and pending["cancellation_outcome"] == "pending"
        checks["reader_race_admission_retained"] = bool(tasks._blocker())
        release.set()
        final = wait(second["job_id"])
        checks["completion_wins_verified_after_drain"] = final["state"] == "verified"
        checks["all_native_children_reaped"] = not tasks.ACTIVE
    print("CANDIDATE_CONTROL_NATIVE_CHECKS " + json.dumps(checks, sort_keys=True), flush=True)
    assert all(checks.values()), checks
    print("CANDIDATE_CONTROL_NATIVE_OK", flush=True)
finally:
    release.set()
    blender_ai_bridge.unregister()

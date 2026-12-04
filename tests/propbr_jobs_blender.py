# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise BAB-52 admission and durable lifecycle with real owned child processes."""

import hashlib
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy
import blender_ai_bridge as bridge
from blender_ai_bridge import prefs, principal_auth, propbr_ui, server
from blender_ai_bridge.tools import propbr_jobs, render_jobs


FIXTURE = r"""
import hashlib
import json
from pathlib import Path
import sys
import time

request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
output, mode = Path(sys.argv[2]), sys.argv[3]
if mode in {"sleep", "published_early"}:
    if mode == "sleep":
        time.sleep(120)
if mode == "missing":
    sys.exit(0)
output.mkdir()
if mode == "malformed":
    (output / "result.json").write_text("{ broken", encoding="utf-8")
    sys.exit(0)
operation = request["operation"]
report = {
    "schema": "propbr.host/1", "operation": operation,
    "status": "audit_failed" if mode == "audit_mismatch" else "ok",
    "passed": mode != "audit_mismatch",
    "source_sha256": request["inputs"]["glb"]["sha256"],
    "artifacts": {},
}
name = "audit/audit.json" if operation == "audit" else "inspect.json"
target = output / name
target.parent.mkdir(exist_ok=True)
target.write_bytes(b'{}')
report["artifacts"]["report"] = {"path": name, "sha256": hashlib.sha256(b'{}').hexdigest()}
if mode == "escape":
    report["artifacts"]["report"]["path"] = "../request.json"
if mode == "digest":
    report["source_sha256"] = "0" * 64
(output / "result.json").write_text(json.dumps(report), encoding="utf-8")
if mode == "published_early":
    time.sleep(120)
sys.exit(1 if mode in {"audit_mismatch", "exit_disagrees"} else 0)
"""


def call(actor, name, **parameters):
    with principal_auth.scope(actor):
        response = server.registry.call_tool(name, parameters)
    return response["structuredContent"]


def code(envelope):
    return (envelope.get("errors") or [{}])[0].get("code")


def job(envelope):
    assert envelope["status"] == "complete", envelope
    return envelope["data"]["job"]


def until(condition, action=lambda: None, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        action()
        result = condition()
        if result:
            return result
        time.sleep(0.06)
    raise AssertionError("lifecycle did not reach expected state")


def main():
    assert bpy.app.background and not bpy.data.filepath
    executable = Path(os.environ["BAB52_TEST_PROPBR_PYTHON"])
    assert executable.is_file()
    real_popen = subprocess.Popen
    real_get = prefs.get
    configured = {"python": str(executable)}
    mode = {"case": "success"}
    calls = []

    def get_pref(name, default):
        return configured["python"] if name == "propbr_python" else real_get(name, default)

    def child(command, *args, **kwargs):
        calls.append(command[2:5])
        if command[2:5] == ["-m", "propbr.host", "run"]:
            assert command == [str(executable), "-I", "-m", "propbr.host", "run", "--request", command[6], "--out", command[8]]
            assert kwargs["shell"] is False
            command = [str(executable), "-I", "-c", FIXTURE, command[6], command[8], mode["case"]]
        return real_popen(command, *args, **kwargs)

    checks = []
    with (
        tempfile.TemporaryDirectory(prefix="bridge-propbr-") as directory,
        patch.object(prefs, "get", get_pref),
        patch.object(render_jobs.subprocess, "Popen", child),
    ):
        tmp = Path(directory)
        paths = {name: tmp / filename for name, filename in {
            "glb": "copy.glb", "scan_bundle": "scan.zip", "bake_bundle": "bake.zip",
        }.items()}
        for path in paths.values():
            path.write_bytes(b"fixture bytes")
        input_records = {name: {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                         for name, path in paths.items()}
        actual_fstat = os.fstat

        def windows_handle_stamp(fd):
            stat = actual_fstat(fd)
            return SimpleNamespace(
                st_dev=stat.st_dev, st_ino=stat.st_ino, st_size=stat.st_size,
                st_mtime_ns=stat.st_mtime_ns, st_ctime_ns=paths["glb"].stat().st_ctime_ns + 1,
            )

        pinned = Queue()
        with patch.object(propbr_ui.os, "fstat", windows_handle_stamp):
            propbr_ui._pin_inputs({"glb": str(paths["glb"])}, pinned, Event())
        values, error = pinned.get_nowait()
        assert error is None
        assert values["glb"] == (input_records["glb"], propbr_ui._stamp(paths["glb"].stat()))
        altered = tmp / "drift.glb"
        altered.write_bytes(b"first revision")
        samples = []

        def drifting_handle(fd):
            samples.append(fd)
            if len(samples) == 2:
                altered.write_bytes(b"longer changed revision")
            return actual_fstat(fd)

        with patch.object(propbr_ui.os, "fstat", drifting_handle):
            propbr_ui._pin_inputs({"glb": str(altered)}, pinned, Event())
        values, error = pinned.get_nowait()
        assert values is None and "changed while being checked" in error
        checks.append("panel accepts Windows ctime differences and refuses real input drift")
        scene_before = (bpy.data.filepath, tuple(obj.name for obj in bpy.context.scene.objects))
        bridge.register()
        try:
            server.start()
            authority = principal_auth.AUTHORITY

            def actor(role):
                return authority.authenticate(authority.grant(role)["credential"])

            writer, stranger, reader = actor("writer"), actor("writer"), actor("reader")
            inputs = {"glb": input_records["glb"]}

            def submit(operation="inspect", job_inputs=None, **options):
                return job(call(writer, "submit_propbr_job", operation=operation,
                                inputs=inputs if job_inputs is None else job_inputs, params={}, **options))

            def record(job_id, status):
                current = render_jobs._read_record(job_id)
                return current if current["status"] == status else None

            added = call(reader, "get_capabilities", session_id="propbr-tests")
            assert added["data"]["propbr"]["configured"] and not calls
            selected = call(reader, "describe_propbr_operation", operation="scan")
            assert selected["data"]["operation"] == "scan"
            assert calls == [["-m", "propbr", "describe"]], calls
            checks.append("metadata has no spawn and describe uses one selector")
            assert code(call(reader, "submit_propbr_job", operation="inspect", inputs=inputs, params={})) == "ROLE_FORBIDDEN"
            assert code(call(writer, "submit_propbr_job", operation="inspect", inputs=inputs, params={}, argv=[])) == "INVALID_INPUT"
            assert code(call(writer, "submit_propbr_job", operation="scan", inputs=inputs,
                             params={"zone": "n3.p0", "atlas_size": "128"})) == "INVALID_INPUT"
            assert code(call(writer, "submit_propbr_job", operation="scan", inputs=inputs,
                             params={"zone": "n3.p0", "box": [1, 0, 0, 0, 1, 1]})) == "INVALID_INPUT"
            assert code(call(writer, "submit_propbr_job", operation="audit", inputs=inputs, params={})) == "INVALID_INPUT"
            assert code(call(writer, "submit_propbr_job", operation="inspect",
                             inputs={"glb": {"path": str(paths["glb"]), "sha256": "bad"}}, params={})) == "INVALID_INPUT"
            checks.append("trusted roles, selectors and typed inputs")

            mode["case"] = "published_early"
            running = submit()
            identifier = running["job_id"]
            holder = render_jobs.ACTIVE[identifier]
            row = render_jobs._read_record(identifier)
            until(lambda: (Path(row["output_path"]) / "result.json").is_file())
            running = job(call(writer, "get_render_job", job_id=identifier))
            assert running["status"] == "running" and running["result"] is None
            assert code(call(stranger, "cancel_render_job", job_id=identifier)) == "JOB_OWNER_MISMATCH"
            assert code(call(stranger, "get_render_job", job_id=identifier)) == "JOB_OWNER_MISMATCH"
            assert not call(stranger, "list_render_jobs")["data"]["jobs"]
            assert code(call(writer, "submit_propbr_job", operation="inspect", inputs=inputs, params={})) == "BUSY"
            queued = submit(queue=True)
            assert queued["status"] == "queued"
            assert call(writer, "cancel_render_job", job_id=queued["job_id"])["data"]["cancelled"]
            assert queued["job_id"] not in render_jobs.ACTIVE
            del render_jobs.ACTIVE[identifier]
            try:
                assert code(call(writer, "cancel_render_job", job_id=identifier)) == "CAPABILITY_UNAVAILABLE"
                assert holder.poll() is None
            finally:
                render_jobs.ACTIVE[identifier] = holder
            assert call(writer, "cancel_render_job", job_id=identifier)["data"]["cancelled"]
            assert holder.poll() is not None
            assert job(call(writer, "get_render_job", job_id=identifier))["result"] is None
            checks.append("queued/running cancel, early receipt, owner isolation, unattached refusal")

            mode["case"] = "sleep"
            timed = submit(timeout_seconds=1)
            timed_id = timed["job_id"]
            # Drive the registered maintenance callback in a factory background
            # script. The GUI acceptance exercises delivery by Blender's event loop.
            assert bpy.app.timers.is_registered(render_jobs._queue_tick)
            until(lambda: record(timed_id, "timeout"), render_jobs._queue_tick)
            assert render_jobs.ACTIVE[timed_id].poll() is not None
            assert render_jobs._queue_tick() is None
            assert not render_jobs.QUEUE_TIMER["scheduled"]
            checks.append("owner-side deadline settles without MCP status polling")

            mode["case"] = "missing"
            race = submit()
            race_id = race["job_id"]
            original = render_jobs.ACTIVE[race_id]
            assert original.wait(timeout=10) == 0
            with patch.object(original, "poll", side_effect=[None, 0, 0, 0]):
                interrupted = render_jobs._refresh(render_jobs._read_record(race_id))
            assert interrupted["status"] == "running" and interrupted.get("result") is None
            # Simulate the exit after the callback's queue refresh and before
            # its reschedule check. A terminal receipt is still outstanding.
            with patch.object(render_jobs, "_start_next_queued"):
                assert render_jobs._queue_tick() == 0.5
            failed = until(lambda: record(race_id, "failed"), render_jobs._queue_tick)
            assert "PROPBR_RECEIPT_INVALID" in failed["error"]
            checks.append("exit at poll boundary retains timer and still validates receipt")

            for fixture in ("missing", "malformed", "escape", "digest", "exit_disagrees"):
                mode["case"] = fixture
                item = submit()
                failed = until(lambda: record(item["job_id"], "failed"), render_jobs._queue_tick)
                assert failed["result"] is None and "PROPBR_RECEIPT_INVALID" in failed["error"], (fixture, failed)
            checks.append("reject missing/malformed/escaped/mismatched receipts even after process exit")

            mode["case"] = "audit_mismatch"
            audit = submit("audit", input_records)
            audit_id = audit["job_id"]
            result = until(lambda: record(audit_id, "completed"), render_jobs._queue_tick)
            assert result["exit_code"] == 1 and result["result"]["passed"] is False
            assert result["result"]["artifacts"]["report"]["path"] == "audit/audit.json"
            assert not call(writer, "cancel_render_job", job_id=audit_id)["data"]["cancelled"]
            checks.append("audit verdict accessible and late cancel leaves it intact")

            mode["case"] = "sleep"
            stop_id = submit()["job_id"]
            pending_id = submit(queue=True)["job_id"]
        finally:
            bridge.unregister()
        assert render_jobs.ACTIVE[stop_id].poll() is not None
        assert record(stop_id, "cancelled") and record(pending_id, "cancelled")
        assert not bpy.app.timers.is_registered(render_jobs._queue_tick)
        assert scene_before == (bpy.data.filepath, tuple(obj.name for obj in bpy.context.scene.objects))
        assert all(path.read_bytes() == b"fixture bytes" for path in paths.values())
        checks.append("unregister reaps child and timer, input and scene remain intact")
    print("PROPBR_JOBS_OK", json.dumps(checks))


if __name__ == "__main__":
    main()

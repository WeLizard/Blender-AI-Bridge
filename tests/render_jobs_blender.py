# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for durable child-process render jobs."""

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402
from blender_ai_bridge.tools import render_jobs  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="bridge-render-jobs-"))
    previous_root = render_jobs.JOB_ROOT
    job_id = None
    seq_id = None
    mp4_id = None
    export_id = None
    slow_id = None
    queued_id = None
    cancelled_queued_id = None
    checks = {}
    try:
        render_jobs.JOB_ROOT = tmp
        scene = bpy.context.scene
        if scene.camera is None:
            bpy.ops.object.camera_add(location=(0, -5, 1))
            scene.camera = bpy.context.active_object
        scene.render.resolution_x = 64
        scene.render.resolution_y = 64
        scene.render.resolution_percentage = 100
        original_filepath = bpy.data.filepath

        result, submitted = call(
            "submit_render_job",
            {"frame": 1, "width": 64, "height": 64, "samples": 1, "timeout_seconds": 120},
        )
        data = submitted.get("data") or {}
        job = data.get("job") or {}
        job_id = job.get("job_id")
        checks["submit_success"] = (
            not result.get("isError")
            and submitted.get("status") == "complete"
            and bool(job_id)
            and job.get("status") == "running"
            and data.get("job_dir") == str(tmp / job_id)
        )
        checks["open_file_unchanged"] = (
            data.get("job", {}).get("current_filepath_unchanged") is True
            and bpy.data.filepath == original_filepath
        )
        checks["snapshot_written"] = (tmp / job_id / "scene.blend").is_file() if job_id else False

        deadline = time.time() + 120
        final = None
        while time.time() < deadline:
            _, current = call("get_render_job", {"job_id": job_id})
            final = current.get("data", {}).get("job") or {}
            if final.get("status") in ("completed", "failed", "cancelled", "timeout"):
                break
            time.sleep(0.5)
        checks["finished"] = final is not None and final.get("status") == "completed"
        output = Path(final.get("result", {}).get("output_path") or "") if final else Path("")
        checks["png_written"] = output.is_file() and output.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        checks["result_ok"] = bool(final and final.get("result", {}).get("ok"))
        checks["record_persisted"] = (tmp / job_id / "job.json").is_file() if job_id else False

        listed_result, listed = call("list_render_jobs", {"limit": 10})
        listed_jobs = (listed.get("data") or {}).get("jobs", [])
        checks["list_contains"] = (
            not listed_result.get("isError")
            and any(item.get("job_id") == job_id and item.get("status") == "completed" for item in listed_jobs)
        )

        cancel_result, cancelled = call("cancel_render_job", {"job_id": job_id})
        checks["cancel_finished_is_noop"] = (
            not cancel_result.get("isError")
            and (cancelled.get("data") or {}).get("cancelled") is False
        )

        missing_result, missing = call("get_render_job", {"job_id": "no-such-job"})
        checks["unknown_job"] = missing_result.get("isError") is True and code(missing) == "JOB_NOT_FOUND"

        log_path = Path(final.get("log_path") or "") if final else Path("")
        if log_path.is_file():
            checks["log_written"] = log_path.stat().st_size >= 0
        else:
            checks["log_written"] = False

        sequence_result, sequence = call(
            "submit_render_job",
            {"frame": 1, "frame_end": 2, "step": 1, "width": 32, "height": 32, "samples": 1, "format": "PNG", "timeout_seconds": 120},
        )
        seq_job = (sequence.get("data") or {}).get("job") or {}
        seq_id = seq_job.get("job_id")
        seq_final = None
        for _ in range(240):
            _, current = call("get_render_job", {"job_id": seq_id})
            seq_final = (current.get("data") or {}).get("job") or {}
            if seq_final.get("status") in ("completed", "failed", "cancelled", "timeout"):
                break
            time.sleep(0.5)
        seq_result = seq_final.get("result") or {}
        seq_paths = [Path(item) for item in seq_result.get("frame_paths", [])]
        checks["sequence_complete"] = (
            not sequence_result.get("isError")
            and seq_final.get("kind") == "render_animation"
            and seq_final.get("status") == "completed"
            and len(seq_paths) == 2
            and all(path.is_file() and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" for path in seq_paths)
            and seq_final.get("progress", {}).get("percent") == 100.0
        )

        mp4_result, mp4 = call(
            "submit_render_job",
            {"frame": 1, "frame_end": 2, "step": 1, "width": 32, "height": 32, "samples": 1, "format": "MP4", "timeout_seconds": 120},
        )
        mp4_job = (mp4.get("data") or {}).get("job") or {}
        mp4_id = mp4_job.get("job_id")
        mp4_final = None
        for _ in range(240):
            _, current = call("get_render_job", {"job_id": mp4_id})
            mp4_final = (current.get("data") or {}).get("job") or {}
            if mp4_final.get("status") in ("completed", "failed", "cancelled", "timeout"):
                break
            time.sleep(0.5)
        mp4_path = Path((mp4_final.get("result") or {}).get("output_path") or "")
        checks["mp4_complete"] = (
            not mp4_result.get("isError")
            and mp4_final.get("kind") == "render_animation"
            and mp4_final.get("status") == "completed"
            and mp4_path.is_file()
            and mp4_path.stat().st_size > 0
        )

        export_result, export = call(
            "submit_export_job",
            {"format": "glb", "target_scope": "scene", "timeout_seconds": 120},
        )
        export_job = (export.get("data") or {}).get("job") or {}
        export_id = export_job.get("job_id")
        export_final = None
        for _ in range(240):
            _, current = call("get_render_job", {"job_id": export_id})
            export_final = (current.get("data") or {}).get("job") or {}
            if export_final.get("status") in ("completed", "failed", "cancelled", "timeout"):
                break
            time.sleep(0.5)
        export_path = Path((export_final.get("result") or {}).get("output_path") or "")
        checks["export_complete"] = (
            not export_result.get("isError")
            and export_final.get("kind") == "export"
            and export_final.get("status") == "completed"
            and export_path.is_file()
            and export_path.suffix == ".glb"
            and export_path.read_bytes()[:4] == b"glTF"
        )

        slow_result, slow = call(
            "submit_render_job",
            {"frame": 1, "width": 1024, "height": 1024, "samples": 4096, "timeout_seconds": 120},
        )
        slow_job = (slow.get("data") or {}).get("job") or {}
        slow_id = slow_job.get("job_id")
        busy_result, busy = call(
            "submit_render_job",
            {"frame": 1, "width": 64, "height": 64, "samples": 1, "timeout_seconds": 120},
        )
        checks["busy_guard"] = busy_result.get("isError") is True and code(busy) == "BUSY"

        queued_result, queued = call(
            "submit_render_job",
            {"frame": 1, "width": 32, "height": 32, "samples": 1, "timeout_seconds": 120, "queue": True},
        )
        queued_job = (queued.get("data") or {}).get("job") or {}
        queued_id = queued_job.get("job_id")
        checks["queue_append"] = (
            not queued_result.get("isError")
            and queued.get("status") == "complete"
            and (queued.get("data") or {}).get("queued") is True
            and (queued.get("data") or {}).get("queue_position") == 1
            and queued_job.get("status") == "queued"
        )
        cancelled_queued_result, cancelled_queued = call(
            "submit_render_job",
            {"frame": 1, "width": 32, "height": 32, "samples": 1, "timeout_seconds": 120, "queue": True},
        )
        cancelled_queued_id = ((cancelled_queued.get("data") or {}).get("job") or {}).get("job_id")
        checks["queue_position"] = (cancelled_queued.get("data") or {}).get("queue_position") == 2
        busy_queued_result, busy_queued = call(
            "submit_render_job",
            {"frame": 1, "width": 32, "height": 32, "samples": 1, "timeout_seconds": 120},
        )
        checks["busy_includes_queue"] = busy_queued_result.get("isError") is True and code(busy_queued) == "BUSY"
        cancel_queued_result, cancel_queued = call("cancel_render_job", {"job_id": cancelled_queued_id})
        cancel_queued_data = cancel_queued.get("data") or {}
        checks["cancel_queued"] = (
            not cancel_queued_result.get("isError")
            and cancel_queued_data.get("cancelled") is True
            and (cancel_queued_data.get("job") or {}).get("status") == "cancelled"
        )

        cancel_result, cancel = call("cancel_render_job", {"job_id": slow_id})
        cancel_data = cancel.get("data") or {}
        checks["cancel_running"] = (
            not cancel_result.get("isError")
            and cancel_data.get("cancelled") is True
            and (cancel_data.get("job") or {}).get("status") == "cancelled"
        )
        queued_final = None
        for _ in range(240):
            _, current = call("get_render_job", {"job_id": queued_id})
            queued_final = (current.get("data") or {}).get("job") or {}
            if queued_final.get("status") in ("completed", "failed", "cancelled", "timeout"):
                break
            time.sleep(0.5)
        queued_output = Path((queued_final or {}).get("result", {}).get("output_path") or "")
        checks["queue_starts_after_cancel"] = (
            (queued_final or {}).get("status") == "completed"
            and queued_output.is_file()
            and queued_output.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        )
    finally:
        try:
            for target in (job_id, seq_id, mp4_id, export_id, slow_id, queued_id, cancelled_queued_id):
                if target:
                    call("cancel_render_job", {"job_id": target})
        except Exception:
            pass
        render_jobs.JOB_ROOT = previous_root
        shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps({"checks": checks, "job": final, "mp4": mp4_final, "sequence": seq_final, "export": export_final}, indent=2))
    print("RENDER_JOBS_OK" if all(checks.values()) else "RENDER_JOBS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

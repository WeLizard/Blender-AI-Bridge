# SPDX-License-Identifier: GPL-3.0-or-later
"""Typed Cycles mesh-map and PBR-channel baking jobs (TZ_MIDPOLY_PAINTING T1).

Runs on a temp snapshot in a durable child Blender process via the render_jobs FIFO queue,
preserving the open scene (no objects, materials, slots, or saved filepath changed).
Supports polling via get_render_job / list_render_jobs and cancellation via cancel_render_job.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import uuid

import bpy

from .. import client_context
from . import render_jobs, worker_admission
from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

BAKE_MAP_TYPES = (
    "curvature",
    "ao",
    "ws_normal",
    "position",
    "thickness",
    "ts_normal",
    "pbr_base_color",
    "pbr_roughness",
    "pbr_metallic",
)
DEFAULT_MAPS = ("curvature", "ao", "ws_normal", "position", "thickness")
APPROXIMATE_MAPS = frozenset({"curvature", "thickness"})
FILE_FORMATS = ("PNG16", "PNG8", "EXR")
DEVICES = ("CPU", "GPU", "AUTO")
WORKER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bake_maps_worker.py")


def _find_object(identifier):
    scene = bpy.context.scene
    obj = scene.objects.get(str(identifier))
    if obj is not None:
        return obj
    try:
        uid = int(identifier)
    except (TypeError, ValueError):
        return None
    return next((item for item in scene.objects if getattr(item, "session_uid", None) == uid), None)


def _safe_stem(name):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "object")).strip("._")
    return (cleaned or "object")[:48]


def bake_mesh_maps(
    object_id,
    maps=None,
    uv_layer="",
    resolution=1024,
    samples=32,
    margin=16,
    ray_distance=1.0,
    only_local_ao=True,
    file_format="PNG16",
    device="CPU",
    output_dir="",
    overwrite=False,
    timeout_seconds=1800,
    queue=False,
):
    request_id = _request()
    if not os.path.isfile(WORKER_SCRIPT):
        return _error("CAPABILITY_UNAVAILABLE", "bake_maps_worker.py is missing", {}, request_id)

    blocked = worker_admission.blocker("legacy_render")
    if blocked:
        return _error("BUSY", blocked, {}, request_id)

    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found in active scene", {}, request_id)
    if obj.type != "MESH" or obj.data is None:
        return _error("INVALID_INPUT", f"Object '{obj.name}' is {obj.type}, expected MESH", {}, request_id)
    if obj.mode == "EDIT" or obj.data.is_editmode:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            f"Object '{obj.name}' is in Edit Mode; exit Edit Mode before baking",
            {"object": obj.name},
            request_id,
        )
    me = obj.data
    if not me.polygons:
        return _error("CAPABILITY_UNAVAILABLE", f"Mesh '{obj.name}' has no polygons to bake", {}, request_id)

    uv = me.uv_layers.get(str(uv_layer)) if uv_layer else me.uv_layers.active
    if uv is None:
        return _error(
            "UV_UNAVAILABLE",
            f"UV layer '{uv_layer}' not found on '{obj.name}'" if uv_layer else f"Mesh '{obj.name}' has no active UV layer",
            {"available": [item.name for item in me.uv_layers]},
            request_id,
        )

    req_maps = list(dict.fromkeys(str(m) for m in (maps if maps is not None else DEFAULT_MAPS)))
    if not req_maps:
        return _error("INVALID_INPUT", "maps must be non-empty", {"allowed": list(BAKE_MAP_TYPES)}, request_id)
    bad_maps = [m for m in req_maps if m not in BAKE_MAP_TYPES]
    if bad_maps:
        return _error("INVALID_INPUT", f"Unsupported map types: {bad_maps}", {"allowed": list(BAKE_MAP_TYPES)}, request_id)

    fmt = str(file_format or "PNG16").upper()
    if fmt not in FILE_FORMATS:
        return _error("INVALID_INPUT", f"Unsupported file_format '{fmt}'", {"allowed": list(FILE_FORMATS)}, request_id)
    dev = str(device or "CPU").upper()
    if dev not in DEVICES:
        return _error("INVALID_INPUT", f"Unsupported device '{dev}'", {"allowed": list(DEVICES)}, request_id)

    running = render_jobs._running_job()
    queued_before = render_jobs._queued_records()
    if (running is not None or queued_before) and not queue:
        active = running or queued_before[0]
        return _error(
            "BUSY",
            "A render/export/bake job is already running or queued; pass queue=true to append",
            {"job_id": active.get("job_id"), "status": active.get("status")},
            request_id,
        )

    render_jobs.JOB_ROOT.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:16]
    job_dir = render_jobs._job_path(job_id)

    target_out = Path(output_dir).expanduser().resolve() if str(output_dir or "").strip() else (job_dir / "maps")
    ext = ".exr" if fmt == "EXR" else ".png"
    prefix = _safe_stem(obj.name)
    planned_files = {m: str(target_out / f"{prefix}_{m}{ext}") for m in req_maps}
    if not overwrite:
        existing = [p for p in planned_files.values() if Path(p).exists()]
        if existing:
            return _error(
                "FILE_EXISTS",
                "Target bake output file(s) already exist and overwrite is False",
                {"existing": existing[:10]},
                request_id,
            )

    job_dir.mkdir(parents=True, exist_ok=False)
    snapshot = job_dir / "scene.blend"
    source_path = bpy.data.filepath or None
    try:
        bpy.ops.wm.save_as_mainfile(filepath=str(snapshot), copy=True)
    except Exception as exc:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            f"Could not save the bake snapshot: {type(exc).__name__}: {exc}",
            {"job_id": job_id},
            request_id,
        )
    if not snapshot.is_file():
        return _error("CAPABILITY_UNAVAILABLE", "Blender did not write the bake snapshot", {"job_id": job_id}, request_id)

    config = {
        "job_dir": str(job_dir),
        "output_dir": str(target_out),
        "file_prefix": prefix,
        "object_name": obj.name,
        "uv_layer": uv.name,
        "maps": req_maps,
        "resolution": max(32, min(int(resolution), 8192)),
        "samples": max(1, min(int(samples), 2048)),
        "margin": max(0, min(int(margin), 128)),
        "ray_distance": max(1e-4, float(ray_distance)),
        "only_local_ao": bool(only_local_ao),
        "file_format": fmt,
        "device": dev,
    }
    config_path = job_dir / "bake_config.json"
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    log_path = job_dir / "bake.log"
    command = [
        bpy.app.binary_path,
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code", "1",
        str(snapshot),
        "--python", WORKER_SCRIPT,
        "--", str(config_path),
    ]

    started = render_jobs._now()
    queued = running is not None or bool(queued_before)
    record = {
        "creator": client_context.snapshot(),
        "job_id": job_id,
        "kind": "bake_mesh_maps",
        "status": "queued",
        "created_at": started,
        "queued_at": started if queued else None,
        "started_at": None,
        "finished_at": None,
        "pid": None,
        "source_file": source_path,
        "snapshot": str(snapshot),
        "log_path": str(log_path),
        "output_path": str(target_out),
        "command": command,
        "progress": {"maps_done": 0, "maps_total": len(req_maps), "percent": 0.0, "current_map": None},
        "params": config,
        "timeout_seconds": max(10, min(int(timeout_seconds), 86400)),
        "deadline": None,
        "current_filepath_unchanged": (bpy.data.filepath or None) == source_path,
        "scene_revision": _scene_revision(),
        "result": None,
        "error": None,
    }
    render_jobs._create_record(record)
    planned_summary = [
        {"map": m, "path": planned_files[m], "approximation": m in APPROXIMATE_MAPS}
        for m in req_maps
    ]
    if queued:
        render_jobs._schedule_queue_timer()
        data = {
            "job": render_jobs._public_record(record),
            "job_dir": str(job_dir),
            "output_dir": str(target_out),
            "planned_maps": planned_summary,
            "queued": True,
            "queue_position": len(queued_before) + 1,
            "note": "Bake queued behind active job; poll get_render_job(job_id) or cancel with cancel_render_job(job_id).",
        }
        return _result(envelope(request_id, "complete", data, []))

    record = render_jobs._launch(record)
    if record.get("status") == "failed":
        return _error(
            "CAPABILITY_UNAVAILABLE",
            record.get("error") or "Could not start the background bake worker",
            {"job_id": job_id},
            request_id,
        )
    data = {
        "job": render_jobs._public_record(record),
        "job_dir": str(job_dir),
        "output_dir": str(target_out),
        "planned_maps": planned_summary,
        "queued": False,
        "queue_position": 0,
        "note": (
            "Baking runs in a child Blender process from a temp snapshot; live scene, materials, "
            "slots, and open filepath remain untouched. Poll get_render_job(job_id) for completion and artifacts."
        ),
    }
    return _result(envelope(request_id, "complete", data, []))


TOOLS = {
    "bake_mesh_maps": {
        "fn": bake_mesh_maps,
        "description": (
            "Typed durable Cycles bake job in a child Blender process (writer/admin, requires write lease): "
            "bakes curvature (approx), ao, ws_normal, position, thickness (approx), ts_normal, and optional "
            "Principled pbr_base_color/pbr_roughness/pbr_metallic to 16-bit/8-bit PNG or 32-bit EXR. "
            "Live scene stays untouched; poll get_render_job or cancel with cancel_render_job."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": ["string", "integer"]},
                "maps": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(BAKE_MAP_TYPES)},
                    "minItems": 1,
                    "default": list(DEFAULT_MAPS),
                },
                "uv_layer": {"type": "string", "default": ""},
                "resolution": {"type": "integer", "minimum": 32, "maximum": 8192, "default": 1024},
                "samples": {"type": "integer", "minimum": 1, "maximum": 2048, "default": 32},
                "margin": {"type": "integer", "minimum": 0, "maximum": 128, "default": 16},
                "ray_distance": {"type": "number", "minimum": 0.0001, "maximum": 1000.0, "default": 1.0},
                "only_local_ao": {"type": "boolean", "default": True},
                "file_format": {"type": "string", "enum": list(FILE_FORMATS), "default": "PNG16"},
                "device": {"type": "string", "enum": list(DEVICES), "default": "CPU"},
                "output_dir": {"type": "string", "default": ""},
                "overwrite": {"type": "boolean", "default": False},
                "timeout_seconds": {"type": "integer", "minimum": 10, "maximum": 86400, "default": 1800},
                "queue": {"type": "boolean", "default": False},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    }
}

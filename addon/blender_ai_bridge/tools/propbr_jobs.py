# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional ProPBR operations backed by the Bridge's owned child queue."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from .. import client_context, prefs
from . import recovery, worker_admission
from .contract import _error, _request, _result
from .vision_contract import envelope


PROTOCOL = "propbr.host/1"
MAX_METADATA = 64 * 1024
MAX_INPUT = 512 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{64}")
ZONE = re.compile(r"n[0-9]+\.p[0-9]+")
SLOTS = {
    "inspect": ("glb",),
    "scan": ("glb",),
    "bake": ("glb", "scan_bundle", "recipe"),
    "audit": ("glb", "scan_bundle", "bake_bundle"),
    "seams": ("glb",),
}
EXTENSIONS = {"glb": {".glb"}, "scan_bundle": {".zip"}, "recipe": {".json", ".zip"}, "bake_bundle": {".zip"}}
ARTIFACTS = {
    "inspect": {"report": "inspect.json"},
    "scan": {
        "report": "scan/manifest.json", "zone_mask": "scan/zone-mask.png",
        "coverage": "scan/coverage.png", "uv_overlap": "scan/uv-overlap.png",
        "scan_bundle": "scan_bundle.zip",
    },
    "bake": {
        "report": "bake/bake.json", "base_color": "bake/BaseColor.png",
        "normal": "bake/Normal.png", "orm": "bake/ORM.png",
        "emissive": "bake/Emission.png", "bake_bundle": "bake_bundle.zip",
    },
    "audit": {"report": "audit/audit.json"},
    "seams": {"report": "seams/seams.json", "mesh_db": "seams/mesh.db"},
}


def _object(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _number(kind, minimum, maximum, default=None):
    field = {"type": kind, "minimum": minimum, "maximum": maximum}
    if default is not None:
        field["default"] = default
    return field


TOGGLE = {"type": "boolean", "default": False}
ZONE_FIELD = {"type": "string", "minLength": 5, "maxLength": 48, "pattern": r"^n[0-9]+\.p[0-9]+$"}
PARAMS = {
    "inspect": _object({"decode_images": TOGGLE, "components": TOGGLE, "bind_pose": TOGGLE}),
    "scan": _object({
        "zone": ZONE_FIELD,
        "component": _number("integer", 0, 2**31 - 1),
        "box": {"type": "array", "minItems": 6, "maxItems": 6, "items": {"type": "number"}},
        "uv": _number("integer", 0, 31),
        "atlas_size": _number("integer", 16, 4096, 4096),
        "view_size": _number("integer", 32, 1536, 512),
        "candidates": _number("integer", 0, 96, 16),
        "max_cameras": _number("integer", 1, 32, 8),
        "min_dot": _number("number", 0.01, 1, 0.25),
        "target_coverage": _number("number", 0.01, 1, 0.985),
        "isolate": TOGGLE, "bind_pose": TOGGLE,
    }, ["zone"]),
    "bake": _object({}),
    "audit": _object({}),
    "seams": _object({"zone": ZONE_FIELD, "angle": _number("number", 0.01, 180, 42), "bind_pose": TOGGLE}, ["zone"]),
}
INPUT = _object({
    "path": {"type": "string", "minLength": 1, "maxLength": 2048},
    "sha256": {"type": "string", "minLength": 64, "maxLength": 64, "pattern": "^[0-9a-f]{64}$"},
}, ["path", "sha256"])
INPUTS = {name: _object({slot: INPUT for slot in slots}, slots) for name, slots in SLOTS.items()}
OPERATION = {"type": "string", "enum": list(SLOTS)}
SUBMIT = _object({
    "operation": OPERATION, "inputs": {"type": "object"}, "params": {"type": "object"},
    "timeout_seconds": _number("integer", 1, 3600, 600), "queue": TOGGLE,
}, ("operation", "inputs", "params"))
SUBMIT["allOf"] = [
    {"if": {"properties": {"operation": {"const": name}}}, "then": {
        "properties": {"inputs": INPUTS[name], "params": PARAMS[name]},
    }}
    for name in SLOTS
]


def capability():
    return {"configured": bool(prefs.get("propbr_python", "").strip()),
            "protocol": PROTOCOL, "operations": list(SLOTS)}


def _python():
    value = prefs.get("propbr_python", "").strip()
    if not value:
        raise ValueError("PROPBR_NOT_CONFIGURED: select the local ProPBR venv Python in Add-on Preferences")
    path = Path(value)
    if (not path.is_absolute() or value.startswith(("\\\\", "//")) or not path.is_file()
            or (os.name == "nt" and path.suffix.casefold() != ".exe")):
        raise ValueError("PROPBR_PYTHON_INVALID: expected an absolute local Python executable")
    # Keep the venv entry point, including a symlink on platforms that use one.
    return str(path)


def _unique_pairs(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate key")
        row[key] = value
    return row


def _reject_constant(_value):
    raise ValueError("nonfinite JSON")


def _read_document(handle):
    raw = handle.read(MAX_METADATA + 1)
    if not raw or len(raw) > MAX_METADATA:
        raise ValueError("metadata missing or above its 64 KiB limit")
    document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    if not isinstance(document, dict):
        raise ValueError("expected a JSON object")
    return document


def _reply(data, request_id):
    return _result(envelope(request_id, "complete", data, []))


def describe_propbr_operation(operation):
    request_id = _request()
    try:
        executable = _python()
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                [executable, "-I", "-m", "propbr", "describe", "--operation", operation],
                cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                timeout=3, shell=False, creationflags=0x08000000 if os.name == "nt" else 0,
            )
            if result.returncode:
                raise ValueError(f"worker describe exited with {result.returncode}")
            output.seek(0)
            metadata = _read_document(output)
        if (metadata.get("tool") != "propbr" or metadata.get("schema") != 1
                or metadata.get("operation") != operation or not isinstance(metadata.get("description"), str)):
            raise ValueError("unexpected worker describe reply")
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        message = str(exc)
        code = message.split(":", 1)[0]
        return _error(code if code in {"PROPBR_NOT_CONFIGURED", "PROPBR_PYTHON_INVALID"} else "PROPBR_DESCRIBE_FAILED",
                      message, {}, request_id)
    return _reply({
        "protocol": PROTOCOL, "operation": operation, "description": metadata["description"],
        "inputs_schema": INPUTS[operation], "params_schema": PARAMS[operation],
        "artifact_paths": ARTIFACTS[operation],
    }, request_id)


def _validate_request(operation, inputs, params):
    if "zone" in params and (len(params["zone"]) > 48 or not ZONE.fullmatch(params["zone"])):
        raise ValueError("INVALID_INPUT: zone must be an inspected ID such as n3.p0")
    if "box" in params and any(minimum > maximum for minimum, maximum in zip(params["box"], params["box"][3:])):
        raise ValueError("INVALID_INPUT: box minima must not exceed maxima")
    for slot, row in inputs.items():
        if not SHA.fullmatch(row["sha256"]):
            raise ValueError(f"INVALID_INPUT: invalid lowercase SHA-256 for {slot}")
        local_input(slot, row["path"])
    return {"schema": PROTOCOL, "operation": operation, "inputs": inputs, "params": params}


def local_input(slot, value):
    if len(value) > 2048 or any(ord(char) < 32 for char in value):
        raise ValueError(f"INVALID_INPUT: invalid path for {slot}")
    candidate = Path(value)
    if (not candidate.is_absolute() or ".." in candidate.parts or value.startswith(("\\\\", "//"))
            or candidate.suffix.casefold() not in EXTENSIONS[slot]):
        raise ValueError(f"INVALID_INPUT: {slot} requires an absolute local file of type {sorted(EXTENSIONS[slot])}")
    try:
        safe = recovery._safe(Path(candidate.anchor), candidate)
        if not safe.is_file() or not 1 <= safe.stat().st_size <= MAX_INPUT:
            raise ValueError("missing, empty or above the 512 MiB input limit")
    except (ValueError, OSError) as exc:
        raise ValueError(f"PROPBR_INPUT_UNAVAILABLE: {slot}: {exc}") from exc
    return safe


def _command(executable, job_dir):
    return [executable, "-I", "-m", "propbr.host", "run", "--request", str(job_dir / "request.json"),
            "--out", str(job_dir / "output")]


def submit_propbr_job(operation, inputs, params, timeout_seconds=600, queue=False):
    from . import render_jobs
    request_id = _request()
    try:
        executable = _python()
        request = _validate_request(operation, inputs, params)
    except ValueError as exc:
        return _error(str(exc).split(":", 1)[0], str(exc), {}, request_id)
    running = render_jobs._running_job()
    waiting = render_jobs._queued_records()
    blocked = worker_admission.blocker("legacy_render")
    if not queue and (running or waiting or blocked):
        return _error("BUSY", "A child job is already running or waiting",
                      {"job_id": (running or (waiting[0] if waiting else {})).get("job_id"), "reason": blocked}, request_id)

    encoded = json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_METADATA:
        return _error("INVALID_INPUT", "Request exceeds 64 KiB", {}, request_id)
    job_id = uuid.uuid4().hex[:16]
    job_dir = render_jobs._job_path(job_id)
    job_dir.mkdir(parents=True, exist_ok=False)
    with (job_dir / "request.json").open("xb") as file:
        file.write(encoded)
    now = render_jobs._now()
    record = {
        "creator": client_context.snapshot(), "job_id": job_id, "kind": "propbr",
        "status": "queued", "created_at": now, "queued_at": now,
        "source_file": inputs["glb"]["path"], "snapshot": str(job_dir / "request.json"),
        "log_path": str(job_dir / "propbr.log"), "output_path": str(job_dir / "output"),
        "command": _command(executable, job_dir),
        "params": {"protocol": PROTOCOL, "operation": operation, "source_sha256": inputs["glb"]["sha256"]},
        "request_sha256": hashlib.sha256(encoded).hexdigest(),
        "timeout_seconds": timeout_seconds,
    }
    render_jobs._create_record(record)
    if not (running or waiting or blocked):
        render_jobs._launch(record)
    if record["status"] in {"queued", "running"}:
        render_jobs._schedule_queue_timer()
    return _reply({
        "job": render_jobs._public_record(record), "job_dir": str(job_dir), "queued": record["status"] == "queued",
    }, request_id)


def validate_launch(record, job_dir):
    executable = _python()
    if record["command"] != _command(executable, job_dir):
        raise ValueError("PROPBR_PYTHON_CHANGED: owner configuration changed before launch")
    request = recovery._safe(job_dir, job_dir / "request.json")
    with request.open("rb") as handle:
        contents = handle.read(MAX_METADATA + 1)
    if len(contents) > MAX_METADATA or hashlib.sha256(contents).hexdigest() != record["request_sha256"]:
        raise ValueError("PROPBR_REQUEST_CHANGED: queued job request changed before launch")
    output = job_dir / "output"
    if output.exists() or output.is_symlink() or getattr(output, "is_junction", lambda: False)():
        raise ValueError("PROPBR_OUTPUT_EXISTS: output folder must be fresh")


def finish(record, job_dir, exit_code):
    if exit_code not in {0, 1}:
        return {"status": "failed", "error": f"ProPBR exited with {exit_code}; inspect the job log", "result": None}
    try:
        root = recovery._safe(job_dir, job_dir / "output")
        receipt = recovery._safe(root, root / "result.json")
        if not receipt.is_file():
            raise ValueError("worker did not produce result.json")
        with receipt.open("rb") as source:
            result = _read_document(source)
        operation = record["params"]["operation"]
        expected = ARTIFACTS[operation]
        if (set(result) != {"schema", "operation", "status", "passed", "source_sha256", "artifacts"}
                or result["schema"] != PROTOCOL or result["operation"] != operation
                or result["source_sha256"] != record["params"]["source_sha256"]):
            raise ValueError("worker receipt does not match the job")
        if exit_code == 0:
            if result["status"] != "ok" or result["passed"] is not True:
                raise ValueError("worker success receipt disagrees with exit 0")
        elif operation != "audit" or result["status"] != "audit_failed" or result["passed"] is not False:
            raise ValueError("exit 1 must have a valid failed audit receipt")
        if not isinstance(result["artifacts"], dict) or set(result["artifacts"]) != set(expected):
            raise ValueError("worker receipt has unexpected artifacts")
        for key, relative in expected.items():
            artifact = result["artifacts"][key]
            if (not isinstance(artifact, dict) or set(artifact) != {"path", "sha256"}
                    or artifact["path"] != relative or not isinstance(artifact["sha256"], str)
                    or not SHA.fullmatch(artifact["sha256"]) or not recovery._safe(root, root / relative).is_file()):
                raise ValueError(f"invalid artifact reference for {key}")
    except (ValueError, OSError, TypeError, RecursionError) as exc:
        return {"status": "failed", "error": f"PROPBR_RECEIPT_INVALID: {exc}", "result": None}
    return {"status": "completed", "error": None, "result": result}


TOOLS = {
    "describe_propbr_operation": {
        "fn": describe_propbr_operation,
        "description": "Describe one ProPBR operation from the configured worker, without reading any model.",
        "inputSchema": _object({"operation": OPERATION}, ("operation",)),
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "submit_propbr_job": {
        "fn": submit_propbr_job,
        "description": "Submit a typed ProPBR operation on a local GLB copy. Input hashes pin the bytes, and outputs stay in a fresh job folder.",
        "inputSchema": SUBMIT,
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

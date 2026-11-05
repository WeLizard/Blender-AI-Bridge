# SPDX-License-Identifier: GPL-3.0-or-later
"""Managed render tasks with parent-owned journal and HTTP status/cancel fast path."""
import json
import threading
import uuid
from pathlib import Path
from .. import client_context
from . import heavy_admission, schema, slot_render
from .contract import _error, _request, _result
from .vision_contract import envelope

LOCK = threading.RLock()
PENDING = None
ACTIVE = None
TERMINAL = {"completed", "cancelled", "failed", "crashed"}


def _request_control(action, payload):
    from . import slots

    if slots.CHILD:
        return heavy_admission.request(
            slots.CHILD["control"], action, payload, timeout=10
        )
    if slots.MANAGER is None:
        raise ValueError("NOT_INITIALIZED: no managed slot coordinator")
    return slots.MANAGER.job_control(None, action, payload)


def _actor_payload(arguments):
    return {**arguments, "client_key": client_context.identity()["client_key"], "principal_id":client_context.owner_key()}


def _result_data(value):
    return _result(envelope(_request(), "complete", {"version": 1, **value}, []))


def fast_call(name, arguments):
    """Thread-safe, schema-validated, no bpy access and no execution queue."""
    try:
        if name not in {"slot_job_status", "slot_job_cancel", "slot_job_cleanup"}:
            return None
        violations = schema.validate(arguments, TOOLS[name]["inputSchema"])
        if violations:
            return _error(
                "INVALID_INPUT",
                "Arguments do not match inputSchema",
                {"violations": violations},
            )
        return _result_data(
            _request_control(name.removeprefix("slot_"), _actor_payload(arguments))
        )
    except (ValueError, OSError, KeyError) as exc:
        return _error(str(exc).split(":", 1)[0], str(exc))


def submit(
    views,
    operation_key,
    width=512,
    height=512,
    samples=16,
    engine="BLENDER_EEVEE",
    lighting_preset="scene",
):
    global PENDING
    from . import slots, slot_render

    if not slots.CHILD:
        return _error("SLOT_REQUIRED", "Render tasks run in an owned slot")
    if client_context.owner_key() != slots.CHILD["slot_owner_principal_id"]:
        return _error("SLOT_OWNER_MISMATCH", "Cooperative slot owner differs")
    try:
        spec = slot_render.validate_spec(
            {
                "views": views,
                "width": width,
                "height": height,
                "samples": samples,
                "engine": engine,
                "lighting_preset": lighting_preset,
            }
        )
        canonical = json.loads(json.dumps(spec, allow_nan=False))
        if (
            len(
                json.dumps(canonical, ensure_ascii=True, allow_nan=False).encode(
                    "utf-8"
                )
            )
            > heavy_admission.MAX_CONTROL_BYTES - 65536
        ):
            raise ValueError(
                "RENDER_SPEC_TOO_LARGE: frozen render exceeds bounded control payload"
            )
        value = _request_control(
            "job_submit",
            _actor_payload({"spec": canonical, "operation_key": operation_key}),
        )
        if value["job"]["state"] not in TERMINAL:
            with LOCK:
                PENDING = {
                    "job_id": value["job"]["job_id"],
                    "nonce": value["nonce"],
                    "spec": canonical,
                }
        return _result_data({"job": value["job"]})
    except (ValueError, OSError, KeyError) as exc:
        return _error(str(exc).split(":", 1)[0], str(exc))


def busy():
    with LOCK:
        return PENDING is not None or ACTIVE is not None


def tick():
    global PENDING, ACTIVE
    from . import slots, slot_render

    with LOCK:
        current = PENDING
    if current is None:
        return
    value = _request_control(
        "job_grant", {"job_id": current["job_id"], "nonce": current["nonce"]}
    )
    if value["job"]["state"] in TERMINAL:
        with LOCK:
            PENDING = None
        return
    if not value.get("granted"):
        return
    with LOCK:
        ACTIVE = current
        PENDING = None
    directory = Path(slots.CHILD["directory"]) / ("render-" + current["job_id"])
    directory.mkdir(exist_ok=True)

    def cancelled():
        value = _request_control(
            "job_check", {"job_id": current["job_id"], "nonce": current["nonce"]}
        )
        return value["cancel_requested"]

    def progress(value):
        _request_control(
            "job_progress",
            {"job_id": current["job_id"], "nonce": current["nonce"], "progress": value},
        )

    try:
        from . import gpu_config
        shared=gpu_config.require() if gpu_config._STATE is not None else None
        def execute():
            return slot_render.render_batch(current["spec"],directory,cancelled,progress)
        result=(shared["owner"].run(value["execution"],execute) if shared else execute())
        _request_control(
            "job_complete",
            {"job_id": current["job_id"], "nonce": current["nonce"], "result": result},
        )
    except Exception as exc:
        # A failure is only reported after render_batch's restoration finally has run.
        _request_control(
            "job_complete",
            {
                "job_id": current["job_id"],
                "nonce": current["nonce"],
                "result": {
                    "error": type(exc).__name__ + ": " + str(exc),
                    "failed": True,
                },
            },
        )
    finally:
        with LOCK:
            ACTIVE = None


def _fast(name):
    return lambda **arguments: fast_call(name, arguments)


READ = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
WRITE = {**READ, "readOnlyHint": False}
STRING = {"type": "string", "minLength": 1, "maxLength": 128}


def spec(fn, properties, required, read=False):
    return {
        "fn": fn,
        "description": "Managed render task. FIFO family GPU queue; cancellation finishes the current view before restoring state. Poll terminal status before cleanup.",
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        "annotations": READ if read else WRITE,
    }


TOOLS = {
    "render_views": spec(
        submit,
        {
            "views": {
                "type": "array",
                "minItems": 1,
                "maxItems": 24,
                "items": {"type": "object"},
            },
            "operation_key": STRING,
            "width": {"type": "integer", "minimum": 16, "maximum": 4096},
            "height": {"type": "integer", "minimum": 16, "maximum": 4096},
            "samples": {"type": "integer", "minimum": 1, "maximum": 1024},
            "engine": {"type": "string", "maxLength": 64},
            "lighting_preset": {"type": "string", "enum": ["scene", "studio"]},
        },
        ["views", "operation_key"],
    ),
    "slot_job_status": spec(
        _fast("slot_job_status"), {"job_id": STRING}, ["job_id"], True
    ),
    "slot_job_cancel": spec(_fast("slot_job_cancel"), {"job_id": STRING}, ["job_id"]),
    "slot_job_cleanup": spec(_fast("slot_job_cleanup"), {"job_id": STRING}, ["job_id"]),
}

TOOLS["render_views"]["inputSchema"] = {
    "type": "object",
    "properties": {**slot_render.SCHEMA["properties"], "operation_key": STRING},
    "required": ["views", "operation_key"],
    "additionalProperties": False,
}

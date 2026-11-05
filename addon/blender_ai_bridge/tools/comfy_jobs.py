# SPDX-License-Identifier: GPL-3.0-or-later
"""Submit, poll and cancel generic ComfyUI workflows on the local loopback server."""

from __future__ import annotations

import json
import uuid
from urllib.parse import quote

from . import comfy_bridge
from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_WORKFLOW_BYTES = 1024 * 1024


def _unavailable(exc, request_id):
    return _error(
        "CAPABILITY_UNAVAILABLE",
        f"ComfyUI is unreachable at {comfy_bridge.BASE_URL}: {type(exc).__name__}: {exc}",
        {"base_url": comfy_bridge.BASE_URL},
        request_id,
    )


def _summarize_outputs(item):
    outputs = []
    raw = item.get("outputs") if isinstance(item, dict) else None
    if not isinstance(raw, dict):
        return outputs
    for node_id, node_output in raw.items():
        if not isinstance(node_output, dict):
            continue
        for kind, values in node_output.items():
            if not isinstance(values, list):
                continue
            for value in values[:10]:
                if isinstance(value, dict):
                    outputs.append(
                        {
                            "node_id": str(node_id),
                            "kind": kind,
                            "filename": value.get("filename"),
                            "subfolder": value.get("subfolder"),
                            "type": value.get("type"),
                        }
                    )
    return outputs


def _history(prompt_id):
    return comfy_bridge._json_request("GET", f"/history/{quote(str(prompt_id), safe='')}", timeout=10)


def _queue():
    return comfy_bridge._json_request("GET", "/queue", timeout=10)


def submit_comfy_workflow(workflow, client_id="", timeout_seconds=60):
    request_id = _request()
    if not isinstance(workflow, dict) or not workflow:
        return _error("INVALID_INPUT", "workflow must be a non-empty object (Comfy prompt API graph)", {}, request_id)
    try:
        encoded = json.dumps(workflow, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        return _error("INVALID_INPUT", f"workflow is not JSON-serializable: {type(exc).__name__}: {exc}", {}, request_id)
    if len(encoded.encode("utf-8")) > MAX_WORKFLOW_BYTES:
        return _error("INVALID_INPUT", f"workflow exceeds {MAX_WORKFLOW_BYTES} bytes", {}, request_id)
    try:
        timeout_seconds = max(5, min(int(timeout_seconds), 300))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "timeout_seconds must be an integer", {}, request_id)
    client_id = str(client_id or uuid.uuid4().hex)
    try:
        response = comfy_bridge._json_request(
            "POST",
            "/prompt",
            {"prompt": workflow, "client_id": client_id},
            timeout=timeout_seconds,
        )
    except Exception as exc:
        return _unavailable(exc, request_id)
    prompt_id = response.get("prompt_id") if isinstance(response, dict) else None
    node_errors = response.get("node_errors") if isinstance(response, dict) else None
    if not prompt_id:
        return _error(
            "COMFY_WORKFLOW_INVALID",
            "ComfyUI did not accept the workflow",
            {"node_errors": node_errors or {}, "response": response},
            request_id,
        )
    data = {
        "prompt_id": prompt_id,
        "client_id": client_id,
        "number": response.get("number"),
        "node_errors": node_errors or {},
        "base_url": comfy_bridge.BASE_URL,
        "note": "Workflow submitted to local ComfyUI; poll with get_comfy_job.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _require_principal_prompt(prompt_id):
    from .. import client_context
    if comfy_bridge._PRINCIPAL_PROMPTS.get(str(prompt_id))!=client_context.owner_key():raise ValueError('JOB_OWNER_MISMATCH')


def get_comfy_job(prompt_id):
    _require_principal_prompt(prompt_id)
    request_id = _request()
    prompt_id = str(prompt_id or "").strip()
    if not prompt_id:
        return _error("INVALID_INPUT", "prompt_id is required", {}, request_id)
    try:
        history = _history(prompt_id)
    except Exception as exc:
        return _unavailable(exc, request_id)
    if isinstance(history, dict) and history.get(prompt_id):
        item = history[prompt_id]
        status = item.get("status") if isinstance(item, dict) else {}
        status = status if isinstance(status, dict) else {}
        completed = bool(status.get("completed"))
        data = {
            "prompt_id": prompt_id,
            "state": "completed" if completed else "failed",
            "completed": completed,
            "status": status.get("status_str"),
            "messages": len(status.get("messages") or []),
            "outputs": _summarize_outputs(item),
            "base_url": comfy_bridge.BASE_URL,
        }
        return _result(envelope(request_id, "complete", data, []))
    try:
        queue = _queue()
    except Exception as exc:
        return _unavailable(exc, request_id)
    running = [entry[1] for entry in (queue.get("queue_running") or []) if isinstance(entry, list) and len(entry) > 1]
    pending = [entry[1] for entry in (queue.get("queue_pending") or []) if isinstance(entry, list) and len(entry) > 1]
    if prompt_id in running:
        state = "running"
    elif prompt_id in pending:
        state = "queued"
    else:
        state = "unknown"
    data = {
        "prompt_id": prompt_id,
        "state": state,
        "completed": False,
        "status": None,
        "messages": 0,
        "outputs": [],
        "base_url": comfy_bridge.BASE_URL,
        "note": "unknown means neither history nor the live queue contains this prompt (expired or invalid)." if state == "unknown" else None,
    }
    return _result(envelope(request_id, "complete", data, []))


def cancel_comfy_job(prompt_id):
    _require_principal_prompt(prompt_id)
    request_id = _request()
    prompt_id = str(prompt_id or "").strip()
    if not prompt_id:
        return _error("INVALID_INPUT", "prompt_id is required", {}, request_id)
    try:
        queue = _queue()
    except Exception as exc:
        return _unavailable(exc, request_id)
    running = [entry[1] for entry in (queue.get("queue_running") or []) if isinstance(entry, list) and len(entry) > 1]
    pending = [entry[1] for entry in (queue.get("queue_pending") or []) if isinstance(entry, list) and len(entry) > 1]
    if prompt_id in running:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            "Prompt is running; ComfyUI /interrupt is global, so this bridge does not cancel running prompts",
            {"prompt_id": prompt_id},
            request_id,
        )
    if prompt_id in pending:
        try:
            response = comfy_bridge._json_request("POST", "/queue", {"delete": [prompt_id]}, timeout=10)
        except Exception as exc:
            return _unavailable(exc, request_id)
        return _result(
            envelope(
                request_id,
                "complete",
                {"prompt_id": prompt_id, "cancelled": True, "response": response, "base_url": comfy_bridge.BASE_URL},
                [],
            )
        )
    try:
        history = _history(prompt_id)
    except Exception as exc:
        return _unavailable(exc, request_id)
    if isinstance(history, dict) and history.get(prompt_id):
        return _result(
            envelope(
                request_id,
                "complete",
                {"prompt_id": prompt_id, "cancelled": False, "note": "Prompt already finished.", "base_url": comfy_bridge.BASE_URL},
                [],
            )
        )
    return _error("COMFY_JOB_NOT_FOUND", f"ComfyUI prompt '{prompt_id}' is not running, pending or in history", {}, request_id)


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "submit_comfy_workflow": {
        "fn": submit_comfy_workflow,
        "description": "Submit a generic ComfyUI prompt-API workflow object to the local loopback server and return its prompt id. Does not build model-specific graphs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow": {"type": "object"},
                "client_id": {"type": "string", "default": ""},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 60},
            },
            "required": ["workflow"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "get_comfy_job": {
        "fn": get_comfy_job,
        "description": "Poll a ComfyUI prompt by id: completed/failed history with output filenames, or running/queued/unknown live state.",
        "inputSchema": {
            "type": "object",
            "properties": {"prompt_id": {"type": "string", "minLength": 1}},
            "required": ["prompt_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "cancel_comfy_job": {
        "fn": cancel_comfy_job,
        "description": "Delete a pending ComfyUI prompt from the local queue. Running prompts are refused because /interrupt is global.",
        "inputSchema": {
            "type": "object",
            "properties": {"prompt_id": {"type": "string", "minLength": 1}},
            "required": ["prompt_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
}


def assert_slot_entry():
    known=comfy_bridge._prompt_journal()
    unresolved=[key for key,state in known.items() if state in {"pending","unknown"}]
    if unresolved: raise ValueError("SLOT_ADMISSION_REFUSED: known own Comfy outcome unresolved")
    try:
        queue=_queue()
    except ConnectionRefusedError:
        return {"external_state":"unavailable/not_managed"}
    except Exception as exc:
        raise ValueError("SLOT_ADMISSION_REFUSED: Comfy queue uncertain: "+type(exc).__name__) from exc
    if not isinstance(queue,dict) or not isinstance(queue.get("queue_running"),list) or not isinstance(queue.get("queue_pending"),list):
        raise ValueError("SLOT_ADMISSION_REFUSED: malformed Comfy queue")
    if queue["queue_running"] or queue["queue_pending"]: raise ValueError("SLOT_ADMISSION_REFUSED: external Comfy queue busy")
    return {"external_state":"observed_queue_empty/not_managed"}

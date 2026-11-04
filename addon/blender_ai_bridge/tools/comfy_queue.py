# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only status of the local ComfyUI queue."""

from __future__ import annotations

from . import comfy_bridge
from .contract import _error, _request, _result
from .vision_contract import envelope


def comfy_queue(limit=20):
    request_id = _request()
    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "limit must be an integer", {}, request_id)
    url = comfy_bridge.BASE_URL
    try:
        queue = comfy_bridge._json_request("GET", "/queue", timeout=5)
        history = comfy_bridge._json_request("GET", f"/history?max_items={limit}", timeout=5)
    except Exception as exc:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            f"ComfyUI is unreachable at {url}: {type(exc).__name__}: {exc}",
            {"url": url},
            request_id,
        )
    running_entries = queue.get("queue_running") or []
    pending_entries = queue.get("queue_pending") or []
    running = [entry[1] for entry in running_entries if isinstance(entry, list) and len(entry) > 1]
    pending = [entry[1] for entry in pending_entries if isinstance(entry, list) and len(entry) > 1]
    entries = []
    for prompt_id, item in list(history.items())[:limit]:
        status = item.get("status") if isinstance(item, dict) else {}
        status = status if isinstance(status, dict) else {}
        entries.append(
            {
                "prompt_id": prompt_id,
                "completed": bool(status.get("completed")),
                "status": status.get("status_str"),
                "messages": len(status.get("messages") or []),
            }
        )
    data = {
        "base_url": url,
        "running": running,
        "pending": pending,
        "running_count": len(running),
        "pending_count": len(pending),
        "history": entries,
        "history_count": len(entries),
        "limit": limit,
        "read_only": True,
        "note": "Local ComfyUI queue/history only; no workflow is submitted or cancelled.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "comfy_queue": {
        "fn": comfy_queue,
        "description": "Read local ComfyUI queue status: running/pending prompt ids and recent history completion. Read-only; requires a loopback ComfyUI server.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

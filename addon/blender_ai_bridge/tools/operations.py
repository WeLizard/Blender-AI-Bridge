# SPDX-License-Identifier: GPL-3.0-or-later
"""Durable local operation history for mutating bridge tool calls.

Records are metadata only: tool name, request id, status, duration, affected
object names and a redacted argument summary. Script text is never stored.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import client_context
from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

LOG_PATH = Path(
    os.environ.get("BLENDER_AI_BRIDGE_OPERATIONS_LOG")
    or (Path(tempfile.gettempdir()) / "blender_ai_bridge" / "operations.jsonl")
)
MAX_LINES = 2000
MAX_LIST = 200
MAX_LEASE = 64
MAX_LEASE_LABEL = 120
MUTATING = {
    "assign_edit_material",
    "execute_bpy_script", "call_addon_operator", "set_addon_preferences", "move_groups", "append_library_asset",
    "create_scene", "switch_scene", "create_checkpoint", "restore_checkpoint",
    "open_recent_project", "save_current_blend", "submit_render_job", "submit_export_job",
    "create_layered_material", "set_paint_layer", "remove_paint_layer",
    "place_camera", "export_scene", "rig_studio_command", "inspect_character_source",
}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _lease_id(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > MAX_LEASE:
        raise ValueError(f"lease_id must be at most {MAX_LEASE} characters")
    if any(ord(character) < 32 or ord(character) == 127 for character in text):
        raise ValueError("lease_id must not contain control characters")
    return text


def _lease_label(value):
    return " ".join(str(value or "").split())[:MAX_LEASE_LABEL]


def _safe(value, depth=0):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value if not isinstance(value, str) else value[:300]
    if depth >= 3:
        return str(value)[:200]
    if isinstance(value, (list, tuple)):
        return [_safe(item, depth + 1) for item in list(value)[:20]]
    if isinstance(value, dict):
        return {str(key): _safe(item, depth + 1) for key, item in list(value.items())[:20]}
    return str(value)[:200]


def _args_summary(arguments):
    if not isinstance(arguments, dict):
        return {}
    summary = {}
    for key, value in arguments.items():
        if key in {"script", "code"}:
            summary[key] = {"length": len(str(value))}
        elif key in {"steps"}:
            summary[key] = f"{len(value or [])} steps"
        else:
            summary[key] = _safe(value)
    return summary


def _objects_from_result(result):
    envelope_data = result.get("structuredContent") if isinstance(result, dict) else None
    if not isinstance(envelope_data, dict):
        return []
    data = envelope_data.get("data") if isinstance(envelope_data.get("data"), dict) else {}
    objects = []
    for key in ("objects_modified", "objects_created", "objects_removed"):
        for value in envelope_data.get(key) or []:
            if isinstance(value, str):
                objects.append(value)
    for value in data.get("moved", []) or []:
        if isinstance(value, str):
            objects.append(value)
    for group in data.get("groups", []) or []:
        for value in group.get("objects", []) or []:
            if isinstance(value, str):
                objects.append(value)
    for value in data.get("added", {}).get("OBJECT", []) or []:
        if isinstance(value, str):
            objects.append(value)
    return sorted(set(objects))


_REVISION_MISSING = object()


def record_operation(name, arguments, result, started, *, scene_revision=_REVISION_MISSING):
    if name not in MUTATING:
        return None
    is_error = bool(result.get("isError")) if isinstance(result, dict) else True
    envelope_data = result.get("structuredContent") if isinstance(result, dict) else None
    status = "error"
    if isinstance(envelope_data, dict):
        status = envelope_data.get("status") or (
            "error" if is_error or envelope_data.get("success") is False else "complete"
        )
    elif not is_error:
        status = "complete"
    actor = client_context.snapshot()
    record = {
        **actor,
        "operation_id": uuid.uuid4().hex[:16],
        "tool": name,
        "status": status,
        "created_at": _now(),
        "lease_id": actor["lease_id"],
        "lease_label": actor["lease_label"],
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        "request_id": envelope_data.get("request_id") if isinstance(envelope_data, dict) else None,
        "objects": _objects_from_result(result),
        "arguments": _args_summary(arguments),
        "scene_revision": None,
        "error": None,
    }
    try:
        record["scene_revision"] = _scene_revision() if scene_revision is _REVISION_MISSING else scene_revision
    except Exception:
        pass
    if isinstance(envelope_data, dict) and envelope_data.get("errors"):
        error = envelope_data["errors"][0]
        record["error"] = {"code": error.get("code"), "reason": str(error.get("reason"))[:300]}
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        _trim()
    except OSError:
        pass
    return record


def _trim():
    try:
        if LOG_PATH.stat().st_size < 2 * 1024 * 1024:
            return
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) > MAX_LINES:
            LOG_PATH.write_text("\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def _read(limit=MAX_LIST):
    if not LOG_PATH.is_file():
        return [], 0
    try:
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], 0
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records, len(records)


def list_operations(limit=50, tool="", object_id="", status="", lease_id="", client_key=""):
    request_id = _request()
    limit = max(1, min(int(limit), MAX_LIST))
    records, total = _read()
    filtered = []
    for record in reversed(records):
        if client_key and (record.get("client_key") or "") != client_key:
            continue
        if tool and record.get("tool") != tool:
            continue
        if status and record.get("status") != status:
            continue
        if object_id and object_id not in (record.get("objects") or []):
            continue
        if lease_id and (record.get("lease_id") or "") != lease_id:
            continue
        filtered.append(record)
    data = {
        "count": len(filtered[:limit]),
        "total": total,
        "filtered": len(filtered),
        "truncated": len(filtered) > limit,
        "operations": filtered[:limit],
        "lease_id": lease_id,
        "log_path": str(LOG_PATH),
        "note": "Local metadata history for mutating bridge calls; script text is not stored.",
    }
    return _result(envelope(request_id, "complete", data, []))


def get_operation(operation_id):
    request_id = _request()
    records, _ = _read(MAX_LINES)
    record = next((item for item in records if item.get("operation_id") == str(operation_id)), None)
    if record is None:
        return _error("OPERATION_NOT_FOUND", f"Operation '{operation_id}' not found", {}, request_id)
    return _result(envelope(request_id, "complete", {"operation": record, "log_path": str(LOG_PATH)}, []))


def operations_for_object(object_id, limit=50):
    return list_operations(limit=limit, object_id=object_id)


def operation_history_summary(limit=200, client_key=""):
    request_id = _request()
    limit = max(1, min(int(limit), MAX_LIST))
    records, total = _read()
    records = [row for row in records if not client_key or (row.get("client_key") or "") == client_key][-limit:]
    by_tool = {}
    by_status = {}
    by_lease = {}
    by_client = {}
    by_client_lease = {}
    objects = set()
    for record in records:
        by_tool[record.get("tool")] = by_tool.get(record.get("tool"), 0) + 1
        by_status[record.get("status")] = by_status.get(record.get("status"), 0) + 1
        lease = record.get("lease_id") or ""
        by_lease[lease] = by_lease.get(lease, 0) + 1
        key = record.get("client_key") or ""
        by_client[key] = by_client.get(key, 0) + 1
        grouped = by_client_lease.setdefault(key, {})
        grouped[lease] = grouped.get(lease, 0) + 1
        objects.update(record.get("objects") or [])
    data = {
        "scanned": len(records),
        "total": total,
        "by_tool": dict(sorted(by_tool.items())),
        "by_status": dict(sorted(by_status.items())),
        "by_lease": dict(sorted(by_lease.items())),
        "by_client": by_client,
        "by_client_lease": by_client_lease,
        "active_lease": client_context.lease(),
        "object_count": len(objects),
        "latest": records[-1] if records else None,
        "oldest": records[0] if records else None,
        "log_path": str(LOG_PATH),
    }
    return _result(envelope(request_id, "complete", data, []))


def set_operation_lease(lease_id="", label=""):
    request_id = _request()
    try:
        lease_id = _lease_id(lease_id)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {"max_length": MAX_LEASE}, request_id)
    previous = client_context.set_lease(lease_id, _lease_label(label) if lease_id else "")
    data = {
        "previous": previous,
        "current": client_context.lease(),
        "note": "Subsequent logged mutating calls carry this lease; an empty lease_id clears it.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _created_after(record, cutoff):
    value = record.get("created_at")
    if not value:
        return True
    try:
        return datetime.fromisoformat(value) >= cutoff
    except (TypeError, ValueError):
        return True


def _write_records(records):
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = LOG_PATH.with_name(LOG_PATH.name + ".tmp")
    text = "\n".join(json.dumps(record, ensure_ascii=False, separators=(",", ":")) for record in records)
    temp.write_text(text + ("\n" if records else ""), encoding="utf-8")
    os.replace(temp, LOG_PATH)


def prune_operations(keep_last=500, older_than_days=0, confirm=False):
    request_id = _request()
    if confirm is not True:
        return _error("CONFIRM_REQUIRED", "prune_operations rewrites the history log; pass confirm=true", {}, request_id)
    try:
        keep_last = int(keep_last)
        older_than_days = float(older_than_days)
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "keep_last must be an integer and older_than_days a number", {}, request_id)
    if keep_last < 0 or keep_last > MAX_LINES:
        return _error("INVALID_INPUT", f"keep_last must be between 0 and {MAX_LINES}", {"keep_last": keep_last}, request_id)
    if older_than_days < 0 or older_than_days > 3650:
        return _error("INVALID_INPUT", "older_than_days must be between 0 and 3650", {"older_than_days": older_than_days}, request_id)
    if keep_last == 0 and older_than_days == 0:
        return _error("INVALID_INPUT", "Set keep_last or older_than_days; use clear_operations to remove everything", {}, request_id)
    records, total = _read()
    kept = records
    if older_than_days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        kept = [record for record in kept if _created_after(record, cutoff)]
    if keep_last > 0:
        kept = kept[-keep_last:]
    removed = total - len(kept)
    if removed > 0:
        try:
            _write_records(kept)
        except OSError as exc:
            return _error("CAPABILITY_UNAVAILABLE", f"Could not rewrite operation history: {type(exc).__name__}: {exc}", {"log_path": str(LOG_PATH)}, request_id)
    data = {
        "total_before": total,
        "total_after": len(kept),
        "removed": removed,
        "keep_last": keep_last,
        "older_than_days": older_than_days,
        "log_path": str(LOG_PATH),
    }
    return _result(envelope(request_id, "complete", data, []))


def clear_operations(confirm=False):
    request_id = _request()
    if confirm is not True:
        return _error("CONFIRM_REQUIRED", "clear_operations deletes the history log; pass confirm=true", {}, request_id)
    records, total = _read()
    removed = total
    try:
        if LOG_PATH.is_file():
            LOG_PATH.unlink()
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not remove operation history: {type(exc).__name__}: {exc}", {"log_path": str(LOG_PATH)}, request_id)
    data = {"removed": removed, "log_path": str(LOG_PATH), "cleared": True}
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "list_operations": {
        "fn": list_operations,
        "description": "List local operation history for mutating bridge calls with optional tool/object/status/lease filters. Metadata only; script text is not stored.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST, "default": 50},
                "tool": {"type": "string", "default": ""},
                "object_id": {"type": "string", "default": ""},
                "status": {"type": "string", "default": ""},
                "lease_id": {"type": "string", "default": ""},
                "client_key": {"type": "string", "maxLength": 128, "default": ""},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "get_operation": {
        "fn": get_operation,
        "description": "Read one local operation-history record by operation_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"operation_id": {"type": "string", "minLength": 1}},
            "required": ["operation_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "operations_for_object": {
        "fn": operations_for_object,
        "description": "List local operation-history records whose affected-object set contains object_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "object_id": {"type": "string", "minLength": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST, "default": 50},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "operation_history_summary": {
        "fn": operation_history_summary,
        "description": "Summarize local operation history: counts by tool/status/lease, affected object count, active lease and latest/oldest records.",
        "inputSchema": {
            "type": "object",
            "properties": {"client_key": {"type": "string", "maxLength": 128, "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST, "default": 200}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "set_operation_lease": {
        "fn": set_operation_lease,
        "description": "Set or clear a lease id/label attached to subsequent logged mutating calls. Metadata only; does not lock Blender or modify the scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lease_id": {"type": "string", "maxLength": MAX_LEASE, "default": ""},
                "label": {"type": "string", "maxLength": MAX_LEASE_LABEL, "default": ""},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "prune_operations": {
        "fn": prune_operations,
        "description": "Prune the local operation-history log by age and/or keep_last count. Requires confirm=true; never touches the scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keep_last": {"type": "integer", "minimum": 0, "maximum": MAX_LINES, "default": 500},
                "older_than_days": {"type": "number", "minimum": 0, "maximum": 3650, "default": 0},
                "confirm": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    "clear_operations": {
        "fn": clear_operations,
        "description": "Delete the local operation-history log. Requires confirm=true; never touches the scene.",
        "inputSchema": {
            "type": "object",
            "properties": {"confirm": {"type": "boolean", "default": False}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
    },
}


def bridge_clients():
    return _result(envelope(_request(), "complete", {
        "clients": client_context.clients(), "recent_seconds": client_context.RECENT_SECONDS,
        "basis": "observed_requests", "note": "Descriptive identity only; recent activity is not proof of an open connection."}, []))

TOOLS["bridge_clients"] = {
    "fn": bridge_clients,
    "description": "Read bounded observed client identities, last activity, declared scene pins and lease labels. Metadata only; no authorization or connection liveness guarantee.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}

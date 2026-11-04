# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only recent-project listing from Blender's recent-files.txt."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import bpy

from . import checkpoints
from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_ITEMS = 100
UNSAVED_RULE = (
    "Listing is read-only. Opening a project would replace the current document and "
    "requires a restart-aware flow with explicit save/discard consent; it is not implemented here."
)


def _recent_path():
    try:
        value = bpy.utils.user_resource("CONFIG", path="recent-files.txt")
    except Exception:
        value = ""
    return Path(value) if value else None


def _dirty():
    return bool(bpy.data.is_dirty)


def _known_paths(path):
    entries = []
    seen = set()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return entries, None
    for line in lines:
        value = line.strip()
        if not value:
            continue
        try:
            key = str(Path(value).resolve(strict=False)).lower()
        except OSError:
            key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        entries.append(value)
    return entries, len(lines)


def _entry(raw, current_path):
    path = Path(raw).expanduser()
    exists = path.is_file()
    stat = None
    if exists:
        try:
            stat = path.stat()
        except OSError:
            exists = False
    current = False
    if current_path:
        try:
            current = path.resolve(strict=False) == Path(current_path).resolve(strict=False)
        except OSError:
            current = False
    return {
        "path": str(path),
        "name": path.name,
        "directory": str(path.parent),
        "exists": exists,
        "is_current": current,
        "size_bytes": int(stat.st_size) if stat else None,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds") if stat else None,
        "current_dirty": _dirty() if current else None,
    }


def list_recent_projects(limit=20):
    request_id = _request()
    limit = max(1, min(int(limit), MAX_ITEMS))
    path = _recent_path()
    if path is None or not path.is_file():
        return _result(
            envelope(
                request_id,
                "complete",
                {
                    "recent_file": str(path) if path else None,
                    "count": 0,
                    "total": 0,
                    "truncated": False,
                    "projects": [],
                    "current_file": bpy.data.filepath or None,
                    "current_dirty": _dirty(),
                    "unsaved_state_rule": UNSAVED_RULE,
                    "note": "No Blender recent-files.txt is available.",
                },
                [],
            )
        )
    raw_entries, line_count = _known_paths(path)
    current_path = bpy.data.filepath or None
    entries = [_entry(raw, current_path) for raw in raw_entries]
    data = {
        "recent_file": str(path),
        "count": min(len(entries), limit),
        "total": len(entries),
        "truncated": len(entries) > limit,
        "projects": entries[:limit],
        "current_file": current_path,
        "current_dirty": _dirty(),
        "unsaved_state_rule": UNSAVED_RULE,
        "note": "Read-only listing; use open_recent_project to open a listed project.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _resolve_recent(identifier):
    raw = str(identifier or "").strip()
    if not raw:
        raise ValueError("project path is required")
    path = _recent_path()
    entries, _ = _known_paths(path) if path else ([], None)
    target = Path(raw).expanduser()
    try:
        resolved_target = target.resolve(strict=False)
    except OSError:
        resolved_target = target
    for entry in entries:
        candidate = Path(entry).expanduser()
        try:
            if candidate.resolve(strict=False) == resolved_target or candidate.name == raw:
                return candidate.resolve()
        except OSError:
            continue
    raise ValueError(f"Project '{identifier}' is not in Blender's recent-files list")


def open_recent_project(project, unsaved="refuse", confirm=False):
    request_id = _request()
    if not confirm:
        return _error("INVALID_INPUT", "open_recent_project requires confirm=true", {"confirm": False}, request_id)
    if checkpoints.PENDING:
        return _error("BUSY", "A checkpoint restore or project open is already scheduled", {"path": checkpoints.PENDING.get("path")}, request_id)
    try:
        target = _resolve_recent(project)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    if not target.is_file():
        return _error("OBJECT_NOT_FOUND", f"Recent project does not exist: {target}", {"path": str(target)}, request_id)
    current_path = bpy.data.filepath or None
    try:
        if current_path and Path(current_path).resolve() == target:
            return _result(envelope(request_id, "complete", {"already_open": True, "target": str(target)}, []))
    except OSError:
        pass
    if unsaved not in {"refuse", "save", "discard"}:
        return _error("INVALID_INPUT", "unsaved must be refuse, save or discard", {}, request_id)
    dirty = _dirty()
    safety = None
    saved = False
    if dirty:
        if unsaved == "refuse":
            return _error(
                "UNSAVED_CHANGES",
                "The current file has unsaved changes; choose unsaved='save' or 'discard' explicitly",
                {"current_file": current_path, "target": str(target), "options": ["save", "discard"]},
                request_id,
            )
        if unsaved == "save":
            if not current_path:
                return _error("INVALID_INPUT", "Cannot save an untitled file before opening a project", {}, request_id)
            try:
                result = bpy.ops.wm.save_mainfile()
            except Exception as exc:
                return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"current_file": current_path}, request_id)
            if "FINISHED" not in set(result):
                return _error("CAPABILITY_UNAVAILABLE", f"Blender did not finish saving: {sorted(result)}", {}, request_id)
            saved = True
        else:
            safety_result = checkpoints.create_checkpoint(
                name=f"before-project-open-{target.stem}",
                note=f"Safety checkpoint before opening {target.name}",
            )
            safety_envelope = safety_result.get("structuredContent") or {}
            if safety_envelope.get("status") != "complete":
                return _error(
                    "CAPABILITY_UNAVAILABLE",
                    "Could not create the safety checkpoint; project open was not scheduled",
                    {"safety_errors": safety_envelope.get("errors") or []},
                    request_id,
                )
            safety = safety_envelope.get("data", {}).get("checkpoint")
    callback = checkpoints._schedule_open(target)
    data = {
        "target": str(target),
        "current_file": current_path,
        "unsaved": unsaved,
        "dirty_before": dirty,
        "saved_before_open": saved,
        "safety_checkpoint": safety,
        "open_scheduled": True,
        "restore_scheduled": True,
        "bridge_restart_expected": False,
        "scene_state_changed": True,
        "delay_seconds": 0.75,
        "callback_registered": callback is not None,
        "note": (
            "The recent project will be opened after this response; the bridge is expected to keep "
            "serving. Re-read the scene with list_scenes/inspect_scene, and rediscover only if the "
            "connection dropped. The current unsaved state is preserved only by the safety checkpoint "
            "when unsaved='discard'."
        ),
    }
    return _result(envelope(request_id, "partial", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "open_recent_project": {
        "fn": open_recent_project,
        "description": "Open a project from Blender's recent-files list after confirm=true. If dirty, unsaved='save' or 'discard' is required; discard creates a safety checkpoint. Schedules open_mainfile and reports scene_state_changed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "minLength": 1},
                "unsaved": {"type": "string", "enum": ["refuse", "save", "discard"], "default": "refuse"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["project"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
    "list_recent_projects": {
        "fn": list_recent_projects,
        "description": "List Blender recent projects from recent-files.txt with existence, size, mtime and current/dirty state. Read-only; does not open or save files.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_ITEMS, "default": 20}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

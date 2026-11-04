# SPDX-License-Identifier: GPL-3.0-or-later
"""Crash-recovery checkpoint copies and deferred restore.

Checkpoints are written to a bridge-managed temp folder, never over the user's
file. Restore is scheduled after the tool response because opening a blend file
unloads the current document and may restart the bridge.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import bpy

from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

CHECKPOINT_DIR = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "checkpoints"
MAX_LIST = 200
SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")
PENDING = {}
RESTORE_LOG = CHECKPOINT_DIR / "restore_errors.log"


def _slug(value):
    cleaned = SLUG_RE.sub("-", str(value or "").strip()).strip("-._")
    return cleaned[:48] or "checkpoint"


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _metadata_path(path):
    return path.with_suffix(".json")


def _read_metadata(path):
    sidecar = _metadata_path(path)
    if sidecar.is_file():
        try:
            return json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def create_checkpoint(name="", note=""):
    request_id = _request()
    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    source_path = bpy.data.filepath or None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    path = CHECKPOINT_DIR / f"{stamp}-{_slug(name)}-{uuid.uuid4().hex[:6]}.blend"
    try:
        bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True)
    except Exception as exc:
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"path": str(path)}, request_id)
    if not path.is_file():
        return _error("CAPABILITY_UNAVAILABLE", "Blender did not write the checkpoint file", {"path": str(path)}, request_id)
    size = path.stat().st_size
    digest = _sha256(path)
    metadata = {
        "checkpoint_id": path.stem,
        "name": str(name or "manual").strip() or "manual",
        "path": str(path),
        "created_at": _now(),
        "source_file": source_path,
        "source_file_name": Path(source_path).name if source_path else None,
        "scene": scene.name if scene else None,
        "frame": int(scene.frame_current) if scene else None,
        "object_count": len(scene.objects) if scene else None,
        "scene_revision": _scene_revision() if scene else None,
        "size_bytes": size,
        "sha256": digest,
        "note": str(note or "")[:300],
        "restore_supported": True,
    }
    try:
        _metadata_path(path).write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    except OSError as exc:
        metadata["metadata_error"] = f"{type(exc).__name__}: {exc}"
    data = {
        "checkpoint": metadata,
        "checkpoint_dir": str(CHECKPOINT_DIR),
        "current_filepath_unchanged": (bpy.data.filepath or None) == source_path,
        "current_filepath": bpy.data.filepath or None,
        "file_is_dirty": bool(bpy.data.is_dirty),
        "saved": False,
        "restore_supported": True,
        "note": (
            "A recovery copy was written to the bridge temp folder; the open file was not saved "
            "or replaced. restore_checkpoint requires confirm=true, creates a safety checkpoint "
            "and opens the target after the response."
        ),
    }
    return _result(envelope(request_id, "complete", data, []))


def _resolve_checkpoint(identifier):
    raw = str(identifier or "").strip()
    if not raw:
        raise ValueError("checkpoint id or path is required")
    root = CHECKPOINT_DIR.resolve()
    candidates = [Path(raw).expanduser()]
    if not Path(raw).suffix:
        candidates.append(CHECKPOINT_DIR / (Path(raw).name + ".blend"))
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.suffix.lower() != ".blend" or not resolved.is_file():
            continue
        if resolved != root and root not in resolved.parents:
            continue
        return resolved
    for candidate in CHECKPOINT_DIR.glob("*.blend"):
        if candidate.stem == Path(raw).stem:
            return candidate.resolve()
    raise ValueError(f"Checkpoint '{identifier}' not found in {CHECKPOINT_DIR}")


def _schedule_open(path):
    def open_now():
        try:
            bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
        except Exception as exc:
            try:
                CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
                with RESTORE_LOG.open("a", encoding="utf-8") as handle:
                    handle.write(f"{_now()} {path}: {type(exc).__name__}: {exc}\n")
            except OSError:
                pass
        finally:
            PENDING.clear()
        return None

    PENDING.update({"path": str(path), "started_at": _now(), "callback": open_now})
    bpy.app.timers.register(open_now, first_interval=0.75)
    return open_now


def restore_checkpoint(checkpoint, confirm=False, create_safety=True, expected_sha256=""):
    request_id = _request()
    if not confirm:
        return _error(
            "INVALID_INPUT",
            "restore_checkpoint requires confirm=true; it replaces the open document",
            {"confirm": False},
            request_id,
        )
    if PENDING:
        return _error("BUSY", "A checkpoint restore is already scheduled", {"path": PENDING.get("path")}, request_id)
    try:
        target = _resolve_checkpoint(checkpoint)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    target_hash = _sha256(target)
    if expected_sha256 and expected_sha256 != target_hash:
        return _error(
            "STALE_OBSERVATION",
            "Checkpoint does not match expected_sha256",
            {"expected": expected_sha256, "actual": target_hash},
            request_id,
        )
    current_path = bpy.data.filepath or None
    if current_path:
        try:
            if Path(current_path).resolve() == target:
                return _result(
                    envelope(
                        request_id,
                        "complete",
                        {"already_open": True, "target": str(target), "sha256": target_hash},
                        [],
                    )
                )
        except OSError:
            pass
    safety = None
    if create_safety:
        safety_result = create_checkpoint(name=f"before-restore-{target.stem}", note=f"Safety checkpoint before opening {target.name}")
        safety_envelope = safety_result.get("structuredContent") or {}
        if safety_envelope.get("status") != "complete":
            errors = safety_envelope.get("errors") or []
            return _error(
                "CAPABILITY_UNAVAILABLE",
                "Could not create the safety checkpoint; restore was not scheduled",
                {"safety_errors": errors},
                request_id,
            )
        safety = safety_envelope.get("data", {}).get("checkpoint")
    callback = _schedule_open(target)
    request_record = {
        "target": str(target),
        "sha256": target_hash,
        "safety_checkpoint": safety,
        "current_file": current_path,
        "scheduled_at": _now(),
        "status": "scheduled",
        "bridge_restart_expected": False,
        "scene_state_changed": True,
    }
    try:
        CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
        (CHECKPOINT_DIR / f"restore-{uuid.uuid4().hex[:8]}.json").write_text(
            json.dumps(request_record, indent=2), encoding="utf-8"
        )
    except OSError:
        pass
    data = {
        **request_record,
        "confirm": True,
        "restore_scheduled": True,
        "delay_seconds": 0.75,
        "callback_registered": callback is not None,
        "note": (
            "The checkpoint will be opened after this response; the current filepath becomes the "
            "checkpoint copy. The bridge is expected to keep serving, but the scene state changes: "
            "re-read it with list_scenes or inspect_scene. If the connection drops, rediscover the "
            "instance. The previous state is preserved in the safety checkpoint."
        ),
    }
    return _result(envelope(request_id, "partial", data, []))


def list_checkpoints(limit=50):
    request_id = _request()
    limit = max(1, min(int(limit), MAX_LIST))
    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(CHECKPOINT_DIR.glob("*.blend"), key=lambda path: path.stat().st_mtime, reverse=True)
    entries = []
    for path in files[:limit]:
        metadata = _read_metadata(path)
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append(
            {
                "checkpoint_id": metadata.get("checkpoint_id") or path.stem,
                "name": metadata.get("name") or path.stem,
                "path": str(path),
                "created_at": metadata.get("created_at"),
                "source_file": metadata.get("source_file"),
                "source_file_name": metadata.get("source_file_name"),
                "scene": metadata.get("scene"),
                "frame": metadata.get("frame"),
                "object_count": metadata.get("object_count"),
                "size_bytes": int(stat.st_size),
                "sha256": metadata.get("sha256"),
                "note": metadata.get("note"),
                "restore_supported": True,
            }
        )
    data = {
        "checkpoint_dir": str(CHECKPOINT_DIR),
        "count": len(entries),
        "total_files": len(files),
        "truncated": len(files) > len(entries),
        "checkpoints": entries,
        "restore_supported": False,
        "note": "Checkpoint copies are local recovery files. Restoring in-process is not supported.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "create_checkpoint": {
        "fn": create_checkpoint,
        "description": "Write a recovery copy of the current blend state to the bridge temp checkpoint folder, with scene/frame/object metadata, size and SHA-256. Does not save or replace the open file. Restore is not supported in-process.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "", "maxLength": 120},
                "note": {"type": "string", "default": "", "maxLength": 300},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "restore_checkpoint": {
        "fn": restore_checkpoint,
        "description": "Schedule opening a recovery checkpoint after an explicit confirm=true. Creates a safety checkpoint by default and reports bridge_restart_expected. Replaces the open document when the deferred open runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "checkpoint": {"type": "string", "minLength": 1},
                "confirm": {"type": "boolean", "default": False},
                "create_safety": {"type": "boolean", "default": True},
                "expected_sha256": {"type": "string", "default": ""},
            },
            "required": ["checkpoint"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
    "list_checkpoints": {
        "fn": list_checkpoints,
        "description": "List recovery copies in the bridge temp checkpoint folder with metadata, size and SHA-256. Restore uses restore_checkpoint.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

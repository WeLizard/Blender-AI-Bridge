# SPDX-License-Identifier: GPL-3.0-or-later
"""Save the open Blender document in place under a host write lease."""

import hashlib
from pathlib import Path
import stat

from .. import revision_context, write_leases
from . import checkpoints
from .contract import _error, _request, _result
from .vision_contract import envelope


def _named_path(filepath):
    if not filepath or filepath.startswith("//"):
        return None
    path = Path(filepath)
    return path if path.is_absolute() and path.suffix.lower() == ".blend" else None


def _file_state(path):
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or not metadata.st_ino:
        raise OSError("Expected an existing regular .blend file with a file identity")
    identity = (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )
    token = hashlib.sha256(repr(identity).encode("ascii")).hexdigest()
    return token, metadata.st_size


def current_file_context():
    import bpy

    filepath = bpy.data.filepath
    path = _named_path(filepath)
    token = ""
    if path is not None:
        try:
            token, _ = _file_state(path)
        except OSError:
            pass
    return {
        "filepath": filepath if path is not None else "",
        "file_token": token,
        "file_is_dirty": bool(bpy.data.is_dirty),
    }


def save_current_blend(expected_filepath, expected_revision, file_token, confirm):
    import bpy

    request_id = _request()
    if confirm is not True:
        return _error(
            "INVALID_INPUT",
            "Saving the open file requires confirm=true",
            {},
            request_id,
        )
    if checkpoints.PENDING:
        return _error(
            "BUSY", "A checkpoint restore or project open is pending", {}, request_id
        )
    current_filepath = bpy.data.filepath
    current_path = _named_path(current_filepath)
    if current_path is None:
        return _error(
            "UNSAVED_BLEND", "An existing named .blend must be open", {}, request_id
        )
    expected_path = _named_path(expected_filepath)
    if expected_path is None:
        return _error(
            "INVALID_INPUT",
            "expected_filepath must be an absolute .blend path",
            {},
            request_id,
        )
    if expected_path != current_path:
        return _error(
            "STALE_OBSERVATION",
            "The open .blend path differs from expected_filepath",
            {},
            request_id,
        )
    scene_id = (write_leases.context() or {}).get("scene_id")
    if not scene_id:
        return _error(
            "LEASE_REQUIRED",
            "Saving the open file requires a host write lease",
            {},
            request_id,
        )
    if revision_context.observe(scene_id)["revision"] != expected_revision:
        return _error(
            "STALE_OBSERVATION",
            "The current write context differs from expected_revision",
            {},
            request_id,
        )

    operator = bpy.ops.wm.save_mainfile
    if not operator.poll():
        return _error(
            "CAPABILITY_UNAVAILABLE",
            "Blender cannot save in the current context",
            {},
            request_id,
        )
    try:
        before, _ = _file_state(current_path)
    except OSError:
        return _error(
            "FILE_UNAVAILABLE",
            "The current .blend could not be verified on disk",
            {},
            request_id,
        )
    if before != file_token:
        return _error(
            "STALE_OBSERVATION",
            "The current .blend has changed on disk",
            {},
            request_id,
        )
    try:
        result = operator(
            "EXEC_DEFAULT",
            filepath=current_filepath,
            check_existing=False,
            exit=False,
            incremental=False,
            show_save_modified_images_dialog=False,
        )
    except (RuntimeError, TypeError) as exc:
        return _error("BLEND_SAVE_FAILED", str(exc), {}, request_id)
    if result != {"FINISHED"}:
        return _error(
            "BLEND_SAVE_FAILED", "Blender did not finish the save", {}, request_id
        )

    try:
        after, byte_size = _file_state(current_path)
    except OSError:
        after, byte_size = "", 0
    if (
        _named_path(bpy.data.filepath) != current_path
        or not after
        or after == before
        or byte_size <= 0
    ):
        return _error(
            "BLEND_SAVE_UNVERIFIED",
            "Blender finished, but the saved .blend could not be verified",
            {"filepath": current_filepath},
            request_id,
        )
    data = {
        "filepath": bpy.data.filepath,
        "file_token_before": before,
        "file_token_after": after,
        "byte_size": byte_size,
        "scope": "entire_document",
    }
    return _result(envelope(request_id, "complete", data, []))


TOOLS = {
    "save_current_blend": {
        "fn": save_current_blend,
        "description": (
            "Save the entire open .blend in place without invoking a dialog. Requires explicit consent, "
            "a host write lease and current filepath, revision and file_token from observe_write_context. "
            "The revision checks the lease scene; the save includes all scenes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "expected_filepath": {"type": "string", "minLength": 1},
                "expected_revision": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                },
                "file_token": {"type": "string", "minLength": 64, "maxLength": 64},
                "confirm": {"type": "boolean"},
            },
            "required": [
                "expected_filepath",
                "expected_revision",
                "file_token",
                "confirm",
            ],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
}

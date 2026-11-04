# SPDX-License-Identifier: GPL-3.0-or-later
"""Addon-owned portable configuration; never reads or writes userpref.blend."""
import json
import os
from pathlib import Path
import uuid

FILENAME = "blender_ai_bridge_candidates.json"
VERSION = 1


def config_path():
    import bpy
    directory = bpy.utils.user_resource("CONFIG")
    if not directory or not Path(directory).is_absolute():
        raise ValueError("CONFIG_INVALID: Blender user configuration directory is unavailable")
    return Path(directory) / FILENAME


def get_root():
    path = config_path()
    if not path.exists():
        return ""
    if path.stat().st_size > 65536:
        raise ValueError("CONFIG_INVALID: candidate configuration exceeds size limit")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("CONFIG_INVALID: invalid candidate configuration JSON; preserve and repair " + str(path)) from exc
    if (not isinstance(document, dict) or set(document) != {"version", "candidate_storage_root"}
            or type(document["version"]) is not int or document["version"] != VERSION
            or not isinstance(document["candidate_storage_root"], str)):
        raise ValueError("CONFIG_INVALID: unsupported candidate configuration schema; preserve and repair " + str(path))
    return document["candidate_storage_root"]


def absolute_root(value):
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise ValueError("Choose an absolute persistent candidate directory")
    path = Path(value)
    # pathlib on Windows also calls incomplete //server paths absolute. A UNC
    # storage root requires both server and share, not Blender's //relative form.
    if os.name == "nt" and path.drive.startswith("\\\\"):
        parts = path.drive[2:].split("\\")
        if len(parts) < 2 or not all(parts):
            raise ValueError("A UNC candidate directory requires a server and share")
    return path.resolve()


def set_root(value):
    """Persist only our owned JSON after refusing unresolved prior storage."""
    from . import candidate_tasks
    if value:
        absolute_root(value)
    elif not isinstance(value, str):
        raise ValueError("CONFIG_REQUIRED: candidate directory must be a string")
    from . import slot_config, gpu_config
    gpu_config.validate_other_change(value)
    slot_config.validate_candidate_change(value)
    previous = get_root()  # Corrupt/unknown configuration is never blindly overwritten.
    if value == previous:
        return
    candidate_tasks.validate_storage_change(previous)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump({"version": VERSION, "candidate_storage_root": value}, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

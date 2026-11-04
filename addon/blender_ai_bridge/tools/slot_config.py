# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable slot configuration, independent of the candidate journal."""
import json
import os
from pathlib import Path
from . import candidate_config

ENV = "BLENDER_AI_BRIDGE_SLOT_ROOT"
FILENAME = "blender_ai_bridge_slots.json"
DEFAULTS = {
    "version": 1,
    "slot_storage_root": "",
    "max_slots": 4,
    "reservation_mb": 1024,
    "safety_mb": 2048,
    "watchdog_seconds": 15,
    "max_image_files": 128,
    "max_image_bytes": 1073741824,
}


def config_path():
    import bpy

    root = bpy.utils.user_resource("CONFIG")
    if not root or not Path(root).is_absolute():
        raise ValueError("CONFIG_INVALID: unavailable config directory")
    return Path(root) / FILENAME


def read():
    path = config_path()
    if not path.exists():
        return dict(DEFAULTS)
    if path.stat().st_size > 65536:
        raise ValueError("CONFIG_INVALID: slot configuration too large")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or set(value) != set(DEFAULTS)
        or value.get("version") != 1
    ):
        raise ValueError("CONFIG_INVALID: slot schema")
    if not isinstance(value["slot_storage_root"], str):
        raise ValueError("CONFIG_INVALID: slot root")
    for key, low, high in (
        ("max_slots", 1, 4),
        ("reservation_mb", 128, 65536),
        ("safety_mb", 128, 65536),
        ("watchdog_seconds", 5, 120),
        ("max_image_files", 1, 4096),
        ("max_image_bytes", 1048576, 17179869184),
    ):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError("CONFIG_INVALID: " + key)
    return value


def validate_root(value):
    if not value:
        raise ValueError("CONFIG_REQUIRED: choose a persistent slot storage directory")
    path = candidate_config.absolute_root(value)
    from . import gpu_config
    gpu_config.validate_other_change(str(path))
    raw = (
        os.environ["BLENDER_AI_BRIDGE_CANDIDATE_ROOT"]
        if "BLENDER_AI_BRIDGE_CANDIDATE_ROOT" in os.environ
        else candidate_config.get_root()
    )
    if raw:
        candidate = candidate_config.absolute_root(raw)
        if path == candidate or path in candidate.parents or candidate in path.parents:
            raise ValueError("CONFIG_INVALID: candidate and slot roots overlap")
    return path


def root():
    value = os.environ[ENV] if ENV in os.environ else read()["slot_storage_root"]
    return validate_root(value)


def validate_existing(path):
    from .slot_store import Store
    from .candidate_store import read_json, verify

    if not path.exists():
        return
    if any(path.iterdir()) and not (path / ".slot-key").is_file():
        raise ValueError("CONFIG_INVALID: existing target is not owned slot storage")
    db = Store(path)
    if any(
        record["state"] not in {"closed", "failed", "crashed"}
        for record in db.records()
    ):
        raise ValueError("BUSY: target has unresolved slots")
    for name in ("copy-records", "jobs"):
        for record_path in (path / name).glob("*.json"):
            record = verify(read_json(record_path), db.key)
            if name == "copy-records" and not record.get("cleaned"):
                raise ValueError(
                    "BUSY: storage has retained copy bundles; explicitly clean them first"
                )
            if name == "jobs" and record["state"] not in {
                "completed",
                "failed",
                "cancelled",
                "crashed",
            }:
                raise ValueError("BUSY: storage has unresolved jobs")


def validate_candidate_change(value):
    """Protect the slot namespace when the other configuration setter changes."""
    import sys

    runtime = sys.modules.get(__package__ + ".slots")
    current = getattr(runtime, "MANAGER", None) if runtime else None
    if current is not None:
        slot = current.db.root
    else:
        raw = os.environ[ENV] if ENV in os.environ else read()["slot_storage_root"]
        if not raw:
            return
        slot = candidate_config.absolute_root(raw)
    values = [value] if value else []
    if (
        "BLENDER_AI_BRIDGE_CANDIDATE_ROOT" in os.environ
        and os.environ["BLENDER_AI_BRIDGE_CANDIDATE_ROOT"]
    ):
        values.append(os.environ["BLENDER_AI_BRIDGE_CANDIDATE_ROOT"])
    for raw in values:
        candidate = candidate_config.absolute_root(raw)
        if candidate == slot or candidate in slot.parents or slot in candidate.parents:
            raise ValueError("CONFIG_INVALID: candidate and slot roots overlap")


def set_root(value):
    from . import slots

    previous = read()
    if value == previous["slot_storage_root"]:
        return
    if value:
        target = validate_root(value)
        validate_existing(target)
    slots.validate_storage_change()
    if previous["slot_storage_root"]:
        validate_existing(validate_root(previous["slot_storage_root"]))
    previous["slot_storage_root"] = value
    from .candidate_store import atomic

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic(path, previous)


def available_memory_mb():
    if os.name == "nt":
        import ctypes

        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong)
                for name in (
                    "total",
                    "available",
                    "page_total",
                    "page_available",
                    "virtual_total",
                    "virtual_available",
                    "extended",
                )
            ]

        status = Memory()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ValueError("SLOT_ADMISSION_REFUSED: RAM measurement failed")
        return status.available // (1024 * 1024)
    try:
        return (
            os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
        )
    except (ValueError, OSError, AttributeError):
        raise ValueError("SLOT_ADMISSION_REFUSED: RAM unknown")

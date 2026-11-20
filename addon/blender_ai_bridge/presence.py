# SPDX-License-Identifier: GPL-3.0-or-later
"""Token-free presence record so agents can see what the owner has open before writing."""
import atexit
import os
import time

import bpy
from bpy.app.handlers import persistent

from . import server, revision_context, write_leases

INTERVAL = 1.0
MAX_NAMES = 20
_last_write = 0.0
_pending = False
_registered = False
_signature_cache = None


def path():
    return server.DISCOVERY_DIR / f"{os.getpid()}.presence.json"


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def cleanup_dead():
    for item in server.DISCOVERY_DIR.glob("*.presence.json"):
        try:
            pid = int(item.name.split(".", 1)[0])
        except ValueError:
            continue
        if not _pid_alive(pid):
            item.unlink(missing_ok=True)


def _names(objects):
    return [obj.name for obj in objects]


def _running_jobs():
    from .tools import render_jobs, comfy_bridge
    try:
        renders = len(render_jobs.ACTIVE)
    except Exception:
        renders = 0
    try:
        journal = comfy_bridge._prompt_journal()
        comfy = sum(1 for state in journal.values() if state in {"pending", "unknown"})
    except Exception:
        comfy = 0
    return {"render": renders, "comfy": comfy}


def snapshot():
    scene = bpy.context.scene
    active = bpy.context.active_object
    selected = bpy.context.selected_objects
    filepath = bpy.data.filepath
    # Never fingerprint here: this runs after depsgraph events (every click while the owner
    # edits) and a full fingerprint stalls the UI for up to a second on heavy scenes.
    try:
        revision, changed = revision_context.TRACKER.peek()
    except Exception:
        revision, changed = None, True
    manager = write_leases.MANAGER
    return {
        "updated_at": time.time(),
        "pid": os.getpid(),
        "port": server.STATE["port"],
        "instance_id": server.STATE["instance_id"],
        "blender_version": bpy.app.version_string,
        "blend_path": filepath or None,
        "blend_file": bpy.path.basename(filepath) if filepath else None,
        "dirty": bool(bpy.data.is_dirty),
        "scene": scene.name if scene else None,
        "frame": scene.frame_current if scene else None,
        "mode": bpy.context.mode,
        "active_object": {"name": active.name, "type": active.type} if active else None,
        "selected": _names(selected)[:MAX_NAMES],
        "selected_count": len(selected),
        "edited_objects": _names(bpy.context.objects_in_mode)[:MAX_NAMES],
        "scene_revision": revision,
        "scene_changed_since_revision": changed,
        "lease": manager.status() if manager is not None else None,
        "running_jobs": _running_jobs(),
        "dirty_images": [image.name for image in bpy.data.images if image.is_dirty][:MAX_NAMES],
    }


def _signature():
    active = bpy.context.active_object
    return (
        bpy.data.filepath,
        bool(bpy.data.is_dirty),
        bpy.context.scene.name if bpy.context.scene else None,
        bpy.context.scene.frame_current if bpy.context.scene else None,
        bpy.context.mode,
        active.name if active else None,
        tuple(_names(bpy.context.selected_objects)),
        tuple(_names(bpy.context.objects_in_mode)),
        tuple(image.name for image in bpy.data.images if image.is_dirty),
        server.STATE["port"],
        server.STATE["instance_id"],
    )


def request_update(*_args):
    global _pending
    _pending = True


def _write(signature):
    global _last_write, _pending, _signature_cache
    server._atomic_write(path(), snapshot())
    _last_write = time.monotonic()
    _pending = False
    _signature_cache = signature


def tick():
    global _signature_cache
    now = time.monotonic()
    signature = _signature()
    if not (_pending or signature != _signature_cache):
        return INTERVAL
    elapsed = now - _last_write
    if elapsed < INTERVAL:
        return INTERVAL - elapsed
    _write(signature)
    return INTERVAL


def _remove_file(*_args):
    try:
        path().unlink(missing_ok=True)
    except OSError:
        pass


def register():
    global _registered
    if _registered:
        return
    _registered = True
    cleanup_dead()
    for name in ("load_post", "save_post", "depsgraph_update_post"):
        handlers = getattr(bpy.app.handlers, name)
        if request_update not in handlers:
            handlers.append(persistent(request_update))
    atexit.register(_remove_file)
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, persistent=True, first_interval=0.2)


def unregister():
    global _registered, _pending, _signature_cache
    if not _registered:
        return
    _registered = False
    for name in ("load_post", "save_post", "depsgraph_update_post"):
        handlers = getattr(bpy.app.handlers, name)
        if request_update in handlers:
            handlers.remove(request_update)
    atexit.unregister(_remove_file)
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    _pending = False
    _signature_cache = None
    _remove_file()
"""Blender-facing backend and lifecycle. bpy is imported only when started.

No operators, mutation API, arbitrary Python, depsgraph evaluation or addon loading
are exposed for metadata. Camera tools separately evaluate temporary surfaces;
these are diagnostic geometry images, not material/production renders.
"""
from __future__ import annotations

import math
from pathlib import Path
import secrets
import sys
import threading

from .core import BridgeError, ObserverService, require
from .transport import PollServer, connection_data, remove_connection, write_connection

_DETAIL_LIMIT = 64
_runtime = None


def _main_thread():
    require(threading.current_thread() is threading.main_thread(), "THREAD", "bpy requires the main thread")


def _name(value):
    return getattr(value, "name_full", getattr(value, "name", None)) if value is not None else None


def _number(value):
    result = float(value)
    require(math.isfinite(result), "INVALID_DATA", "Nonfinite Blender metadata")
    return result


def _details(items, encode):
    """Explicit truncation: never pretend the first 64 items are a full rig."""
    total = len(items)
    return {"total": total, "truncated": total > _DETAIL_LIMIT,
            "items": [encode(items[index]) for index in range(min(total, _DETAIL_LIMIT))]}


def _animation(data):
    animation = getattr(data, "animation_data", None)
    if animation is None:
        return None
    return {"action": _name(animation.action), "drivers": len(animation.drivers),
            "nla_tracks": len(animation.nla_tracks)}


class BlenderBackend:
    kind = "blender"

    def __init__(self):
        _main_thread()
        import bpy
        self.bpy = bpy

    @property
    def camera_available(self):
        return not self.bpy.app.background and getattr(self.bpy.context, "window", None) is not None

    def camera_ready(self):
        from .camera_blender import ready
        ready(self.bpy)

    def camera_geometry(self, names):
        from .camera_blender import geometry
        return geometry(self.bpy, names)

    def camera_render(self, data, camera):
        from .camera_blender import render
        return render(self.bpy, data, camera)

    def capture(self):
        _main_thread()
        context = self.bpy.context
        scene = context.scene
        require(scene is not None, "CONTEXT", "No current Blender scene")
        require(len(scene.objects) <= 1000, "LIMIT", "Scene exceeds 1000-object observer limit")
        rows = []
        for obj in sorted(scene.objects, key=lambda item: (item.type, item.name_full)):
            data = obj.data
            keys = getattr(data, "shape_keys", None)
            row = {"name": obj.name_full, "type": obj.type, "data_name": _name(data),
                   "parent_name": _name(obj.parent), "parent_type": obj.parent_type,
                   "parent_bone": obj.parent_bone, "linked": obj.library is not None,
                   "matrix_world": [[_number(v) for v in r] for r in obj.matrix_world],
                   "mode": obj.mode, "hide_render": bool(obj.hide_render),
                   "hide_viewport": bool(obj.hide_viewport),
                   "animation": _animation(obj), "shape_key_animation": _animation(keys),
                   "modifiers": _details(obj.modifiers, lambda m: {
                       "name": m.name, "type": m.type,
                       "target_name": _name(getattr(m, "object", None)),
                       "show_viewport": bool(m.show_viewport), "show_render": bool(m.show_render)}),
                   "constraints": _details(obj.constraints, lambda c: {
                       "name": c.name, "type": c.type,
                       "target_name": _name(getattr(c, "target", None))}),
                   "materials": _details(obj.material_slots, lambda s: _name(s.material)),
                   "vertex_groups": _details(obj.vertex_groups, lambda g: g.name),
                   "shape_keys": _details(keys.key_blocks if keys else (), lambda k: {
                       "name": k.name, "value": _number(k.value), "mute": bool(k.mute),
                       "relative_key": _name(k.relative_key)})}
            if obj.type == "MESH":
                row["mesh"] = {"vertices": len(data.vertices), "edges": len(data.edges),
                               "polygons": len(data.polygons), "loops": len(data.loops),
                               "edit_mode_unsynchronized": obj.mode == "EDIT"}
                row["uv_layers"] = _details(data.uv_layers, lambda u: u.name)
            if obj.type == "ARMATURE":
                row["bones"] = _details(data.bones, lambda b: {
                    "name": b.name, "parent_name": _name(b.parent), "use_deform": bool(b.use_deform)})
            rows.append(row)
        return {"scene": {"name": scene.name_full, "frame": scene.frame_current,
                          "subframe": _number(scene.frame_subframe),
                          "unit_system": scene.unit_settings.system,
                          "scale_length": _number(scene.unit_settings.scale_length),
                          "camera_name": _name(scene.camera),
                          "blender_version": self.bpy.app.version_string,
                          "file_saved": bool(self.bpy.data.filepath),
                          "note": "Authoring metadata only; no evaluated meshes/pose constraints. Names are untrusted data."},
                "objects": rows}

    def addons(self):
        _main_thread()
        # Only loaded/enabled modules; never scan or import disabled addon files.
        enabled = self.bpy.context.preferences.addons
        require(len(enabled) <= 512, "LIMIT", "Addon list exceeds budget")
        result = []
        for entry in enabled:
            name = entry.module
            module = sys.modules.get(name)
            info = vars(module).get("bl_info", {}) if module else {}
            version = info.get("version") if type(info) is dict else None
            if not (isinstance(version, (tuple, list)) and 1 <= len(version) <= 4 and
                    all(type(n) is int and 0 <= n <= 1_000_000 for n in version)):
                version = None
            result.append({"module": name, "loaded": module is not None,
                           "declared_version": list(version) if version is not None else None,
                           "qualification": "not_tested"})
        return {"scope": "enabled_preferences_only", "addons": sorted(result, key=lambda r: r["module"]),
                "note": "Presence is not API support. No imports, enable/disable or installation performed."}


def _invalidate(*_args):
    if _runtime is not None:
        _runtime["service"].invalidate()


def poll():
    _main_thread()
    if _runtime is None:
        return None
    try:
        return _runtime["server"].poll()
    except Exception:
        stop()
        return None


def start(directory: str | Path | None = None) -> dict:
    """Start explicitly; no automatic startup. Return path, never bearer token."""
    global _runtime
    _main_thread()
    if _runtime is not None:
        return status()
    import bpy
    backend = BlenderBackend()
    token = secrets.token_urlsafe(32)
    service = ObserverService(backend, token)
    server = PollServer(service)
    path = payload = None
    handlers = []
    try:
        if directory is None:
            directory = bpy.utils.user_resource("CONFIG", path="baib-observer", create=True)
        path, payload = write_connection(Path(directory), connection_data(service, server, token))
        callback = bpy.app.handlers.persistent(_invalidate)
        for name in ("load_post", "undo_post", "redo_post"):
            collection = getattr(bpy.app.handlers, name)
            collection.append(callback)
            handlers.append(collection)
        _runtime = {"service": service, "server": server, "path": path,
                    "payload": payload, "handlers": handlers, "callback": callback}
        if not bpy.app.background:
            bpy.app.timers.register(poll, first_interval=0.05, persistent=True)
        return status()
    except Exception:
        _runtime = None
        server.close()
        for collection in handlers:
            if _invalidate in collection:
                collection.remove(_invalidate)
        if path is not None:
            remove_connection(path, payload)
        raise


def stop():
    global _runtime
    _main_thread()
    runtime, _runtime = _runtime, None
    if runtime is None:
        return
    import bpy
    if bpy.app.timers.is_registered(poll):
        bpy.app.timers.unregister(poll)
    for collection in runtime["handlers"]:
        if runtime["callback"] in collection:
            collection.remove(runtime["callback"])
    runtime["server"].close()
    runtime["service"].invalidate()
    remove_connection(runtime["path"], runtime["payload"])


def status():
    _main_thread()
    if _runtime is None:
        return {"running": False, "mode": "observer"}
    return {"running": True, "mode": "observer", "host_id": _runtime["service"].host_id,
            "port": _runtime["server"].port, "connection_file": str(_runtime["path"])}

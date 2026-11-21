# SPDX-License-Identifier: GPL-3.0-or-later
"""Reload the bridge add-on from disk without restarting Blender."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import bpy

from .errors import ToolError

PACKAGE = __package__.rsplit(".", 1)[0]
LAST = {}


def _busy():
    reasons = []
    from . import candidate_tasks, render_jobs, slots
    manager = getattr(slots, "MANAGER", None)
    if manager is not None and getattr(manager, "active", None):
        reasons.append(f"{len(manager.active)} agent slot(s) open")
    if any(p.poll() is None for p in list(render_jobs.ACTIVE.values())):
        reasons.append("render/export job running")
    if candidate_tasks.ACTIVE:
        reasons.append(f"{len(candidate_tasks.ACTIVE)} candidate job(s) running")
    return reasons


def _do_reload():
    import addon_utils
    started = time.time()
    try:
        addon_utils.disable(PACKAGE, default_set=False)
        for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
            del sys.modules[name]
        mod = addon_utils.enable(PACKAGE, default_set=False, persistent=True)
        LAST.update(ok=mod is not None, seconds=round(time.time() - started, 3), finished_at=time.time(),
                    version=".".join(map(str, getattr(mod, "bl_info", {}).get("version", ()))) if mod else None)
        print(f"[blender_ai_bridge] reloaded from disk: {LAST}")
    except Exception as exc:  # leave a trace in the console; the add-on may need a manual enable
        LAST.update(ok=False, error=f"{type(exc).__name__}: {exc}")
        print(f"[blender_ai_bridge] reload failed: {LAST}")
    return None


def reload_bridge(confirm=False, force=False):
    package = sys.modules.get(PACKAGE)
    path = Path(getattr(package, "__file__", "") or "").parent
    info = {"package": PACKAGE, "path": str(path),
            "running_version": ".".join(map(str, getattr(package, "bl_info", {}).get("version", ())))}
    try:
        import tomllib
        info["version_on_disk"] = tomllib.loads((path / "blender_manifest.toml").read_text(encoding="utf-8")).get("version")
    except Exception:
        info["version_on_disk"] = None
    if not confirm:
        return {**info, "scheduled": False,
                "note": "Dry run. confirm=true unloads and re-imports every bridge module from this path. The server "
                        "restarts on a new port and token (clients re-discover it), write leases, overlay layers and "
                        "the operation queue are dropped. Scene data is not touched."}
    busy = _busy()
    if busy and not force:
        raise ToolError("RELOAD_BUSY: " + "; ".join(busy) + " (force=true stops them)")
    bpy.app.timers.register(_do_reload, first_interval=0.75)
    return {**info, "scheduled": True, "busy_stopped": busy,
            "note": "Reload starts in 0.75 s, after this reply. Re-acquire the write lease afterwards; "
                    "bridge_list_instances shows the new instance."}


TOOLS = {
    "reload_bridge": {
        "fn": reload_bridge,
        "description": "Reload the bridge add-on from its installed folder without restarting Blender (after files "
                       "were updated there). confirm=false only reports running and on-disk versions. Refuses while "
                       "slots or jobs run unless force=true. Restarts the server; leases and overlay layers are lost.",
        "inputSchema": {"type": "object", "properties": {
            "confirm": {"type": "boolean", "default": False},
            "force": {"type": "boolean", "default": False}},
            "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless Blender host for the deferred-restore end-to-end test.

Creates a marker object, writes a checkpoint, deletes the marker, then serves
the bridge. When a restore is scheduled it invokes the pending callback from
the main loop after a short delay, mimicking the add-on timer.
"""

import json
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402
from blender_ai_bridge.tools import checkpoints  # noqa: E402


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
    marker = bpy.context.active_object
    marker.name = "RestoreMarker"

    created = checkpoints.create_checkpoint("restore-e2e")
    if created.get("isError"):
        print("RESTORE_SETUP_FAILED", json.dumps(created.get("structuredContent")), flush=True)
        return 1
    data = created["structuredContent"]["data"]
    path = data["checkpoint"]["path"]
    if "RestoreMarker" not in bpy.data.objects:
        print("RESTORE_SETUP_FAILED marker missing before delete", flush=True)
        return 1
    bpy.data.objects.remove(bpy.data.objects["RestoreMarker"], do_unlink=True)

    started = server.start()
    print(
        "RESTORE_READY",
        json.dumps(
            {
                "path": path,
                "instance_id": started["instance_id"],
                "port": started["port"],
                "marker_before": True,
                "marker_after_delete": "RestoreMarker" in bpy.data.objects,
            }
        ),
        flush=True,
    )

    pending_since = None
    try:
        while True:
            execution.pump_once()
            if checkpoints.PENDING and pending_since is None:
                pending_since = time.monotonic()
            if pending_since is not None and time.monotonic() - pending_since > 1.0:
                callback = checkpoints.PENDING.get("callback")
                pending_since = None
                if callback is not None:
                    callback()
                    print(
                        "RESTORE_OPENED",
                        json.dumps(
                            {
                                "filepath": bpy.data.filepath or None,
                                "marker": "RestoreMarker" in bpy.data.objects,
                                "dirty": bool(bpy.data.is_dirty),
                            }
                        ),
                        flush=True,
                    )
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main() or 0)

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless Blender host for the deferred recent-project open test.

Creates two saved projects plus a temporary recent-files list, then serves the
bridge. A scheduled open is invoked from the main loop after a short delay.
"""

import json
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402
from blender_ai_bridge.tools import checkpoints  # noqa: E402


def build(path, marker):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
    marker_object = bpy.context.active_object
    marker_object.name = marker
    bpy.ops.object.select_all(action="DESELECT")
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    return marker_object.name


def main():
    workspace = Path(tempfile.mkdtemp(prefix="bridge-project-"))
    source = workspace / "source.blend"
    current = workspace / "current.blend"
    build(source, "RecentMarker")
    build(current, "CurrentMarker")
    recent = Path(bpy.utils.user_resource("CONFIG", path="recent-files.txt"))
    recent.parent.mkdir(parents=True, exist_ok=True)
    recent.write_text(str(source) + "\n" + str(current) + "\n", encoding="utf-8")

    started = server.start()
    print(
        "PROJECT_READY",
        json.dumps(
            {
                "workspace": str(workspace),
                "source": str(source),
                "current": str(current),
                "recent": str(recent),
                "instance_id": started["instance_id"],
                "port": started["port"],
                "marker": "CurrentMarker" in bpy.data.objects,
                "filepath": bpy.data.filepath,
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
                        "PROJECT_OPENED",
                        json.dumps(
                            {
                                "filepath": bpy.data.filepath or None,
                                "recent": "RecentMarker" in bpy.data.objects,
                                "current": "CurrentMarker" in bpy.data.objects,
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

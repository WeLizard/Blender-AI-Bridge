"""Background-safe API probe; does not create, restore, or capture a GUI window.

Run through Blender with --background --factory-startup --python-exit-code 1.
Interactive capture verification is deliberately a separate manual/API step.
"""

import json
import os
import sys

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import rig_studio  # noqa: E402

rig_studio.register()
try:
    inventory = rig_studio.execute({"command": "window.inspect"})
    views = rig_studio.execute({"command": "view.inspect"})
    assert inventory["ok"] and views["ok"], (inventory, views)
    # Blender may expose a virtual bpy Window in background mode; this is not
    # an OS window and cannot be used for screen capture.
    assert inventory["result"]["os_windows"] == []
    assert len(views["result"]["windows"]) == len(inventory["result"]["blender_windows"])
    capture = rig_studio.execute({"command": "view.capture", "kind": "ui_area",
                                  "window_id": "0x0", "area_id": "0x0",
                                  "path": os.path.join(ROOT, ".studio-cache", "never.png")})
    assert not capture["ok"] and capture["error"]["code"] == "context", capture
    print("RIG_STUDIO_WINDOW_SMOKE=" + json.dumps({"background": bpy.app.background,
        "windows": len(views["result"]["windows"]), "capture_error": capture["error"]["code"]}))
finally:
    rig_studio.unregister()

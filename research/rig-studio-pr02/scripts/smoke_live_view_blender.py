"""Viewport safety probe; does not save a .blend or change scene geometry.

Background: --background --factory-startup --python-exit-code 1 --python this_file
Interactive: import this script and call live_navigation_probe() in Blender's UI.
"""

import json
import os
import sys

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from rig_studio import live_view  # noqa: E402
from rig_studio.core import StudioError  # noqa: E402


def _scene_evidence():
    meshes = {obj.name: (tuple(tuple(vertex.co) for vertex in obj.data.vertices),
                         tuple(tuple(row) for row in obj.matrix_world))
              for obj in bpy.data.objects if obj.type == "MESH"}
    selected = {obj.name for obj in bpy.context.selected_objects}
    active = bpy.context.view_layer.objects.active
    return meshes, selected, active.name if active else None


def _targets():
    inventory = live_view.inspect(bpy.context)
    return [(window, area, region)
            for window in inventory["windows"]
            for area in window["areas"] if area["type"] == "VIEW_3D"
            for region in area["regions"] if region["available"]]


def _ids(window, area, region):
    return {"window_id": window["window_id"], "area_id": area["area_id"],
            "region_id": region["region_id"]}


def background_probe():
    assert bpy.app.background, "background_probe needs Blender --background"
    targets = _targets()  # inspect remains available in headless Blender.
    before = _scene_evidence()
    ids = _ids(*targets[0]) if targets else {"window_id": "0x0", "area_id": "0x0", "region_id": "0x0"}
    try:
        live_view.navigate(bpy.context, {"command": "view.navigate", **ids,
                                         "action": "zoom", "factor": 1.5})
    except StudioError as exc:
        assert exc.code == "context", (exc.code, str(exc))
    else:
        raise AssertionError("Background navigation must be rejected")
    assert _scene_evidence() == before, "Rejected navigation changed scene or selection"
    result = {"background": True, "regions_inspected": len(targets),
              "navigation_error": "context", "scene_preserved": True}
    print("RIG_STUDIO_LIVE_VIEW_SMOKE=" + json.dumps(result))
    return result


def live_navigation_probe():
    """Call only from Blender's interactive main thread after a fresh inspect."""
    if bpy.app.background:
        raise RuntimeError("Live navigation probe requires an interactive Blender window")
    targets = [(window, area, region) for window, area, region in _targets()
               if not area["lock_camera"] and area["lock_object"] is None
               and not any(item["show_sync_view"] for item in area["regions"])
               and not region["lock_rotation"]
               and region["view"]["perspective"] != "CAMERA"]
    assert targets, "No unlocked RegionView3D is available for live navigation"
    window, area, region = targets[0]
    ids = _ids(window, area, region)
    state = region["view"]
    before = _scene_evidence()
    commands = [
        {"action": "axis", "axis": "FRONT"},
        {"action": "orbit", "yaw_degrees": 12, "pitch_degrees": -7},
        {"action": "pan", "offset": [0.25, -0.125]},
        {"action": "zoom", "factor": 1.5},
    ]
    reports = []
    try:
        for fields in commands:
            reports.append(live_view.navigate(bpy.context, {"command": "view.navigate", **ids, **fields}))
    finally:
        live_view.navigate(bpy.context, {"command": "view.navigate", **ids,
                                         "action": "state", "state": state})
    assert _scene_evidence() == before, "Navigation changed scene or selection"
    restored = _targets()
    current = next(item[2]["view"] for item in restored if _ids(*item) == ids)
    assert current["perspective"] == state["perspective"]
    assert abs(current["distance"] - state["distance"]) < 1e-5
    result = {"background": False, "actions": len(reports), "target": ids,
              "scene_preserved": True, "state_restored": True}
    print("RIG_STUDIO_LIVE_VIEW_SMOKE=" + json.dumps(result))
    return result


if __name__ == "__main__":
    background_probe() if bpy.app.background else live_navigation_probe()

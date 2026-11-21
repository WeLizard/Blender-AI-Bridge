"""Native GUI acceptance: agent overlay layers appear in render_viewport snapshots (BAB-41).

Needs a real window (draw_view3d and the overlay draw handler). Run with an isolated profile:

  BLENDER_USER_CONFIG=<tmp>/config BLENDER_USER_SCRIPTS=<tmp>/scripts BAB_OUT=<tmp>/out \
  blender --disable-autoexec --no-window-focus -p 50 50 1000 700 --python tests/overlay_snapshot_native.py

Writes <BAB_OUT>/overlay_snapshot.json (checks) and the snapshot PNGs; exits Blender when done.
"""
import json
import os
import shutil
import sys
import traceback
from pathlib import Path

import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))
OUT = Path(os.environ.get("BAB_OUT") or Path(bpy.app.tempdir) / "bab_overlay_snapshot")
OUT.mkdir(parents=True, exist_ok=True)
REPORT = {"checks": {}, "shots": {}}


def scene_setup():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.ops.mesh.primitive_plane_add(size=4, location=(0, 0, 0))
    bpy.context.active_object.name = "Target"
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 1.0))
    bpy.context.active_object.name = "Occluder"
    cam = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam"))
    bpy.context.scene.collection.objects.link(cam)
    cam.location = (0, 0, 8)
    cam.rotation_euler = (0, 0, 0)
    bpy.context.scene.camera = cam


def shot(render, name, **kwargs):
    res = render.render_viewport(width=400, height=300, **kwargs)
    meta = json.loads(res["content"][0]["text"])
    keep = OUT / f"{name}.png"
    shutil.copyfile(meta["path"], keep)
    REPORT["shots"][name] = {k: v for k, v in meta.items() if k not in {"path"}}
    from blender_ai_bridge.tools import vision
    return vision._load_pixels(keep), meta


def green(px):
    return (px[..., 1] > 0.8) & (px[..., 0] < 0.3) & (px[..., 2] < 0.3)


def red(px):
    return (px[..., 0] > 0.8) & (px[..., 1] < 0.3) & (px[..., 2] < 0.3)


def run():
    checks = REPORT["checks"]
    try:
        win = bpy.context.window_manager.windows[0]
        area = next(a for a in win.screen.areas if a.type == "VIEW_3D")
        region = next(r for r in area.regions if r.type == "WINDOW")
        with bpy.context.temp_override(window=win, area=area, region=region):
            scene_setup()
            from blender_ai_bridge.tools import agent_desk, render
            agent_desk.overlay_draw(layer="paint", object="Target", faces=[0], face_color=[0, 1, 0, 1], lift=0.01)

            px, meta = shot(render, "camera_overlay", view="camera")
            g = green(px)
            h, w = g.shape
            checks["camera_overlay_applied"] = bool(meta.get("overlay", {}).get("applied"))
            checks["camera_overlay_depth"] = bool(meta.get("overlay", {}).get("depth"))
            checks["camera_face_visible_on_plane"] = bool(g[h // 2, w // 2 + 70])
            checks["camera_face_hidden_behind_cube"] = not bool(g[h // 2, w // 2])

            px, meta = shot(render, "camera_clean", view="camera", overlays=False)
            checks["overlays_false_clean"] = "overlay" not in meta and int(green(px).sum()) == 0
            # Blender's own outline/wire must not cut gaps into the layer: whole plane minus the cube is green
            plane = (px[..., 0] > 0.5) & (px[..., 0] < 0.72)
            plane[h // 2 - 50:h // 2 + 50, w // 2 - 50:w // 2 + 50] = False
            covered = float((g & plane).sum()) / max(1, int(plane.sum()))
            REPORT["camera_plane_coverage"] = covered
            checks["camera_no_edge_gaps"] = covered > 0.995

            # Edit Mode with the edit wire on: still no gaps
            target = bpy.data.objects["Target"]
            bpy.context.view_layer.objects.active = target
            bpy.ops.object.select_all(action="DESELECT")
            target.select_set(True)
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            px, meta = shot(render, "camera_editmode", view="camera")
            covered = float((green(px) & plane).sum()) / max(1, int(plane.sum()))
            REPORT["editmode_plane_coverage"] = covered
            checks["editmode_no_edge_gaps"] = covered > 0.995
            checks["overlays_restored"] = area.spaces.active.overlay.show_overlays is True
            bpy.ops.object.mode_set(mode="OBJECT")

            # off-camera current view: edges of the cube from an angle, plus a label
            space = area.spaces.active
            r3d = space.region_3d
            r3d.view_perspective = "PERSP"
            from mathutils import Euler, Vector
            r3d.view_rotation = Euler((1.0, 0.0, 0.7)).to_quaternion()
            r3d.view_location = Vector((0, 0, 0.5))
            r3d.view_distance = 7.0
            bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)
            agent_desk.overlay_draw(layer="edges", object="Occluder", edges=list(range(12)),
                                    color=[1, 0, 0, 1], width=3, lift=0.0,
                                    labels=[{"at": [0.5, 0.5, 1.5], "text": "corner"}])
            px, meta = shot(render, "current_overlay", view="current")
            checks["current_overlay_applied"] = bool(meta.get("overlay", {}).get("applied"))
            checks["current_edges_drawn"] = int(red(px).sum()) > 150
            checks["current_still_has_face_layer"] = int(green(px).sum()) > 500
            REPORT["current_red_pixels"] = int(red(px).sum())

            # same view through Blender's own screen grab, for an alignment comparison by eye
            from blender_ai_bridge.tools import viewport
            frame = viewport.viewport_frame(max_width=960)
            REPORT["viewport_frame"] = str(frame)[:300]

            # preset view = final render through a temporary camera
            px, meta = shot(render, "front_overlay", view="three_quarter", frame_objects=["Target", "Occluder"])
            checks["preset_overlay_applied"] = bool(meta.get("overlay", {}).get("applied"))
            checks["preset_face_visible"] = int(green(px).sum()) > 500

            agent_desk.overlay_clear()
            px, meta = shot(render, "camera_no_layers", view="camera")
            checks["no_layers_no_overlay_meta"] = "overlay" not in meta
    except Exception:
        REPORT["error"] = traceback.format_exc()
    REPORT["ok"] = bool(REPORT["checks"]) and all(REPORT["checks"].values()) and "error" not in REPORT
    (OUT / "overlay_snapshot.json").write_text(json.dumps(REPORT, indent=1, default=str), encoding="utf-8")
    bpy.ops.wm.quit_blender()


bpy.app.timers.register(run, first_interval=2.0)

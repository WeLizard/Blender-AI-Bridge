"""Headless acceptance for the token-free presence record (bridge_presence_brief).

Run: BLENDER_AI_BRIDGE_DISCOVERY_DIR=<tmp> BLENDER_USER_CONFIG=<tmp> \
     blender -b --disable-autoexec --python-exit-code 1 --python tests/presence_blender.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))

DISCOVERY = Path(os.environ["BLENDER_AI_BRIDGE_DISCOVERY_DIR"])


def presence_path():
    return DISCOVERY / f"{os.getpid()}.presence.json"


def read():
    return json.loads(presence_path().read_text(encoding="utf-8"))


def settle(presence):
    presence.request_update()
    time.sleep(1.05)
    presence.tick()


def main():
    from blender_ai_bridge import presence, revision_context

    checks = {}
    DISCOVERY.mkdir(parents=True, exist_ok=True)
    dead = DISCOVERY / "999999.presence.json"
    dead.write_text("{}", encoding="utf-8")

    revision_context.initialize("presence-test-epoch")
    presence.register()
    checks["timer_registered"] = bpy.app.timers.is_registered(presence.tick)
    checks["dead_pid_removed"] = not dead.exists()

    bpy.ops.mesh.primitive_cube_add()
    cube = bpy.context.active_object
    cube.name = "PresenceCube"
    # presence must never fingerprint the scene itself (it runs after every depsgraph event)
    calls = []
    real_fp = revision_context.TRACKER.fingerprint
    revision_context.TRACKER.fingerprint = lambda scene: calls.append(1) or real_fp(scene)
    settle(presence)
    checks["no_revision_before_observe"] = read()["scene_revision"] is None
    observed = revision_context.observe()["revision"]
    calls.clear()
    settle(presence)
    data = read()
    checks["presence_does_not_fingerprint"] = calls == []
    checks["no_token"] = "token" not in data
    checks["pid_port_fields"] = data["pid"] == os.getpid() and "port" in data
    checks["mode_object"] = data["mode"] == "OBJECT"
    checks["active_object"] = data["active_object"] == {"name": "PresenceCube", "type": "MESH"}
    checks["selected"] = data["selected"] == ["PresenceCube"] and data["selected_count"] == 1
    checks["scene_frame"] = data["scene"] == bpy.context.scene.name and data["frame"] == bpy.context.scene.frame_current
    checks["revision_is_last_observed"] = data["scene_revision"] == observed and data["scene_changed_since_revision"] is False
    checks["lease_free"] = data["lease"] is None or data["lease"].get("state") == "free"
    checks["running_jobs_shape"] = set(data["running_jobs"]) == {"render", "comfy"}
    checks["dirty_images_empty"] = data["dirty_images"] == []

    bpy.ops.mesh.primitive_uv_sphere_add()
    sphere = bpy.context.active_object
    sphere.name = "PresenceSphere"
    cube.select_set(True)
    settle(presence)
    data = read()
    checks["selection_updated"] = data["selected_count"] == 2 and set(data["selected"]) == {"PresenceCube", "PresenceSphere"}

    sphere.select_set(False)
    bpy.context.view_layer.objects.active = cube
    bpy.ops.object.mode_set(mode="EDIT")
    settle(presence)
    data = read()
    checks["mode_edit"] = data["mode"] == "EDIT_MESH"
    checks["edited_objects"] = data["edited_objects"] == ["PresenceCube"]
    bpy.ops.object.mode_set(mode="OBJECT")

    target = Path(tempfile.mkdtemp(prefix="presence-save-")) / "presence_test.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(target))
    settle(presence)
    data = read()
    checks["blend_path"] = data["blend_path"] == str(target)
    checks["blend_file"] = data["blend_file"] == "presence_test.blend"
    checks["dirty_false_after_save"] = data["dirty"] is False

    cube.location.x += 1.0
    revision_context.notify()  # the server installs this as a depsgraph_update_post handler
    settle(presence)
    # Background Blender never maintains bpy.data.is_dirty (probed: add/rename/mesh edit all leave it False);
    # the GUI session is authoritative for this field, so headless can only assert platform equality.
    checks["dirty_matches_platform"] = read()["dirty"] == bool(bpy.data.is_dirty)
    checks["changed_flag_after_edit"] = read()["scene_changed_since_revision"] is True
    checks["still_no_fingerprint"] = calls == []

    stamp = presence_path().stat().st_mtime_ns
    presence.request_update()
    presence.tick()
    presence.request_update()
    presence.tick()
    checks["coalesced_within_second"] = presence_path().stat().st_mtime_ns == stamp

    image = bpy.data.images.new("PresenceDirty", 8, 8)
    image.pixels = [0.25] * (8 * 8 * 4)
    settle(presence)
    checks["dirty_images_listed"] = "PresenceDirty" in read()["dirty_images"]

    presence.unregister()
    checks["removed_on_unregister"] = not presence_path().exists()
    checks["timer_unregistered"] = not bpy.app.timers.is_registered(presence.tick)

    print("PRESENCE_CHECKS " + json.dumps(checks, sort_keys=True))
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        print("PRESENCE_FAIL " + json.dumps(failed))
        sys.exit(1)
    print("PRESENCE_OK")


main()
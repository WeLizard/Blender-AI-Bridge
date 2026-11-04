"""Isolated synthetic RS2 command smoke; launch in background factory Blender."""
import argparse
import copy
import importlib.util
import json
from pathlib import Path
import sys

import bpy
from mathutils import Vector


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    root = args.addon_root.resolve()
    spec = importlib.util.spec_from_file_location("rs_landmark_smoke", root / "__init__.py",
                                                 submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
    scene = bpy.data.scenes.new("RS2 isolated synthetic smoke")
    bpy.context.window.scene = scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.01
    mesh = bpy.data.meshes.new("Synthetic body mesh")
    mesh.from_pydata([(x, y, z) for x in (-10, 10) for y in (-10, 10) for z in (0, 100)], [], [])
    body = bpy.data.objects.new("Synthetic body", mesh)
    scene.collection.objects.link(body)
    body.location = (5, -7, 11)
    body.rotation_euler = (0.3, -0.2, 0.7)
    body.scale = (2, 3, 4)
    bpy.context.view_layer.update()
    body.select_set(True)
    bpy.context.view_layer.objects.active = body

    def run(command):
        response = addon.execute(command)
        assert response["ok"], response
        return response["result"]

    character_id = run({"command": "profile.create", "name": "RS2 synthetic"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": character_id})

    def command(op, **values):
        latest = read()
        return dict(command=op, character_id=character_id,
                    expected_revision=latest["profile"]["revision"], expected_scene_token=latest["scene_token"],
                    **values)

    def reject(cmd, code):
        before = scene.rig_studio_profiles
        response = addon.execute(cmd)
        assert not response["ok"] and response["error"]["code"] == code, response
        assert scene.rig_studio_profiles == before

    registered = run(command("model.register", roles=[{"name": body.name, "role": "body"}]))
    fingerprint = registered["model"]["source"]["fingerprint"]
    model_module = sys.modules[spec.name + ".rig_studio.model"]
    geometry_before = model_module._mesh_hashes(body)
    object_count = len(bpy.data.objects)
    legacy = {"legacy" + str(version): {"id": "legacy" + str(version), "type": "joint_point",
        "version": version, "position": [8, 9, 10], "metadata": {"untouched": True}} for version in (1, 9)}
    run(command("profile.update", patch={"landmarks": legacy}))
    local = Vector((1.25, -2.5, 30))
    world = list(body.matrix_world @ local)
    missing_token = command("landmark.add", name="No token", position=world)
    del missing_token["expected_scene_token"]
    reject(missing_token, "stale_session")
    stale = command("landmark.add", name="Stale", position=world)
    added = run(command("landmark.add", name="Elbow", position=world))["profile"]
    point_id = next(key for key in added["landmarks"] if key not in legacy)
    assert added["landmarks"][point_id]["space"] == "rig_studio.landmark_space.v1"
    assert {key: added["landmarks"][key] for key in legacy} == legacy
    stored = Vector(added["landmarks"][point_id]["position"])
    assert (stored - local).length < 1e-5, (stored, local)
    frozen = copy.deepcopy(added["settings"]["landmark_space"])
    assert frozen["units"] == "blender_units" and frozen["source_fingerprint"] == fingerprint
    reject(stale, "stale_session")
    inspected = run({"command": "landmark.inspect", "character_id": character_id})
    assert inspected["compatible"] and len(inspected["points"]) == 1
    assert (Vector(inspected["points"][0]["world_position"]) - Vector(world)).length < 1e-5
    next_local = Vector((4, 5, 20))
    moved = run(command("landmark.move", landmark_id=point_id,
                        position=list(body.matrix_world @ next_local)))["profile"]
    assert (Vector(moved["landmarks"][point_id]["position"]) - next_local).length < 1e-5
    run(command("landmark.lock", landmark_id=point_id, locked=True))
    reject(command("landmark.move", landmark_id=point_id, position=world), "landmark_locked")
    reject(command("landmark.remove", landmark_id=point_id), "landmark_locked")
    patched = copy.deepcopy(read()["profile"]["landmarks"])
    patched[point_id].update(locked=False, position=[0, 0, 0])
    reject(command("profile.update", patch={"landmarks": patched}), "landmark_locked")
    run(command("landmark.lock", landmark_id=point_id, locked=False))
    run(command("profile.update", patch={"modules": {"arm": {
        "id": "arm", "type": "arm", "version": 1, "landmark_ids": [point_id]}}}))
    reject(command("landmark.remove", landmark_id=point_id), "dangling_ref")
    run(command("profile.update", patch={"modules": {}}))
    temporary = run(command("landmark.add", name="Temporary", position=world))["profile"]
    temporary_id = next(key for key in temporary["landmarks"] if key != point_id and key not in legacy)
    run(command("landmark.remove", landmark_id=temporary_id))
    assert len(bpy.data.objects) == object_count
    assert model_module._mesh_hashes(body) == geometry_before
    assert read()["profile"]["settings"]["model"]["source"]["fingerprint"] == fingerprint
    current = read()["profile"]
    changed_rows = copy.deepcopy(current["landmarks"])
    changed_rows[point_id]["position"] = [1, 2, 3]
    for cmd in (command("profile.update", patch={"landmarks": changed_rows}),
                command("profile.import", profile_json=json.dumps(current)), command("profile.restore")):
        del cmd["expected_scene_token"]
        reject(cmd, "stale_session")
    aba = command("profile.update", patch={"landmarks": changed_rows})
    adapter_module = sys.modules[spec.name + ".rig_studio.adapter"]
    adapter_module.invalidate_scene_sessions()
    reject(aba, "stale_session")
    # All landmark edits have left geometry/transform/source evidence untouched.
    body.data.vertices[0].co.z += 1
    body.data.update()
    reject(command("landmark.move", landmark_id=point_id, position=world), "stale_source")
    stale_view = run({"command": "landmark.inspect", "character_id": character_id})
    assert not stale_view["compatible"] and not stale_view["points"]
    refreshed = run(command("model.refresh"))["profile"]
    assert refreshed["settings"]["model"]["source"]["fingerprint"] != fingerprint
    assert refreshed["settings"]["landmark_space"] == frozen
    reject(command("landmark.move", landmark_id=point_id, position=world), "stale_landmarks")
    stale_view = run({"command": "landmark.inspect", "character_id": character_id})
    assert not stale_view["compatible"] and not stale_view["points"]
    reject(command("profile.import", profile_json=json.dumps(refreshed)), "stale_landmarks")
    reject(command("profile.restore"), "stale_source")
    print("RS_LANDMARK_RESULT " + json.dumps({"ok": True, "blender": bpy.app.version_string,
        "anchor_scaled": list(body.scale), "unit_scale_m": scene.unit_settings.scale_length,
        "source_unchanged_by_landmarks": True, "points": 1, "stale_points_hidden": True,
        "frozen_space_preserved": True, "revision": refreshed["revision"]}))


if __name__ == "__main__":
    main()

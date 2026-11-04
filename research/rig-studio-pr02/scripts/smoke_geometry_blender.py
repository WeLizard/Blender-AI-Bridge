"""Native isolated geometry suggestion smoke for Blender/Mixar factory startup."""
import argparse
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
    spec = importlib.util.spec_from_file_location(
        "rs_geometry_smoke", root / "__init__.py",
        submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
    scene = bpy.data.scenes.new("Rig Studio geometry smoke")
    bpy.context.window.scene = scene
    mesh = bpy.data.meshes.new("Synthetic closed body")
    mesh.from_pydata(
        [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
         (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)],
        [],
        [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4),
         (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
    body = bpy.data.objects.new("Body", mesh)
    scene.collection.objects.link(body)
    body.location = (3, 4, 5)
    body.scale = (2, 1, 3)
    bpy.context.view_layer.objects.active = body
    body.select_set(True)
    bpy.context.view_layer.update()

    def run(command):
        response = addon.execute(command)
        assert response["ok"], response
        return response["result"]

    character_id = run({"command": "profile.create", "name": "Geometry smoke"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": character_id})

    def command(name, **payload):
        current = read()
        return dict(command=name, character_id=character_id,
                    expected_revision=current["profile"]["revision"],
                    expected_scene_token=current["scene_token"], **payload)

    model = sys.modules[spec.name + ".rig_studio.model"]
    geometry_before = model._mesh_hashes(body)
    transform_before = body.matrix_basis.copy()
    registered = run(command("model.register", roles=[{"name": body.name, "role": "body"}]))
    assert registered["model"]["version"] == 2
    fingerprint = read()["profile"]["settings"]["model"]["source"]["fingerprint"]
    object_uuid = body[model.UUID_TAG]
    working = model.working_uuid_map({object_uuid}, character_id)[object_uuid]
    assert working is not body and working.data is not body.data
    assert body.hide_get() and not working.hide_get()
    working_before = model._mesh_hashes(working)
    revision = read()["profile"]["revision"]

    def suggest(method, query, role):
        return run(command("landmark.suggest_geometry",
                           expected_source_fingerprint=fingerprint,
                           role=role,
                           selection={"object_uuid": object_uuid,
                                      "polygon_indices": list(range(6))},
                           method=method, query=query))

    section = suggest("section_centroid",
                      {"origin_world": [3, 4, 5], "normal_world": [0, 0, 1]},
                      "elbow.L")
    assert section["status"] == "suggested", section
    assert section["diagnostics"]["section_closed"], section
    assert (Vector(section["world_position"]) - Vector((3, 4, 5))).length < 1e-6
    assert not section["saved"] and read()["profile"]["revision"] == revision
    assert not read()["profile"]["landmarks"]
    ray = suggest("ray_midpoint",
                  {"start_world": [0, 4, 5], "end_world": [6, 4, 5]},
                  "wrist.L")
    assert ray["status"] == "suggested", ray
    assert ray["diagnostics"]["surface_enclosure"] == "verified", ray
    assert (Vector(ray["world_position"]) - Vector((3, 4, 5))).length < 1e-6
    assert not ray["saved"] and read()["profile"]["revision"] == revision
    accepted = run(section["accept_command"])["profile"]
    assert accepted["revision"] == revision + 1
    assert len(accepted["landmarks"]) == 1
    replay = addon.execute(ray["accept_command"])
    assert not replay["ok"] and replay["error"]["code"] in {
        "stale_revision", "stale_session"}, replay
    assert model._mesh_hashes(body) == geometry_before
    assert body.matrix_basis == transform_before
    assert model._mesh_hashes(working) == working_before
    assert set(scene.objects) == {body, working}
    print("RS_GEOMETRY_RESULT " + json.dumps({
        "ok": True, "host": bpy.app.version_string,
        "section": section["world_position"], "ray": ray["world_position"],
        "source_unchanged": True, "explicit_accept": True,
        "separate_working_copy": True,
        "stale_replay_rejected": True}))


if __name__ == "__main__":
    main()

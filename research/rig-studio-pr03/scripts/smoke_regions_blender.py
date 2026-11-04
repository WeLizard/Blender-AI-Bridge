"""Native agent API smoke for accepted ring stations and directed intervals."""
import argparse
import importlib
import importlib.util
import json
from pathlib import Path
import sys

import bpy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", type=Path)
    parser.add_argument("--module")
    parser.add_argument("--outdir", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if bool(args.addon_root) == bool(args.module):
        parser.error("Choose --addon-root or --module")
    if args.addon_root:
        root = args.addon_root.resolve()
        spec = importlib.util.spec_from_file_location("rs_region_smoke", root / "__init__.py",
                                                      submodule_search_locations=[str(root)])
        addon = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = addon
        spec.loader.exec_module(addon)
        addon.register()
    else:
        addon = importlib.import_module(args.module)
    output = args.output or (args.outdir / "regions.blend" if args.outdir else None)
    if output is None:
        parser.error("Pass --output or --outdir")
    scene = bpy.data.scenes.new("Ring semantics smoke")
    bpy.context.window.scene = scene
    square = [(-1, -1), (1, -1), (1, 1), (-1, 1)]
    vertices = [(x, y, z) for z in (0, 1, 2) for x, y in square]
    faces = [(3, 2, 1, 0), (8, 9, 10, 11)]
    for band in range(2):
        for side in range(4):
            adjacent = (side + 1) % 4
            faces.append((band * 4 + side, band * 4 + adjacent,
                          (band + 1) * 4 + adjacent, (band + 1) * 4 + side))
    mesh = bpy.data.meshes.new("Three-level body")
    mesh.from_pydata(vertices, [], faces)
    body = bpy.data.objects.new("Body", mesh)
    scene.collection.objects.link(body)
    existing_group = body.vertex_groups.new(name="ExistingWeights")
    existing_group.add([0, 1], 0.35, "REPLACE")

    def weights(obj):
        result = []
        for group in obj.vertex_groups:
            values = []
            for index in range(len(obj.data.vertices)):
                try:
                    values.append(group.weight(index))
                except RuntimeError:
                    values.append(None)
            result.append((group.name, values))
        return result

    bpy.context.view_layer.objects.active = body
    body.select_set(True)
    bpy.context.view_layer.update()

    def run(command):
        result = addon.execute(command)
        assert result["ok"], result
        return result["result"]

    character_id = run({"command": "profile.create", "name": "Ring semantics"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": character_id})

    def command(op, **fields):
        current = read()
        return dict(command=op, character_id=character_id,
                    expected_revision=current["profile"]["revision"],
                    expected_scene_token=current["scene_token"], **fields)

    model = importlib.import_module(addon.__name__ + ".rig_studio.model")
    original_hash = model._mesh_hashes(body)
    original_weights = weights(body)
    registered = run(command("model.register", roles=[{"name": body.name, "role": "body"}]))
    assert registered["model"]["version"] == 2
    object_uuid = body[model.UUID_TAG]
    working = model.working_uuid_map({object_uuid}, character_id)[object_uuid]
    working_hash = model._mesh_hashes(working)
    working_weights = weights(working)
    source_fingerprint = read()["profile"]["settings"]["model"]["source"]["fingerprint"]

    guides = []
    for selected in ([2, 3, 4, 5], [6, 7, 8, 9]):
        preview = run(command("region.preview_ring",
                              expected_source_fingerprint=source_fingerprint,
                              selection={"object_uuid": object_uuid,
                                         "polygon_indices": selected}))
        assert preview["status"] == "suggested", preview
        before = set(read()["profile"]["regions"])
        saved = run(preview["accept_command"])["profile"]
        new = set(saved["regions"]) - before
        assert len(new) == 1
        guides.append(new.pop())

    stations = []
    for guide_id, name in zip(guides, ("Плечо", "Локоть")):
        observed = run({"command": "region.inspect", "character_id": character_id})
        guide = next(row for row in observed["guides"] if row["id"] == guide_id)
        saved = run(command("region.assign_station", guide_id=guide_id,
                            expected_source_fingerprint=source_fingerprint,
                            expected_guide_fingerprint=guide["fingerprint"],
                            station_id=None, name=name, semantic_role=name.lower()))["profile"]
        stations.append(next(key for key, row in saved["regions"].items()
                             if row.get("type") == "ring_station" and row["region_ids"] == [guide_id]))

    preview = run(command("region.preview_interval", expected_source_fingerprint=source_fingerprint,
                          from_station_id=stations[1], to_station_id=stations[0],
                          name="Локоть к плечу"))
    assert preview["distance_world"] > 0
    saved = run(preview["accept_command"])["profile"]
    interval = next(row for row in saved["regions"].values() if row.get("type") == "ring_interval")
    assert interval["region_ids"] == [stations[1], stations[0]]
    replay = addon.execute(preview["accept_command"])
    assert not replay["ok"] and replay["error"]["code"] in {"stale_revision", "stale_session"}, replay
    assert model._mesh_hashes(body) == original_hash
    assert model._mesh_hashes(working) == working_hash
    assert weights(body) == original_weights and weights(working) == working_weights
    assert not body.modifiers and not working.modifiers
    pending = run(command("region.preview_interval", expected_source_fingerprint=source_fingerprint,
                          from_station_id=stations[0], to_station_id=stations[1],
                          name="Плечо к локтю"))
    before_distance = run({"command": "region.inspect", "character_id": character_id})["intervals"][0]["distance_world"]
    run(command("model.set_height", target_height_m=3.0))
    after_distance = run({"command": "region.inspect", "character_id": character_id})["intervals"][0]["distance_world"]
    assert abs(after_distance / before_distance - 1.5) < 1e-6
    stale = addon.execute(pending["accept_command"])
    assert not stale["ok"] and stale["error"]["code"] in {"stale_revision", "stale_session"}, stale
    assert model._mesh_hashes(body) == original_hash
    assert weights(body) == original_weights
    output.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(output), check_existing=False)
    bpy.ops.wm.open_mainfile(filepath=str(output))
    observed = run({"command": "region.inspect", "character_id": character_id})
    assert len(observed["stations"]) == 2 and len(observed["intervals"]) == 1
    assert observed["intervals"][0]["from_station_id"] == stations[1]
    print("RS_REGION_RESULT " + json.dumps({"ok": True, "host": bpy.app.version_string,
        "stations": len(observed["stations"]), "intervals": len(observed["intervals"]),
        "save_reopen": True, "height_scaled": True, "source_unchanged": True,
        "existing_weights_preserved": True, "interval_weights_assigned": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()

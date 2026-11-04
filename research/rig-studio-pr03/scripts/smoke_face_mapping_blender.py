"""RS5-A guarded mapping smoke; authoring geometry and evaluation remain read-only."""
import argparse
import copy
import importlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import bpy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    args.output.mkdir(parents=True, exist_ok=True)
    root = args.addon_root.resolve()
    spec = importlib.util.spec_from_file_location("rs_face_smoke", root / "__init__.py",
                                                submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
    core = importlib.import_module(addon.__name__ + ".core")
    inventory = importlib.import_module(addon.__name__ + ".face_inventory")
    adapter = importlib.import_module(addon.__name__ + ".adapter")
    ui = importlib.import_module(addon.__name__ + ".ui")
    scene = bpy.data.scenes.new("RS face mapping smoke")
    bpy.context.window.scene = scene
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, .5))
    body = bpy.context.object
    body.name = "Artist Face"
    basis = body.shape_key_add(name="Neutral")
    blink = body.shape_key_add(name="Artist Blink")
    blink.data[0].co.z += .05
    blink.value = .2
    blink.keyframe_insert(data_path="value", frame=1)
    blink.value = .8
    blink.keyframe_insert(data_path="value", frame=9)
    blink.value = .3
    mask = body.vertex_groups.new(name="Face mask")
    mask.add(list(range(len(body.data.vertices))), 1., "REPLACE")
    blink.vertex_group = mask.name
    body.shape_key_add(name="NONE")  # Names matching UI sentinels must remain selectable.
    other = body.copy()
    other.data = body.data.copy()
    scene.collection.objects.link(other)
    other.name = "Artist Ears"
    other.data.shape_keys.key_blocks[1].name = "Artist Ear"
    other.location.x = 2
    other.select_set(True)
    bpy.context.view_layer.update()

    def run(command):
        response = addon.execute(command)
        assert response["ok"], response
        return response["result"]

    cid = run({"command": "profile.create", "name": "Facial channels"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": cid})

    def cmd(op, **extra):
        state = read()
        return {"command": op, "character_id": cid,
                "expected_revision": state["profile"]["revision"],
                "expected_scene_token": state["scene_token"], **extra}

    run(cmd("model.register", roles=[{"name": body.name, "role": "body"},
                                    {"name": other.name, "role": "other"}]))
    settings = copy.deepcopy(read()["profile"]["settings"])
    settings["unrelated"] = {"preserve": [3, 4, 5]}
    run(cmd("profile.update", patch={"settings": settings}))
    source = read()["profile"]["settings"]["model"]["source"]
    mapping = {"schema_version": 1, "vocabulary": "arkit52_v1", "channels": {
        "eyeBlinkLeft": [{"source_uuid": body["rig_studio_source_uuid"], "shape_key_name": blink.name}],
        "custom:rig_studio:ear_left": [{"source_uuid": other["rig_studio_source_uuid"],
                                       "shape_key_name": "Artist Ear"}]}}

    def preview(value=None):
        return run(cmd("face.mapping.preview", mapping=value or mapping))

    def apply_command():
        plan = preview()
        return cmd("face.mapping.apply", mapping=mapping,
                   expected_plan_fingerprint=plan["plan_fingerprint"])

    source_before = inventory.collect(source)
    ids_before = {kind: set(getattr(bpy.data, kind)) for kind in
                  ("objects", "meshes", "shape_keys", "actions", "collections")}
    selection = set(bpy.context.selected_objects)
    active = bpy.context.view_layer.objects.active
    frame = scene.frame_current
    key_values = [key.value for obj in (body, other) for key in obj.data.shape_keys.key_blocks]
    store_before = scene.rig_studio_profiles
    report = run({"command": "face.inspect", "character_id": cid})
    assert not report["mapping_present"] and not report["mapping_valid"]
    plan = preview()
    assert plan["ready_for_apply"] and not plan["unsupported"], plan
    assert "sources" not in plan["source_evidence"]
    assert inventory.collect(source) == source_before
    assert scene.rig_studio_profiles == store_before

    bad = copy.deepcopy(mapping)
    bad["channels"]["jawOpen"] = bad["channels"]["eyeBlinkLeft"]
    assert addon.execute(cmd("face.mapping.preview", mapping=bad))["error"]["code"] == "face_target_duplicate"
    bad = copy.deepcopy(mapping)
    bad["channels"]["eyeBlinkLeft"][0]["shape_key_name"] = basis.name
    assert addon.execute(cmd("face.mapping.preview", mapping=bad))["error"]["code"] == "face_basis"
    stale = apply_command()
    before = blink.data[0].co.copy()
    blink.data[0].co.x += .2
    assert addon.execute(stale)["error"]["code"] == "stale_plan"
    blink.data[0].co = before
    stale = apply_command()
    mask.add([0], 0., "REPLACE")
    assert addon.execute(stale)["error"]["code"] == "stale_plan"
    mask.add([0], 1., "REPLACE")
    stale = apply_command()
    adapter.invalidate_scene_sessions()
    assert addon.execute(stale)["error"]["code"] == "stale_session"
    assert scene.rig_studio_profiles == store_before

    # Failure after store assignment rolls back the profile and opaque token.
    command = apply_command()
    original_write = adapter._record_scene_write
    try:
        adapter._record_scene_write = lambda *_: (_ for _ in ()).throw(RuntimeError("injected face write failure"))
        assert addon.execute(command)["error"]["code"] == "host_error"
    finally:
        adapter._record_scene_write = original_write
    assert scene.rig_studio_profiles == store_before
    result = run(command)
    assert result["profile"]["settings"]["unrelated"] == {"preserve": [3, 4, 5]}
    assert result["face"]["mapping_valid"]
    assert len(result["face"]["unmapped_channels"]) == 51
    assert inventory.collect(source) == source_before
    assert ids_before == {kind: set(getattr(bpy.data, kind)) for kind in ids_before}
    assert selection == set(bpy.context.selected_objects)
    assert active == bpy.context.view_layer.objects.active and frame == scene.frame_current
    assert key_values == [key.value for obj in (body, other) for key in obj.data.shape_keys.key_blocks]
    assert not result["face"]["facial_rig_generated"] and not result["face"]["deformation_verified"]

    # Real UI enum callbacks include literal NONE as an authored shape-key name.
    fake_operator = type("FaceEnum", (), {})()
    fake_operator.inventory_json = core.dumps(result["face"])
    fake_operator.source_uuid = body["rig_studio_source_uuid"]
    entries = ui._face_keys(fake_operator, bpy.context)
    assert any(row[1] == "NONE" and row[0] != "NONE" for row in entries)
    assert not any(row[1] == basis.name for row in entries)
    assert bpy.types.RIGSTUDIO_PT_face.is_registered
    scene.rig_studio_active_id = cid
    ui._remember_face(bpy.context, result["face"])
    fake_panel = SimpleNamespace(layout=SimpleNamespace(label=lambda **_: None,
                                                       operator=lambda *_args, **_kwargs: SimpleNamespace()))
    original_collect = inventory.collect
    try:
        inventory.collect = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Panel redraw performed full scan"))
        ui.RIGSTUDIO_PT_face.draw(fake_panel, bpy.context)
    finally:
        inventory.collect = original_collect

    old_name = blink.name
    blink.name = "Renamed Blink"
    invalid = run({"command": "face.inspect", "character_id": cid})
    assert not invalid["mapping_valid"] and invalid["conflicts"][0]["code"] == "face_key_missing"
    blink.name = old_name
    assert run({"command": "face.inspect", "character_id": cid})["mapping_valid"]

    artifact = args.output / "face-mapping-roundtrip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(artifact))
    bpy.ops.wm.open_mainfile(filepath=str(artifact), load_ui=False, use_scripts=True)
    loaded = run({"command": "face.inspect", "character_id": cid})
    assert loaded["mapping_valid"], loaded
    assert loaded["mapping"] == mapping

    # Animated source transforms and Key drivers are explicitly unsupported for
    # apply. Their evaluated state must not masquerade as an authoring edit.
    scene = bpy.context.scene
    body = bpy.data.objects["Artist Face"]
    blink = body.data.shape_keys.key_blocks["Artist Blink"]
    body.location.x = 0
    body.keyframe_insert(data_path="location", frame=1)
    body.location.x = 2
    body.keyframe_insert(data_path="location", frame=10)
    driven = blink.driver_add("mute")
    driven.driver.expression = "frame > 5"
    scene.frame_set(1)
    at_first = inventory.collect(source)
    first_plan = preview()
    assert first_plan["unsupported"] and not first_plan["ready_for_apply"]
    dynamic_store = scene.rig_studio_profiles
    response = addon.execute(cmd("face.mapping.apply", mapping=mapping,
                                expected_plan_fingerprint=first_plan["plan_fingerprint"]))
    assert response["error"]["code"] == "face_unsupported", response
    scene.frame_set(10)
    at_last = inventory.collect(source)
    last_plan = preview()
    assert at_first["source_evidence"]["fingerprint"] == at_last["source_evidence"]["fingerprint"]
    assert at_first["evaluation"]["fingerprint"] != at_last["evaluation"]["fingerprint"]
    assert first_plan["plan_fingerprint"] == last_plan["plan_fingerprint"]
    response = addon.execute(cmd("face.mapping.apply", mapping=mapping,
                                expected_plan_fingerprint=last_plan["plan_fingerprint"]))
    assert response["error"]["code"] == "face_unsupported", response
    assert scene.rig_studio_profiles == dynamic_store
    result = {"ok": True, "host": bpy.app.version_string, "mapped_channels": loaded["mapped_channel_count"],
              "unmapped_arkit_channels": len(loaded["unmapped_channels"]),
              "source_and_evaluation_unchanged": True, "no_ids_allocated": True,
              "basis_and_duplicate_rejected": True, "stale_plan_and_session_rejected": True,
              "commit_rollback": True, "loaded_mapping_revalidated": True,
              "ui_registered_and_selection_callbacks": True,
              "panel_redraw_has_no_inventory_scan": True, "referenced_mask_stale_guard": True,
              "animated_frame_and_key_driver_explicitly_unsupported": True,
              "evaluated_frame_does_not_change_structural_fingerprint": True,
              "facial_rig_generated": False, "deformation_verified": False, "export_verified": False}
    (args.output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print("RS_FACE_MAPPING_RESULT " + json.dumps(result))


if __name__ == "__main__":
    main()

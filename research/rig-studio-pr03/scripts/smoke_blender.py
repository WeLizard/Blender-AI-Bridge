"""Serial host smoke: blender -b --factory-startup --python-exit-code 1 -P ... -- args."""
import argparse
import importlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import bpy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--addon-root", type=Path, help="Unpacked extension root containing manifest and __init__.py")
    parser.add_argument("--module", help="Alternatively import a genuinely installed extension module")
    parser.add_argument("--outdir", type=Path, required=True)
    parser.add_argument("--rigify-module", default=None)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    if bool(args.addon_root) == bool(args.module):
        parser.error("Choose --addon-root or --module")
    if args.module:
        extension = importlib.import_module(args.module)
    else:
        root = args.addon_root.resolve()
        assert (root / "blender_manifest.toml").is_file(), "Missing extension manifest"
        spec = importlib.util.spec_from_file_location("rs1_smoke_extension", root / "__init__.py",
                                                     submodule_search_locations=[str(root)])
        extension = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = extension
        spec.loader.exec_module(extension)
    package = importlib.import_module(extension.__name__ + ".rig_studio")
    core = importlib.import_module(package.__name__ + ".core")
    extension.register()
    extension.register()
    extension.unregister()
    extension.unregister()
    extension.register()
    adapter = importlib.import_module(package.__name__ + ".adapter")
    ui = importlib.import_module(package.__name__ + ".ui")
    assert "UNDO" in ui.RIGSTUDIO_OT_command.bl_options
    assert "UNDO" in ui.RIGSTUDIO_OT_create.bl_options
    assert "UNDO" in ui.RIGSTUDIO_OT_action.bl_options

    def run(command):
        response = extension.execute(command)
        assert response["ok"], response
        return response["result"]

    # A props dialog must keep the profile/revision selected at invoke time,
    # even if selection changes and another writer updates that profile.
    dialog_a = run({"command": "profile.create", "name": "RS1 Dialog A"})["character_id"]
    dialog_b = run({"command": "profile.create", "name": "RS1 Dialog B"})["character_id"]
    bpy.context.scene.rig_studio_active_character = dialog_a
    dialog_operator = SimpleNamespace(action="RENAME", name="RS1 Dialog A renamed",
                                      export_target="unity", character_id="", expected_revision="",
                                      errors=[])
    dialog_operator.report = lambda levels, message: dialog_operator.errors.append((levels, message))
    captured_dialog = []
    dialog_context = SimpleNamespace(
        scene=bpy.context.scene,
        window_manager=SimpleNamespace(
            invoke_props_dialog=lambda operator: (captured_dialog.append(operator) or {"RUNNING_MODAL"})))
    assert ui.RIGSTUDIO_OT_action.invoke(dialog_operator, dialog_context, None) == {"RUNNING_MODAL"}
    assert captured_dialog == [dialog_operator]
    assert dialog_operator.character_id == dialog_a and dialog_operator.expected_revision == "0"
    bpy.context.scene.rig_studio_active_character = dialog_b
    run({"command": "profile.update", "character_id": dialog_a,
         "expected_revision": 0, "patch": {"name": "RS1 Dialog A concurrent"}})
    a_before_rejected_dialog = run({"command": "profile.read", "character_id": dialog_a})["profile"]
    b_before_rejected_dialog = run({"command": "profile.read", "character_id": dialog_b})["profile"]
    assert ui.RIGSTUDIO_OT_action.execute(dialog_operator, bpy.context) == {"CANCELLED"}
    assert dialog_operator.errors and "ERROR" in dialog_operator.errors[-1][0]
    assert run({"command": "profile.read", "character_id": dialog_a})["profile"] == a_before_rejected_dialog
    assert run({"command": "profile.read", "character_id": dialog_b})["profile"] == b_before_rejected_dialog
    assert bpy.context.scene.rig_studio_active_id == dialog_b

    # Use the same native operator used by UI/local automation, without invoking
    # headless-incompatible bpy.ops.ed.undo. Its GUI behavior is a separate gate.
    assert bpy.ops.rig_studio.command(command_json=json.dumps({"command": "profile.create", "name": "RS1 Нейри"})) == {"FINISHED"}
    first = bpy.context.scene.rig_studio_active_id
    second = run({"command": "profile.create", "name": "RS1 Шустрик"})["character_id"]
    bpy.context.scene.rig_studio_active_character = second
    third = run({"command": "profile.create", "name": "Temporary"})["character_id"]
    third_json = run({"command": "profile.export", "character_id": third})["profile_json"]
    run({"command": "profile.restore", "character_id": third, "expected_revision": 0})
    assert bpy.context.scene.rig_studio_active_character == second
    assert bpy.context.scene.rig_studio_active_id == second
    before_second = run({"command": "profile.read", "character_id": second})["profile"]
    run({"command": "profile.update", "character_id": first, "expected_revision": 0, "patch": {"name": "RS1 changed"}})
    stable = bpy.context.scene.rig_studio_profiles
    failure = extension.execute({"command": "profile.update", "character_id": first,
                                 "expected_revision": 0, "patch": {"name": "stale"}})
    assert not failure["ok"] and failure["error"]["code"] == "stale_revision", failure
    assert bpy.context.scene.rig_studio_profiles == stable
    failure = extension.execute({"command": "profile.import", "profile_json": '{"x":NaN}'})
    assert not failure["ok"] and bpy.context.scene.rig_studio_profiles == stable
    assert run({"command": "profile.read", "character_id": second})["profile"] == before_second
    run({"command": "profile.restore", "character_id": first, "expected_revision": 1})
    profile = run({"command": "profile.read", "character_id": first})["profile"]
    assert profile["name"] == "RS1 Нейри" and profile["revision"] == 2
    run({"command": "profile.validate", "character_id": first})
    exported = run({"command": "profile.export", "character_id": first})["profile_json"]
    assert core.loads(exported) == profile
    caps = run({"command": "capabilities"})
    assert caps["rigify"]["detected"], caps
    command = {"command": "rig.build_probe", "character_id": first, "expected_revision": 2}
    if args.rigify_module:
        command["rigify_module"] = args.rigify_module
    # Artist-owned name collisions deliberately exist before the diagnostic.
    collision_collection = bpy.data.collections.new("RS1 Probe " + first[:8])
    bpy.context.scene.collection.children.link(collision_collection)
    collision_object = bpy.data.objects.new("RS1 Metarig " + first[:8], None)
    collision_collection.objects.link(collision_object)
    collision_object.location = (7, 8, 9)
    bpy.context.view_layer.update()
    source = bpy.data.objects.get("Cube")
    if source:
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        source.select_set(True)
        bpy.context.view_layer.objects.active = source
    active = bpy.context.view_layer.objects.active
    active_layer = bpy.context.view_layer.active_layer_collection
    selected = {obj.name for obj in bpy.context.selected_objects}
    cursor = tuple(bpy.context.scene.cursor.location)
    source_state = {obj.name: (obj.type, tuple(tuple(row) for row in obj.matrix_world),
                              obj.data.name if obj.data else None) for obj in bpy.data.objects}
    data_groups = ("objects", "collections", "armatures", "meshes", "texts", "actions", "materials")
    ids_before = {name: {item.as_pointer() for item in getattr(bpy.data, name)} for name in data_groups}
    stable = bpy.context.scene.rig_studio_profiles
    # Inject a failure after a real Rigify metarig was created: cleanup must restore
    # all artist IDs and the scene string. No public fake generation command exists.
    original_generate = adapter._generate_rig
    try:
        def fail_generation():
            raise RuntimeError("RS1 deliberate rollback probe")
        adapter._generate_rig = fail_generation
        failure = extension.execute(command)
    finally:
        adapter._generate_rig = original_generate
    assert not failure["ok"], failure
    assert bpy.context.scene.rig_studio_profiles == stable
    for name in data_groups:
        assert {item.as_pointer() for item in getattr(bpy.data, name)} == ids_before[name], name
    assert bpy.context.view_layer.objects.active == active
    assert bpy.context.view_layer.active_layer_collection == active_layer
    assert {obj.name for obj in bpy.context.selected_objects} == selected
    assert tuple(bpy.context.scene.cursor.location) == cursor
    built = run(command)
    assert built["bones"] > 0 and built["diagnostic_only"]
    counts = {name: len(getattr(bpy.data, name)) for name in data_groups}
    reused = run(command)
    assert reused["reused"] and reused["rig"] == built["rig"]
    assert counts == {name: len(getattr(bpy.data, name)) for name in data_groups}
    for name, state in source_state.items():
        obj = bpy.data.objects.get(name)
        assert obj is not None
        assert (obj.type, tuple(tuple(row) for row in obj.matrix_world),
                obj.data.name if obj.data else None) == state, name
    assert not adapter._owned(collision_collection, first)
    assert not adapter._owned(collision_object, first)
    assert bpy.context.view_layer.objects.active == active
    assert bpy.context.view_layer.active_layer_collection == active_layer
    assert {obj.name for obj in bpy.context.selected_objects} == selected
    assert tuple(bpy.context.scene.cursor.location) == cursor
    stable = bpy.context.scene.rig_studio_profiles
    stale_probe = extension.execute(dict(command, expected_revision=1))
    assert not stale_probe["ok"] and stale_probe["error"]["code"] == "stale_revision"
    assert bpy.context.scene.rig_studio_profiles == stable
    assert counts == {name: len(getattr(bpy.data, name)) for name in data_groups}
    # Persist the previous-profile journal as well as diagnostic armatures.
    run({"command": "profile.update", "character_id": first, "expected_revision": 2,
         "patch": {"name": "saved profile", "export_target": "unreal",
                   "settings": {"bone_names": {"root": "MyCustomRoot"}}}})
    stable = bpy.context.scene.rig_studio_profiles
    args.outdir.mkdir(parents=True, exist_ok=True)
    output = (args.outdir / "rs1_smoke.blend").resolve()
    bpy.ops.wm.save_as_mainfile(filepath=str(output))
    bpy.ops.wm.open_mainfile(filepath=str(output))
    assert bpy.context.scene.rig_studio_profiles == stable
    assert bpy.context.scene.rig_studio_active_id == second
    saved_profile = run({"command": "profile.read", "character_id": first})["profile"]
    assert saved_profile["export_target"] == "unreal"
    assert saved_profile["settings"]["bone_names"]["root"] == "MyCustomRoot"
    assert run({"command": "profile.read", "character_id": second})["profile"] == before_second
    assert bpy.data.objects[built["rig"]].type == "ARMATURE"
    assert len(bpy.data.objects[built["rig"]].data.bones) == built["bones"]
    run({"command": "profile.restore", "character_id": first, "expected_revision": 3})
    restored = run({"command": "profile.read", "character_id": first})["profile"]
    assert restored["revision"] == 4 and restored["name"] == "RS1 Нейри"
    # The deleted UUID's durable tombstone survived real save/reopen. Reimport
    # consumes a fresh revision, even though the exported JSON contains revision 0.
    assert core.read_store(bpy.context.scene.rig_studio_profiles)["revision_high_water"][third] == 1
    imported = run({"command": "profile.import", "profile_json": third_json})["profile"]
    assert imported["revision"] == 2
    stable = bpy.context.scene.rig_studio_profiles
    stale_deleted = extension.execute({"command": "profile.update", "character_id": third,
                                       "expected_revision": 0, "patch": {"name": "old writer"}})
    assert not stale_deleted["ok"] and stale_deleted["error"]["code"] == "stale_revision"
    assert bpy.context.scene.rig_studio_profiles == stable
    run({"command": "profile.restore", "character_id": third, "expected_revision": 2})
    assert core.read_store(bpy.context.scene.rig_studio_profiles)["revision_high_water"][third] == 3
    bpy.ops.wm.save_as_mainfile(filepath=str(output))
    report = {"ok": True, "host": caps["host"], "loaded_from": extension.__file__,
              "registered": True, "registration_idempotent": True,
              "operator_undo_flags": True, "native_undo_executed": False,
              "native_undo_reason": "Background mode cannot execute GUI undo; GUI acceptance remains",
              "profile_transactions": True, "stale_no_write": True,
              "deleted_identity_stale_no_write": True, "identity_high_water_persisted": True,
              "invalid_import_no_write": True, "multi_character_isolation": True,
              "active_character_stable_id": True, "export_target_names_persisted": True,
              "rigify_rollback": True, "unowned_name_collision_preserved": True,
              "diagnostic": built, "diagnostic_idempotent": True,
              "selection_cursor_preserved": True, "save_reopen": True,
              "capabilities_before": caps, "capabilities_after": run({"command": "capabilities"}),
              "blend": str(output), "profile_revision_after_restore": restored["revision"]}
    (args.outdir / "rs1_smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("RS1_RESULT " + json.dumps(report, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()

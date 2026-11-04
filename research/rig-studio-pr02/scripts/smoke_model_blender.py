"""Synthetic model smoke. Run once in isolated background Blender, never in artist scene."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import uuid
from types import SimpleNamespace

import bpy


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    root = args.addon_root.resolve()
    spec = importlib.util.spec_from_file_location("rs_model_smoke", root / "__init__.py",
                                                 submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()

    def run(command):
        result = addon.execute(command)
        assert result["ok"], result
        return result["result"]

    def rejected(command, code):
        before = bpy.context.scene.rig_studio_profiles
        result = addon.execute(command)
        assert not result["ok"] and result["error"]["code"] == code, result
        assert bpy.context.scene.rig_studio_profiles == before

    def cube(name, lo, hi):
        mesh = bpy.data.meshes.new(name)
        vertices = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1])
                    for z in (lo[2], hi[2])]
        mesh.from_pydata(vertices, [], [])
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        return obj

    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.01
    body = cube("body", (-10, -10, 0), (10, 10, 100))
    hair = cube("hair", (-12, -12, 80), (12, 12, 300))
    body.rotation_euler.x = 0.7
    body.scale.z = 2.0
    bpy.context.view_layer.update()
    for obj in list(bpy.context.selected_objects):
        obj.select_set(False)
    body.select_set(True)
    hair.select_set(True)
    bpy.context.view_layer.objects.active = body
    original_positions = [tuple(vertex.co) for vertex in body.data.vertices]
    original_matrix = body.matrix_basis.copy()
    original_mesh = body.data
    character_id = run({"command": "profile.create", "name": "Synthetic"})["character_id"]
    read = run({"command": "profile.read", "character_id": character_id})
    base = {"character_id": character_id, "expected_revision": 0,
            "expected_scene_token": read["scene_token"]}
    inspected = run({"command": "model.inspect"})
    assert len(inspected["selected"]) == 2
    assert all(item["uuid"] is None for item in inspected["selected"])
    registered = run(dict(base, command="model.register", roles=[
        {"name": "body", "role": "body"}, {"name": "hair", "role": "other"}],
        target_height_m=1.8))
    model = registered["model"]
    assert model["version"] == 2, model
    assert abs(model["source_height"]["measured_m"] - 2.0) < 1e-6, model
    assert abs(model["height"]["measured_m"] - 1.8) < 1e-6, model
    assert model["target_height_m"] == 1.8
    assert [tuple(vertex.co) for vertex in body.data.vertices] == original_positions
    assert "rig_studio_source_uuid" in body and "rig_studio_source_uuid" in hair
    package = sys.modules[spec.name + ".rig_studio.model"]
    source_ids = {body[package.UUID_TAG], hair[package.UUID_TAG]}
    working = package.working_uuid_map(source_ids, character_id)
    assert set(working) == source_ids
    working_body = working[body[package.UUID_TAG]]
    assert working_body is not body and working_body.data is not original_mesh
    assert body.data is original_mesh and body.matrix_basis == original_matrix
    assert all(obj.hide_get() for obj in (body, hair))
    assert all(not obj.hide_get() for obj in working.values())
    scene.rig_studio_active_character = character_id
    ui = sys.modules[spec.name + ".rig_studio.ui"]
    dialog = SimpleNamespace(action="REGISTER", body_name="", target_height_cm=0,
                             character_id="", expected_revision="", expected_scene_token="",
                             selection_snapshot="", errors=[])
    dialog.report = lambda levels, message: dialog.errors.append((levels, message))
    dialog_context = SimpleNamespace(scene=scene, selected_objects=[body, hair],
        view_layer=bpy.context.view_layer,
        window_manager=SimpleNamespace(invoke_props_dialog=lambda operator: {"RUNNING_MODAL"}))
    assert ui.RIGSTUDIO_OT_model.invoke(dialog, dialog_context, None) == {"RUNNING_MODAL"}
    dialog_context.selected_objects = [body]
    assert ui.RIGSTUDIO_OT_model.execute(dialog, dialog_context) == {"CANCELLED"}
    assert dialog.errors
    dialog_context.selected_objects = [body, hair]
    dialog.errors.clear()
    assert ui.RIGSTUDIO_OT_model.invoke(dialog, dialog_context, None) == {"RUNNING_MODAL"}
    saved_vertex = body.data.vertices[0].co.copy()
    body.data.vertices[0].co.z += 1
    body.data.update()
    assert ui.RIGSTUDIO_OT_model.execute(dialog, dialog_context) == {"CANCELLED"}
    body.data.vertices[0].co = saved_vertex
    body.data.update()
    body.name = "renamed body"
    profile = run({"command": "profile.read", "character_id": character_id})["profile"]
    assert abs(package.current_model(profile, bpy.context)["height"]["measured_m"] - 1.8) < 1e-6
    unrelated_id = str(uuid.uuid4())
    unrelated_a = cube("unrelated A", (0, 0, 0), (1, 1, 1))
    unrelated_b = cube("unrelated B", (0, 0, 0), (1, 1, 1))
    unrelated_a["rig_studio_source_uuid"] = unrelated_id
    unrelated_b["rig_studio_source_uuid"] = unrelated_id
    assert abs(package.current_model(profile, bpy.context)["height"]["measured_m"] - 1.8) < 1e-6
    bpy.data.objects.remove(unrelated_a, do_unlink=True)
    bpy.data.objects.remove(unrelated_b, do_unlink=True)
    duplicate = cube("duplicate", (0, 0, 0), (1, 1, 1))
    duplicate["rig_studio_source_uuid"] = body["rig_studio_source_uuid"]
    try:
        package.current_model(profile, bpy.context)
        raise AssertionError("duplicate UUID accepted")
    except sys.modules[spec.name + ".rig_studio.core"].StudioError as exc:
        assert exc.code == "duplicate_id"
    bpy.data.objects.remove(duplicate, do_unlink=True)
    saved_working_vertex = working_body.data.vertices[0].co.copy()
    working_body.data.vertices[0].co.z += 1
    working_body.data.update()
    try:
        package.current_model(profile, bpy.context)
        raise AssertionError("manual working mesh edit accepted")
    except sys.modules[spec.name + ".rig_studio.core"].StudioError as exc:
        assert exc.code == "stale_working"
    working_body.data.vertices[0].co = saved_working_vertex
    working_body.data.update()
    assert [tuple(vertex.co) for vertex in body.data.vertices] == original_positions
    assert body.matrix_basis == original_matrix
    body.data.vertices[0].co.z += 1
    body.data.update()
    try:
        package.current_model(profile, bpy.context)
        raise AssertionError("manual mesh edit accepted")
    except sys.modules[spec.name + ".rig_studio.core"].StudioError as exc:
        assert exc.code == "stale_source"
    read = run({"command": "profile.read", "character_id": character_id})
    refreshed = run({"command": "model.refresh", "character_id": character_id,
                     "expected_revision": 1, "expected_scene_token": read["scene_token"]})
    assert refreshed["model"]["source"]["fingerprint"] != model["source"]["fingerprint"]
    assert abs(refreshed["model"]["height"]["measured_m"] - 1.8) < 1e-6
    assert len(package.working_uuid_map(source_ids, character_id)) == 2
    scene.unit_settings.scale_length = 0.02
    try:
        package.current_model(refreshed["profile"], bpy.context)
        raise AssertionError("unit change accepted")
    except sys.modules[spec.name + ".rig_studio.core"].StudioError as exc:
        assert exc.code == "stale_source"
    read = run({"command": "profile.read", "character_id": character_id})
    # Registration validates the explicitly selected canonical objects.
    for obj in list(bpy.context.selected_objects):
        obj.select_set(False)
    for obj in (body, hair):
        obj.hide_set(False)
        obj.select_set(True)
    invalid_id = run({"command": "profile.create", "name": "Invalid source fixtures"})["character_id"]
    invalid_read = run({"command": "profile.read", "character_id": invalid_id})
    rejected({"command": "model.register", "character_id": invalid_id,
              "expected_revision": 0, "expected_scene_token": invalid_read["scene_token"],
              "roles": [{"name": body.name, "role": "other"},
                        {"name": hair.name, "role": "other"}]}, "source_invalid")
    for obj in list(bpy.context.selected_objects):
        obj.select_set(False)
    widget = cube("WGT-synthetic", (0, 0, 0), (1, 1, 1))
    widget["rig_studio_probe"] = 1
    widget.select_set(True)
    bpy.context.view_layer.objects.active = widget
    rejected({"command": "model.register", "character_id": invalid_id,
              "expected_revision": 0, "expected_scene_token": invalid_read["scene_token"],
              "roles": [{"name": widget.name, "role": "body"}]}, "source_invalid")
    assert "rig_studio_source_uuid" not in widget
    rejected({"command": "workspace.open"}, "context")
    print("RS_MODEL_RESULT " + json.dumps({"ok": True, "measured_m": model["height"]["measured_m"],
        "source_measured_m": model["source_height"]["measured_m"],
        "target_m": model["target_height_m"], "revision": 2,
        "separate_working_copy": True, "stale_working_rejected": True,
        "source_preserved_on_register": True}))


if __name__ == "__main__":
    main()

"""Sequential RS4 body candidate transaction smoke on a disposable factory scene."""
import argparse
import copy as copy_module
import importlib
import importlib.util
import json
from pathlib import Path
import sys

import addon_utils
import bpy
from mathutils import Vector


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    root = args.addon_root.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("rs_weights_smoke", root / "__init__.py",
                                                submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
    weights = importlib.import_module(addon.__name__ + ".weights_candidate")
    rig_builder = importlib.import_module(addon.__name__ + ".rigify_candidate")
    scene = bpy.data.scenes.new("RS weights smoke")
    bpy.context.window.scene = scene
    bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=12, location=(0, 0, 1))
    body = bpy.context.object
    body.name = "Artist Body"
    for vertex in body.data.vertices:
        vertex.co.x *= .35
        vertex.co.y *= .2
    body.shape_key_add(name="Basis")
    smile = body.shape_key_add(name="Artist Smile")
    smile.data[7].co.x += .03
    smile.value = 0
    smile.keyframe_insert(data_path="value", frame=1)
    smile.value = .25
    smile.keyframe_insert(data_path="value", frame=10)
    smile.value = 0
    group = body.vertex_groups.new(name="Artist mask")
    group.add(list(range(len(body.data.vertices))), .7, "REPLACE")
    group.lock_weight = True
    material = bpy.data.materials.new("Artist Material")
    body.data.materials.append(material)
    uv = body.data.uv_layers.get("UVMap") or body.data.uv_layers.new(name="Artist UV")
    uv.uv[3].vector = (.123, .456)
    bpy.context.view_layer.update()

    def run(command):
        response = addon.execute(command)
        assert response["ok"], response
        return response["result"]

    cid = run({"command": "profile.create", "name": "Weights smoke"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": cid})

    def cmd(op, **extra):
        state = read()
        return {"command": op, "character_id": cid,
                "expected_revision": state["profile"]["revision"],
                "expected_scene_token": state["scene_token"], **extra}

    run(cmd("model.register", roles=[{"name": body.name, "role": "body"}]))
    coords = {"pelvis": [0, 0, 1], "neck": [0, 0, 1.65], "head": [0, 0, 1.77]}
    for side, sign in (("L", 1), ("R", -1)):
        for name, point in (("shoulder", [.2, 0, 1.62]), ("elbow", [.45, 0, 1.3]),
                            ("wrist", [.65, 0, 1]), ("hip", [.1, 0, .98]),
                            ("knee", [.12, -.05, .5]), ("ankle", [.12, 0, .1])):
            coords[name + "." + side] = [point[0] * sign, point[1], point[2]]
    # Body vertices span local [-1,1], object is translated to world Z=1.
    for role, point in coords.items():
        run(cmd("landmark.add", name=role, role=role, position=point))
    run(cmd("module.template.apply", template_id="human"))
    run(cmd("module.auto_bind.apply"))
    initial_settings = copy_module.deepcopy(read()["profile"]["settings"])
    initial_settings["model"]["target_height_m"] = initial_settings["model"]["height"]["measured_m"] * 1.1
    run(cmd("profile.update", patch={"settings": initial_settings}))
    module = next(m.__name__ for m in addon_utils.modules()
                  if m.__name__ == "rigify" or m.__name__.endswith(".rigify"))
    addon_utils.enable(module, default_set=True)
    fit = run(cmd("rig.fit.preview"))
    rig_result = run(cmd("rig.fit.candidate", expected_plan_fingerprint=fit["plan_fingerprint"]))
    rig = bpy.data.objects[rig_result["rig"]]
    assert abs(rig_result["height_scale_ratio"] - 1.1) < 1e-8
    rig_manifest = bpy.data.collections[rig_result["collection"]][rig_builder.MANIFEST]
    domains = [{"source_uuid": body["rig_studio_source_uuid"], "domain": "body", "scope": "OBJECT"}]

    def wcmd(op, top_k=4, **extra):
        return cmd(op, domains=domains, top_k=top_k, **extra)

    def plan():
        return run(wcmd("weights.preview"))

    def candidate():
        return wcmd("weights.candidate", expected_plan_fingerprint=plan()["plan_fingerprint"])

    initial = plan()
    before = weights._inventory()
    original_source = weights._object_payload(body)
    source_hash = weights._digest(original_source)
    store = scene.rig_studio_profiles
    selected = set(bpy.context.selected_objects)
    active = bpy.context.view_layer.objects.active

    def unchanged():
        assert weights._inventory() == before
        assert scene.rig_studio_profiles == store
        assert weights._digest(weights._object_payload(body)) == source_hash
        assert bpy.data.collections[rig_result["collection"]][rig_builder.MANIFEST] == rig_manifest
        assert set(bpy.context.selected_objects) == selected
        assert bpy.context.view_layer.objects.active == active

    # Guard schema, ABA token and changed expanded source data before allocations.
    bad = candidate()
    bad["expected_scene_token"] = "stale"
    assert addon.execute(bad)["error"]["code"] == "stale_session"
    bad = candidate()
    bad["expected_revision"] += 1
    assert addon.execute(bad)["error"]["code"] == "stale_revision"
    bad = candidate()
    bad["domains"] = []
    assert addon.execute(bad)["error"]["code"] == "weights_domain"
    stale = candidate()
    group.lock_weight = False
    assert plan()["plan_fingerprint"] != initial["plan_fingerprint"]
    assert addon.execute(stale)["error"]["code"] == "stale_plan"
    group.lock_weight = True
    assert plan()["plan_fingerprint"] == initial["plan_fingerprint"]
    uv_before = uv.uv[3].vector.copy()
    uv.uv[3].vector.x += .1
    assert plan()["plan_fingerprint"] != initial["plan_fingerprint"]
    uv.uv[3].vector = uv_before
    key_before = smile.data[7].co.copy()
    smile.data[7].co.y += .1
    assert plan()["plan_fingerprint"] != initial["plan_fingerprint"]
    smile.data[7].co = key_before
    action = body.data.shape_keys.animation_data.action
    curve = action.layers[0].strips[0].channelbags[0].fcurves[0]
    point_before = curve.keyframe_points[0].co.copy()
    curve.keyframe_points[0].co.y += .1
    assert plan()["plan_fingerprint"] != initial["plan_fingerprint"]
    curve.keyframe_points[0].co = point_before
    modifier = body.modifiers.new("Unsupported topology", "SUBSURF")
    assert addon.execute(wcmd("weights.preview"))["error"]["code"] == "weights_unsupported"
    body.modifiers.remove(modifier)
    unchanged()

    auto_bind = weights._auto_bind
    try:
        weights._auto_bind = lambda *_: (_ for _ in ()).throw(RuntimeError("injected bind failure"))
        assert not addon.execute(candidate())["ok"]
    finally:
        weights._auto_bind = auto_bind
    unchanged()
    try:
        weights.build(bpy.context, read()["profile"], plan(), initial["plan_fingerprint"],
                      lambda _: (_ for _ in ()).throw(RuntimeError("injected commit failure")))
        raise AssertionError("commit exception swallowed")
    except RuntimeError as exc:
        assert str(exc) == "injected commit failure", exc
    unchanged()

    result = run(candidate())
    assert result["skin_bound"] and result["weights_verified"]
    assert not result["deformation_verified"] and not result["anatomy_verified"]
    assert result["qa"][0]["final"]["max_influences"] <= 4
    assert weights._digest(weights._object_payload(body)) == source_hash
    copy = bpy.data.objects[result["sources"][0]["object"]]
    assert copy != body and copy.data != body.data
    assert copy.data.shape_keys != body.data.shape_keys
    world_z = lambda obj: [(obj.matrix_world @ vertex.co).z for vertex in obj.data.vertices]
    source_height = max(world_z(body)) - min(world_z(body))
    copy_height = max(world_z(copy)) - min(world_z(copy))
    assert abs(copy_height - source_height * 1.1) < 1e-5, (source_height, copy_height)
    assert all(abs(component - 1.0) < 1e-6 for component in copy.scale[:])
    assert abs(max(b.head_local.z for b in rig.data.bones) -
               min(b.head_local.z for b in rig.data.bones)) > 0
    assert copy.data.shape_keys.animation_data.action == body.data.shape_keys.animation_data.action
    assert copy.data.materials[0] == material
    assert copy.data.uv_layers[uv.name].uv[3].vector[:] == uv.uv[3].vector[:]
    assert copy.vertex_groups["Artist mask"].lock_weight
    assert all(abs(copy.vertex_groups["Artist mask"].weight(v.index) - .7) < 1e-6
               for v in copy.data.vertices)
    assert "rig_studio_source_uuid" not in copy
    assert "rig_studio_source_uuid" not in copy.data
    assert "rig_studio_source_uuid" not in copy.data.shape_keys
    assert bpy.data.collections[rig_result["collection"]][rig_builder.MANIFEST] == rig_manifest
    assert not run(wcmd("weights.pose_check"))["deformation_verified"]
    inspect = run(wcmd("weights.inspect"))
    assert inspect["exists"] and inspect["weights_id"] == result["weights_id"]
    after = weights._inventory()
    assert run(candidate())["reused"] and weights._inventory() == after
    other_plan = run(wcmd("weights.preview", top_k=3))
    other = run(wcmd("weights.candidate", top_k=3,
                     expected_plan_fingerprint=other_plan["plan_fingerprint"]))
    assert other["weights_id"] != result["weights_id"] and other["collection"] != result["collection"]
    assert run(candidate())["reused"]
    assert run(wcmd("weights.inspect"))["weights_id"] == result["weights_id"]
    other_copy = bpy.data.objects[other["sources"][0]["object"]]
    other_copy.vertex_groups["Artist mask"].add([0], .2, "REPLACE")
    assert addon.execute(wcmd("weights.inspect", top_k=3))["error"]["code"] == "weights_integrity"
    assert run(wcmd("weights.inspect"))["weights_id"] == result["weights_id"]
    assert run(candidate())["reused"]

    # Profile revision is a request guard; persistent reuse depends only on the
    # inputs that actually generated the rig/skin, including complete height data.
    rig_root = bpy.data.collections[rig_result["collection"]]
    weight_root = bpy.data.collections[result["collection"]]
    weight_manifest = weight_root[weights.MANIFEST]
    old_fit = run(cmd("rig.fit.preview"))
    old_weight = plan()
    old_rig_command = cmd("rig.fit.candidate", expected_plan_fingerprint=old_fit["plan_fingerprint"])
    old_weight_command = candidate()
    facial_mapping = {"schema_version": 1, "vocabulary": "arkit52_v1", "channels": {
        "jawOpen": [{"source_uuid": body["rig_studio_source_uuid"], "shape_key_name": "Artist Smile"}]}}
    face_plan = run(cmd("face.mapping.preview", mapping=facial_mapping))
    run(cmd("face.mapping.apply", mapping=facial_mapping,
            expected_plan_fingerprint=face_plan["plan_fingerprint"]))
    allocation_snapshot = weights._inventory()

    def semantic_reuse():
        fresh_fit = run(cmd("rig.fit.preview"))
        fresh_weight = plan()
        assert fresh_fit["dependency_fingerprint"] == old_fit["dependency_fingerprint"]
        assert fresh_weight["dependency_fingerprint"] == old_weight["dependency_fingerprint"]
        assert fresh_fit["plan_fingerprint"] != old_fit["plan_fingerprint"]
        reused_rig = run(cmd("rig.fit.candidate", expected_plan_fingerprint=fresh_fit["plan_fingerprint"]))
        reused_weight = run(candidate())
        assert reused_rig["reused"] and reused_rig["candidate_id"] == rig_result["candidate_id"]
        assert reused_weight["reused"] and reused_weight["weights_id"] == result["weights_id"]
        assert reused_rig["source_revision"] == rig_result["source_revision"]
        assert reused_weight["source_revision"] == result["source_revision"]
        assert rig_root[rig_builder.MANIFEST] == rig_manifest
        assert weight_root[weights.MANIFEST] == weight_manifest
        assert weights._inventory() == allocation_snapshot

    semantic_reuse()
    for old_command in (old_rig_command, old_weight_command):
        assert addon.execute(old_command)["error"]["code"] == "stale_session"
        state = read()
        guarded = dict(old_command, expected_scene_token=state["scene_token"])
        assert addon.execute(guarded)["error"]["code"] == "stale_revision"
        guarded["expected_revision"] = state["profile"]["revision"]
        assert addon.execute(guarded)["error"]["code"] == "stale_plan"

    settings = copy_module.deepcopy(read()["profile"]["settings"])
    settings["unrelated_notes"] = "Face/export choices do not rebuild body candidates"
    run(cmd("profile.update", patch={"name": "Renamed weights smoke", "export_target": "godot", "settings": settings}))
    semantic_reuse()
    original_settings = copy_module.deepcopy(read()["profile"]["settings"])
    resized = copy_module.deepcopy(original_settings)
    resized["model"]["target_height_m"] = resized["model"]["height"]["measured_m"] * 1.2
    run(cmd("profile.update", patch={"settings": resized}))
    resized_fit = run(cmd("rig.fit.preview"))
    assert abs(resized_fit["height_scale_ratio"] - 1.2) < 1e-8
    run(cmd("profile.update", patch={"settings": original_settings}))
    semantic_reuse()
    changed_height = copy_module.deepcopy(original_settings)
    changed_height["model"]["height"]["measured_m"] *= 1.01
    run(cmd("profile.update", patch={"settings": changed_height}))
    changed_fit = run(cmd("rig.fit.preview"))
    assert changed_fit["dependency_fingerprint"] != old_fit["dependency_fingerprint"]
    rejected = addon.execute(cmd("rig.fit.candidate", expected_plan_fingerprint=changed_fit["plan_fingerprint"]))
    assert rejected["error"]["code"] == "candidate_integrity", rejected
    assert addon.execute(wcmd("weights.preview"))["error"]["code"] == "candidate_integrity"
    run(cmd("profile.update", patch={"settings": original_settings}))
    semantic_reuse()

    # Legacy records cannot prove the complete model-height contract. Refuse
    # explicitly and preserve every resource; schema3 never falls back.
    for root_object, manifest_key, command_factory, incompatible in (
            (rig_root, rig_builder.MANIFEST, lambda: cmd("rig.fit.candidate",
                expected_plan_fingerprint=run(cmd("rig.fit.preview"))["plan_fingerprint"]), "candidate_incompatible"),
            (weight_root, weights.MANIFEST, lambda: wcmd("weights.inspect"), "weights_incompatible")):
        serialized = root_object[manifest_key]
        record = json.loads(serialized)
        del record["schema_version"]
        root_object[manifest_key] = json.dumps(record)
        response = addon.execute(command_factory())
        assert response["error"]["code"] == incompatible, response
        root_object[manifest_key] = serialized
        record = json.loads(serialized)
        del record["dependency_fingerprint"]
        root_object[manifest_key] = json.dumps(record)
        response = addon.execute(command_factory())
        assert response["error"]["code"] == incompatible.replace("_incompatible", "_integrity"), response
        root_object[manifest_key] = serialized
    semantic_reuse()
    stale_weight = candidate()
    saved_uv = uv.uv[3].vector.copy()
    uv.uv[3].vector.x += .03
    assert addon.execute(stale_weight)["error"]["code"] == "stale_plan"
    uv.uv[3].vector = saved_uv
    saved_position = body.data.vertices[0].co.copy()
    body.data.vertices[0].co.x += .03
    assert addon.execute(wcmd("weights.preview"))["error"]["code"] == "stale_source"
    body.data.vertices[0].co = saved_position
    semantic_reuse()
    copy_name, body_name = copy.name, body.name
    artifact = args.output / "weights-roundtrip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(artifact))
    bpy.ops.wm.open_mainfile(filepath=str(artifact), load_ui=False, use_scripts=True)
    scene = bpy.context.scene
    body = bpy.data.objects[body_name]
    copy = bpy.data.objects[copy_name]
    assert run(candidate())["reused"]
    assert weights._digest(weights._object_payload(body)) == source_hash
    copy.vertex_groups["Artist mask"].add([0], .1, "REPLACE")
    response = addon.execute(candidate())
    assert not response["ok"] and response["error"]["code"] == "weights_integrity", response
    report = {"ok": True, "host": bpy.app.version_string, "qa": result["qa"],
              "source_untouched": True, "object_mesh_key_isolated": True,
              "materials_uv_key_action_artist_groups_preserved": True,
              "bind_and_commit_rollback": True, "roundtrip_reuse": True,
              "stale_and_tamper_rejected": True, "deformation_verified": False}
    report["independent_candidates_top_k_4_and_3"] = True
    report["face_and_unrelated_revision_reuse_preserves_build_provenance"] = True
    report["stale_session_revision_and_request_rejected"] = True
    report["complete_height_target_and_source_guards"] = True
    report["legacy_explicit_incompatible_schema3_no_fallback"] = True
    (args.output / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("RS_WEIGHTS_RESULT " + json.dumps(report))


if __name__ == "__main__":
    main()

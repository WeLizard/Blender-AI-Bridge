"""Serial headless candidate transaction smoke; no artist file is opened."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys

import bpy
import addon_utils
from mathutils import Vector


def owned_payloads(builder, candidate_id):
    rows = {kind: {item[builder.RESOURCE]: builder._signature_payload(kind, item)
                   for item in getattr(bpy.data, kind)
                   if item.get(builder.OWNER) == candidate_id}
            for kind in builder.GROUPS}
    # Detach all values from Blender RNA before save/reopen invalidates pointers.
    return json.loads(json.dumps(rows, sort_keys=True))


def leaf_diffs(before, after):
    missing = object()
    changes = []

    def compare(first, second, path):
        if isinstance(first, dict) or isinstance(second, dict):
            if first is not missing and not isinstance(first, dict) or (
                    second is not missing and not isinstance(second, dict)):
                changes.append({"path": path, "before": first, "after": second})
                return
            left = first if isinstance(first, dict) else {}
            right = second if isinstance(second, dict) else {}
            for key in sorted(set(left) | set(right)):
                compare(left.get(key, missing), right.get(key, missing),
                        path + "[" + json.dumps(key) + "]")
            return
        if isinstance(first, list) or isinstance(second, list):
            if first is not missing and not isinstance(first, list) or (
                    second is not missing and not isinstance(second, list)):
                changes.append({"path": path, "before": first, "after": second})
                return
            left = first if isinstance(first, list) else []
            right = second if isinstance(second, list) else []
            for index in range(max(len(left), len(right))):
                compare(left[index] if index < len(left) else missing,
                        right[index] if index < len(right) else missing,
                        path + "[" + str(index) + "]")
            return
        if first != second:
            changes.append({"path": path,
                            "before": {"missing": True} if first is missing else first,
                            "after": {"missing": True} if second is missing else second})

    compare(before, after, "$")
    return changes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--addon-root", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    root = args.addon_root.resolve()
    spec = importlib.util.spec_from_file_location(
        "rs_fit_smoke", root / "__init__.py", submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()

    scene = bpy.data.scenes.new("RS human fit preview")
    bpy.context.window.scene = scene
    mesh = bpy.data.meshes.new("Body")
    mesh.from_pydata([(x, y, z) for x in (-0.8, 0.8)
                      for y in (-0.2, 0.2) for z in (0, 2)], [], [])
    body = bpy.data.objects.new("Body", mesh)
    scene.collection.objects.link(body)
    body.location = (3, -2, 1)
    body.rotation_euler = (0.1, -0.15, 0.4)
    body.scale = (1.2, 0.8, 1.1)
    scene.unit_settings.scale_length = 0.01
    bpy.context.view_layer.update()
    body.select_set(True)
    bpy.context.view_layer.objects.active = body

    def run(command):
        result = addon.execute(command)
        assert result["ok"], result
        return result["result"]

    cid = run({"command": "profile.create", "name": "RS fit smoke"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": cid})

    def cmd(op, **fields):
        state = read()
        return {"command": op, "character_id": cid,
                "expected_revision": state["profile"]["revision"],
                "expected_scene_token": state["scene_token"], **fields}

    run(cmd("model.register", roles=[{"name": body.name, "role": "body"}]))
    geometry = [tuple(vertex.co) for vertex in mesh.vertices]
    coords = {"pelvis": [0, 0, 1], "neck": [0, 0, 1.65],
              "head": [0, 0, 1.77]}
    for side, sign in (("L", 1), ("R", -1)):
        for name, point in (("shoulder", [0.2, 0, 1.62]),
                            ("elbow", [0.45, 0, 1.3]), ("wrist", [0.65, 0, 1.0]),
                            ("hip", [0.1, 0, 0.98]), ("knee", [0.12, -0.05, 0.5]),
                            ("ankle", [0.12, 0, 0.1])):
            coords[f"{name}.{side}"] = [point[0] * sign, point[1], point[2]]
    for role, local in coords.items():
        run(cmd("landmark.add", name=role, role=role,
                position=list(body.matrix_world @ Vector(local))))
    run(cmd("module.template.apply", template_id="human"))
    bindings = run(cmd("module.auto_bind.apply"))
    assert len(bindings["assigned"]) == 22, bindings
    before_revision = read()["profile"]["revision"]
    before_objects = set(bpy.data.objects)
    fit = run(cmd("rig.fit.preview"))
    assert fit["ready_for_candidate"] and len(fit["estimates"]) == 7, fit
    assert len(fit["joint_world"]) == 15 and fit["missing_bindings"] == []
    expected_pelvis = body.matrix_world @ Vector(coords["pelvis"])
    assert all(abs(a - b) < 1e-6 for a, b in zip(
        fit["joint_world"]["pelvis"], expected_pelvis)), (
            fit["joint_world"]["pelvis"], tuple(expected_pelvis))
    assert not fit["candidate_generated"] and not fit["weights_verified"]
    assert before_objects == set(bpy.data.objects)
    assert geometry == [tuple(vertex.co) for vertex in mesh.vertices]
    assert before_revision == read()["profile"]["revision"]
    module = next(m.__name__ for m in addon_utils.modules()
                  if m.__name__ == "rigify" or m.__name__.endswith(".rigify"))
    addon_utils.enable(module, default_set=True)
    adapter = sys.modules[addon.__name__ + ".adapter"]
    from importlib import import_module
    builder = import_module(addon.__name__ + ".rigify_candidate")
    scene.cursor.location = (11, -7, 4)
    saved_cursor = tuple(scene.cursor.location)
    saved_layer = bpy.context.view_layer.active_layer_collection
    saved_store = scene.rig_studio_profiles
    snapshot = builder._snapshot()
    driver_namespace = dict(bpy.app.driver_namespace)
    rna_properties = {cls: set(cls.bl_rna.properties.keys())
                      for cls in (bpy.types.BoneCollection, bpy.types.WindowManager)}
    registered = builder._registered_classes()

    def candidate_command():
        plan = run(cmd("rig.fit.preview"))
        return cmd("rig.fit.candidate", expected_plan_fingerprint=plan["plan_fingerprint"])

    def unchanged():
        assert builder._snapshot() == snapshot
        assert scene.rig_studio_profiles == saved_store
        assert tuple(scene.cursor.location) == saved_cursor
        assert bpy.context.view_layer.active_layer_collection == saved_layer
        assert bpy.context.view_layer.objects.active == body
        assert set(bpy.context.selected_objects) == {body}
        assert geometry == [tuple(vertex.co) for vertex in mesh.vertices]
        assert not body.modifiers and not body.vertex_groups
        assert dict(bpy.app.driver_namespace) == driver_namespace
        assert all(set(cls.bl_rna.properties.keys()) == keys
                   for cls, keys in rna_properties.items())
        assert registered == builder._registered_classes()

    # Strict API must reject supplied coordinates and stale plans before allocation.
    bad = candidate_command()
    bad["joint_world"] = fit["joint_world"]
    assert addon.execute(bad)["error"]["code"] == "schema"
    bad = candidate_command()
    bad["expected_plan_fingerprint"] = "0" * 64
    assert addon.execute(bad)["error"]["code"] == "stale_plan"
    unchanged()
    original_generate = adapter._generate_rig
    try:
        adapter._generate_rig = lambda: (_ for _ in ()).throw(RuntimeError("injected generation failure"))
        assert not addon.execute(candidate_command())["ok"]
    finally:
        adapter._generate_rig = original_generate
    unchanged()

    # Final commit failure must roll back every ID as well as host context.
    profile = read()["profile"]
    current_plan = run(cmd("rig.fit.preview"))
    try:
        builder.build(bpy.context, profile, current_plan, body,
                      lambda _result: (_ for _ in ()).throw(RuntimeError("injected commit failure")))
        raise AssertionError("Commit failure was swallowed")
    except RuntimeError as exc:
        assert str(exc) == "injected commit failure"
    unchanged()

    result = run(candidate_command())
    assert result["status"] == "unweighted_candidate" and not result["skin_bound"]
    assert result["ui_script_active"]
    assert not result["weights_verified"] and not result["anatomy_verified"]
    assert geometry == [tuple(vertex.co) for vertex in mesh.vertices]
    assert not body.modifiers and not body.vertex_groups
    meta = bpy.data.objects[result["metarig"]]
    rig = bpy.data.objects[result["rig"]]
    assert result["bones"] > len(meta.data.bones)
    for side in ("L", "R"):
        for stem, name, endpoint in (("shoulder", "upper_arm", "head_local"),
                                    ("elbow", "upper_arm", "tail_local"),
                                    ("wrist", "forearm", "tail_local"),
                                    ("hip", "thigh", "head_local"),
                                    ("knee", "thigh", "tail_local"),
                                    ("ankle", "shin", "tail_local")):
            actual = meta.matrix_world @ getattr(meta.data.bones[name + "." + side], endpoint)
            expected = Vector(current_plan["joint_world"][stem + "." + side])
            assert (actual - expected).length < 1e-5, (stem, side, actual, expected)
            generated = rig.matrix_world @ getattr(rig.data.bones["ORG-" + name + "." + side], endpoint)
            assert (generated - expected).length < 1e-5, ("generated", stem, side, generated, expected)
    assert tuple(scene.cursor.location) == saved_cursor
    objects_after = set(bpy.data.objects)
    reused = run(candidate_command())
    assert reused["reused"] and reused["candidate_id"] == result["candidate_id"]
    assert set(bpy.data.objects) == objects_after
    # Round trip the actual candidate, provenance and generated UI text.
    artifact = Path(__file__).resolve().parents[1] / ".studio-cache" / (
        "candidate-roundtrip-" + result["candidate_id"] + ".blend")
    artifact.parent.mkdir(parents=True, exist_ok=True)
    body_name = body.name
    before_save = owned_payloads(builder, result["candidate_id"])
    artifact.with_suffix(".before-save.json").write_text(
        json.dumps(before_save, ensure_ascii=False, indent=2), encoding="utf-8")
    bpy.ops.wm.save_as_mainfile(filepath=str(artifact))
    after_save = owned_payloads(builder, result["candidate_id"])
    artifact.with_suffix(".after-save.json").write_text(
        json.dumps(after_save, ensure_ascii=False, indent=2), encoding="utf-8")
    bpy.ops.wm.open_mainfile(filepath=str(artifact), load_ui=False, use_scripts=True)
    after_reopen = owned_payloads(builder, result["candidate_id"])
    artifact.with_suffix(".after-reopen.json").write_text(
        json.dumps(after_reopen, ensure_ascii=False, indent=2), encoding="utf-8")
    differences = {"before_save_to_after_save": leaf_diffs(before_save, after_save),
                   "after_save_to_after_reopen": leaf_diffs(after_save, after_reopen)}
    artifact.with_suffix(".payload-diff.json").write_text(
        json.dumps(differences, ensure_ascii=False, indent=2), encoding="utf-8")
    for stage, changes in differences.items():
        print("RS_CANDIDATE_PAYLOAD_DIFF " + json.dumps({
            "stage": stage, "count": len(changes), "first_30": changes[:30]},
            ensure_ascii=False))
    body = bpy.data.objects[body_name]
    meta = bpy.data.objects[result["metarig"]]
    rig = bpy.data.objects[result["rig"]]
    objects_after = set(bpy.data.objects)
    roundtrip = run(candidate_command())
    assert roundtrip["reused"] and roundtrip["candidate_id"] == result["candidate_id"]
    assert set(bpy.data.objects) == objects_after
    constrained = next(b for b in rig.pose.bones if b.constraints)
    constrained.constraints.remove(constrained.constraints[0])
    damaged = addon.execute(candidate_command())
    assert not damaged["ok"] and damaged["error"]["code"] == "candidate_integrity", damaged
    rig.location.x += 0.1
    rejected = addon.execute(candidate_command())
    assert not rejected["ok"] and rejected["error"]["code"] == "candidate_integrity", rejected
    assert set(bpy.data.objects) == objects_after
    print("RS_FIT_CANDIDATE_RESULT " + json.dumps({
        "ok": True, "host": bpy.app.version_string, "generated_bones": result["bones"],
        "rollback_generation": True, "rollback_commit": True, "source_untouched": True,
        "nonuniform_rotated_anchor": True, "scene_units": 0.01, "cursor_restored": True,
        "reuse_integrity": True, "save_reopen_reuse": True}))


if __name__ == "__main__":
    main()

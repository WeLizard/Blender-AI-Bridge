"""Headless Blender smoke of the complete, read-only human fit preview."""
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
    body.rotation_euler.z = 0.4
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
    assert all(abs(a - b) < 1e-7 for a, b in zip(
        fit["joint_world"]["pelvis"], expected_pelvis))
    assert not fit["candidate_generated"] and not fit["weights_verified"]
    assert before_objects == set(bpy.data.objects)
    assert geometry == [tuple(vertex.co) for vertex in mesh.vertices]
    assert before_revision == read()["profile"]["revision"]
    print("RS_FIT_PREVIEW_RESULT " + json.dumps({
        "ok": True, "host": bpy.app.version_string, "roles": len(coords),
        "bound_slots": len(bindings["assigned"]), "source_untouched": True}))


if __name__ == "__main__":
    main()

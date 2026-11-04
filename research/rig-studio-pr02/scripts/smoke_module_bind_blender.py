"""Isolated host smoke for RS3 point-to-module bindings."""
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
    spec = importlib.util.spec_from_file_location("rs_bind_smoke", root / "__init__.py",
                                               submodule_search_locations=[str(root)])
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    addon.register()
    assert hasattr(bpy.ops.rig_studio, "bind_joint")
    scene = bpy.data.scenes.new("RS3 point binding")
    bpy.context.window.scene = scene
    mesh = bpy.data.meshes.new("Body")
    mesh.from_pydata([(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (0, 2)], [], [])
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

    cid = run({"command": "profile.create", "name": "RS3 host"})["character_id"]

    def read():
        return run({"command": "profile.read", "character_id": cid})

    def cmd(op, **fields):
        state = read()
        return {"command": op, "character_id": cid,
                "expected_revision": state["profile"]["revision"],
                "expected_scene_token": state["scene_token"], **fields}

    run(cmd("model.register", roles=[{"name": body.name, "role": "body"}]))
    before_vertices = [tuple(vertex.co) for vertex in mesh.vertices]
    before_objects = set(bpy.data.objects)
    left = run(cmd("landmark.add", name="Левый локоть", role="elbow.L",
                   position=list(body.matrix_world @ Vector((0.8, 0, 1.3)))))
    left_id = next(iter(left["profile"]["landmarks"]))
    right = run(cmd("landmark.add", name="Правый локоть", role="elbow.R",
                    position=list(body.matrix_world @ Vector((-0.8, 0, 1.3)))))
    right_id = next(key for key in right["profile"]["landmarks"] if key != left_id)
    run(cmd("module.template.apply", template_id="human"))
    profile = read()["profile"]
    arm = next(row for row in profile["modules"].values() if row["name"] == "Arm.L.1")
    invalid = cmd("module.bind", module_id=arm["id"], slot="elbow", landmark_id=right_id)
    state_before = scene.rig_studio_profiles
    result = addon.execute(invalid)
    assert not result["ok"] and result["error"]["code"] == "landmark_role", result
    assert scene.rig_studio_profiles == state_before
    valid = cmd("module.bind", module_id=arm["id"], slot="elbow", landmark_id=left_id)
    bound = run(valid)
    assert bound["profile"]["modules"][arm["id"]]["landmark_refs"]["elbow"] == left_id
    assert not bound["module_report"]["anatomy_verified"]
    assert not bound["module_report"]["rig_generated"]
    auto_preview = run(cmd("module.auto_bind.preview"))
    assert auto_preview["assigned"] and auto_preview["modules"][arm["id"]][
        "landmark_refs"]["elbow"] == left_id
    auto_bound = run(cmd("module.auto_bind.apply"))
    assert auto_bound["assigned"] == auto_preview["assigned"]
    assert auto_bound["profile"]["modules"][arm["id"]]["landmark_refs"]["elbow"] == left_id
    fit = run(cmd("rig.fit.preview"))
    assert not fit["ready_for_candidate"] and fit["candidate_generated"] is False
    assert "pelvis" in fit["missing_roles"] and "elbow.L" not in fit["missing_roles"]
    assert read()["profile"]["revision"] == auto_bound["profile"]["revision"]
    assert before_objects == set(bpy.data.objects)
    assert before_vertices == [tuple(vertex.co) for vertex in mesh.vertices]
    print("RS_MODULE_BIND_RESULT " + json.dumps({"ok": True, "host": bpy.app.version_string,
          "revision": auto_bound["profile"]["revision"], "source_untouched": True}))


if __name__ == "__main__":
    main()

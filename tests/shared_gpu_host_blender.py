"""Factory Blender host used by the S2 installed-package MCP harness."""
from __future__ import annotations

import json
import os
import sys
import time
import tempfile
import subprocess
import tomllib
from pathlib import Path

import bpy
import addon_utils


def fixture_fingerprint() -> dict:
    objects = []
    for obj in sorted(bpy.data.objects, key=lambda item: item.name):
        entry = {
            "name": obj.name,
            "type": obj.type,
            "location": list(obj.location),
            "rotation_euler": list(obj.rotation_euler),
            "scale": list(obj.scale),
            "data": obj.data.name if obj.data else None,
            "materials": [slot.material.name if slot.material else None for slot in obj.material_slots],
            "modifiers": [
                {"type": modifier.type,
                 "object": modifier.object.name if getattr(modifier, "object", None) else None}
                for modifier in obj.modifiers
            ],
            "shape_keys": [],
        }
        if obj.type == "MESH":
            entry["vertices"] = [list(vertex.co) for vertex in obj.data.vertices]
            entry["polygons"] = [list(poly.vertices) for poly in obj.data.polygons]
            if obj.data.shape_keys:
                entry["shape_keys"] = [
                    {"name": key.name, "value": key.value,
                     "coordinates": [list(point.co) for point in key.data]}
                    for key in obj.data.shape_keys.key_blocks
                ]
        if obj.type == "ARMATURE":
            entry["bones"] = [bone.name for bone in obj.data.bones]
        animation = obj.animation_data
        entry["action"] = animation.action.name if animation and animation.action else None
        objects.append(entry)
    return {
        "filepath": bpy.data.filepath,
        "dirty": bool(bpy.data.is_dirty),
        "scene": bpy.context.scene.name if bpy.context.scene else None,
        "frame": bpy.context.scene.frame_current if bpy.context.scene else None,
        "objects": objects,
        "materials": [
            {"name": item.name, "use_nodes": item.use_nodes,
             "nodes": sorted(node.bl_idname for node in item.node_tree.nodes) if item.use_nodes else [],
             "links": sorted((link.from_node.bl_idname, link.from_socket.name,
                               link.to_node.bl_idname, link.to_socket.name)
                              for link in item.node_tree.links) if item.use_nodes else []}
            for item in sorted(bpy.data.materials, key=lambda value: value.name)
        ],
        "images": [
            {"name": item.name, "size": list(item.size),
             "packed": bool(item.packed_file or item.packed_files),
             "pixels": list(item.pixels[:]) if item.size[0] * item.size[1] <= 64 else []}
            for item in sorted(bpy.data.images, key=lambda value: value.name)
            if item.source == "GENERATED"
        ],
        "actions": sorted(item.name for item in bpy.data.actions),
    }


def create_fixture() -> dict:
    """Build a disposable, unsaved rig/material/shape-key scene in factory Blender."""
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(location=(3.25, 0, 0))
    cube = bpy.context.object
    cube.name = "S2Cube"
    cube.shape_key_add(name="Basis")
    cube.shape_key_add(name="Smile")
    cube.data.shape_keys.key_blocks["Smile"].data[0].co.z += 0.2
    cube.vertex_groups.new(name="Root").add(list(range(len(cube.data.vertices))), 1.0, "REPLACE")

    image = bpy.data.images.new("S2PackedImage", width=2, height=2, alpha=True)
    image.pixels = [0.2, 0.65, 0.9, 1.0] * 4
    image.pack()
    material = bpy.data.materials.new("S2Material")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    principled = next(node for node in nodes if node.type == "BSDF_PRINCIPLED")
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = image
    material.node_tree.links.new(texture.outputs["Color"], principled.inputs["Base Color"])
    cube.data.materials.append(material)

    arm_data = bpy.data.armatures.new("S2RigData")
    armature = bpy.data.objects.new("S2Rig", arm_data)
    bpy.context.scene.collection.objects.link(armature)
    bpy.context.view_layer.objects.active = armature
    armature.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = arm_data.edit_bones[0] if arm_data.edit_bones else arm_data.edit_bones.new("Root")
    bone.name = "Root"
    bone.head = (0, 0, 0)
    bone.tail = (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    modifier = cube.modifiers.new("S2Armature", "ARMATURE")
    modifier.object = armature

    marker = bpy.data.objects.new("S2AnimatedMarker", None)
    bpy.context.scene.collection.objects.link(marker)
    marker.location.x = 1
    marker.keyframe_insert(data_path="location", frame=1)
    marker.location.x = 2
    marker.keyframe_insert(data_path="location", frame=2)
    bpy.context.scene.frame_set(1)
    bpy.context.view_layer.update()
    return {
        "cube": cube.name,
        "rig": armature.name,
        "bone": "Root",
        "shape_key": "Smile",
        "material": material.name,
        "packed_image": image.name,
        "animated_marker": marker.name,
    }


def main() -> None:
    run_root, addon_root = map(lambda p: Path(p).resolve(), sys.argv[sys.argv.index("--") + 1:][:2])
    assert bpy.app.background and not bpy.data.filepath
    assert run_root.drive.upper() == "F:"
    tempfile.tempdir = os.environ["TEMP"]
    for key, relative in {
        "BLENDER_USER_CONFIG": "config", "BLENDER_USER_SCRIPTS": "scripts",
        "BLENDER_USER_DATAFILES": "datafiles", "BLENDER_USER_EXTENSIONS": "extensions",
        "APPDATA": "appdata", "LOCALAPPDATA": "localappdata", "USERPROFILE": "userprofile",
        "BLENDER_AI_BRIDGE_SLOT_ROOT": "slot-data", "BLENDER_AI_BRIDGE_CANDIDATE_ROOT": "candidate-data",
        "TEMP": "tmp", "TMP": "tmp", "TMPDIR": "tmp",
    }.items():
        assert Path(os.environ[key]).resolve() == run_root / relative, key
    assert Path(bpy.utils.user_resource("CONFIG", create=False)).resolve() == run_root / "config"
    # Assert the real product child launch without modifying its command/environment.
    original_popen = subprocess.Popen
    owned_children = []
    class AuditedPopen(original_popen):
        def __init__(self, command, *args, **kwargs):
            if str(bpy.app.binary_path).casefold() == str(command[0]).casefold():
                for flag in ("--background", "--factory-startup", "--disable-autoexec"):
                    assert flag in command, command
                index = command.index("--python-exit-code")
                assert command[index + 1] == "1"
                child_env = kwargs["env"]
                private = Path(kwargs["cwd"]).resolve()
                assert private.is_relative_to(run_root / "slot-data" / "work")
                for key in ("BLENDER_USER_CONFIG", "BLENDER_USER_SCRIPTS", "BLENDER_USER_DATAFILES",
                            "BLENDER_USER_EXTENSIONS", "APPDATA", "LOCALAPPDATA", "USERPROFILE",
                            "BLENDER_AI_BRIDGE_CANDIDATE_ROOT", "BLENDER_AI_BRIDGE_OPERATIONS_LOG", "TEMP", "TMP"):
                    assert Path(child_env[key]).resolve().is_relative_to(private), key
                print(json.dumps({"marker": "GPU_CHILD_COMMAND", "command": command,
                                  "roots": {k: child_env[k] for k in child_env if k.startswith("BLENDER_USER_") or k in
                                            ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP")}}), flush=True)
            super().__init__(command, *args, **kwargs)
            owned_children.append(self)
    subprocess.Popen = AuditedPopen
    fixture = create_fixture()
    baseline = fixture_fingerprint()
    (run_root / "source-before.json").write_text(json.dumps(baseline, sort_keys=True), encoding="utf-8")
    manifest = tomllib.loads((addon_root / "blender_manifest.toml").read_text(encoding="utf-8"))
    sys.path.insert(0, str(addon_root.parent))
    addon_utils.enable("blender_ai_bridge", default_set=False, persistent=False)
    import blender_ai_bridge as addon
    from blender_ai_bridge import execution, server
    from blender_ai_bridge.tools import candidate_tasks, gpu_config, slots
    assert Path(addon.__file__).resolve() == addon_root / "__init__.py"
    assert tuple(addon_utils.module_bl_info(addon)["version"]) == tuple(map(int, manifest["version"].split(".")))
    state = gpu_config.require()
    assert state and not state["error"]
    server.start()
    print(json.dumps({"marker": "GPU_HOST_READY", "pid": os.getpid(), "port": server.STATE["port"],
                      "instance_id": server.STATE["instance_id"], "fixture": fixture,
                      "version": manifest["version"], "addon_path": str(addon_root),
                      "gpu_identity": state["owner"].identity}), flush=True)
    try:
        while not (run_root / "stop").exists():
            execution.pump_once()
            candidate_tasks.tick()
            request = run_root / "fingerprint-request"
            if request.exists():
                current = fixture_fingerprint()
                (run_root / "source-check.json").write_text(json.dumps(current, sort_keys=True), encoding="utf-8")
                request.unlink()
            time.sleep(0.01)
    finally:
        retained = list(slots.MANAGER.active.values()) if slots.MANAGER else []
        addon_utils.disable("blender_ai_bridge", default_set=False)
        readers_stopped = all(not item["reader"].is_alive() for item in retained)
        final = fixture_fingerprint()
        (run_root / "source-after.json").write_text(json.dumps(final, sort_keys=True), encoding="utf-8")
        children_exited = all(p.poll() is not None for p in owned_children)
        print(json.dumps({"marker": "GPU_HOST_STOPPED", "pid": os.getpid(),
                          "source_unchanged": baseline == final, "children_exited": children_exited,
                          "manager_stopped": slots.MANAGER is None, "readers_stopped": readers_stopped}), flush=True)
        assert baseline == final and children_exited and readers_stopped
        subprocess.Popen = original_popen


if __name__ == "__main__":
    main()

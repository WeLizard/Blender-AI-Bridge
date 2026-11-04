# SPDX-License-Identifier: GPL-3.0-or-later
"""Actual Blender exporter fixture; run only in disposable background Blender.

All generated artifacts stay under this repository on F:. No live scene use.
"""
import json
import math
from pathlib import Path
import shutil
import sys
import uuid

import bpy

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))
from blender_ai_bridge.tools.glb_character import ARKIT52_CHANNELS, inspect_glb_character


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    arm = bpy.data.armatures.new("FixtureRig")
    rig = bpy.data.objects.new("FixtureRig", arm)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = arm.edit_bones.new("Face")
    bone.head, bone.tail = (0, 0, 0), (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    mesh = bpy.data.meshes.new("FixtureFace")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    face = bpy.data.objects.new("FixtureFace", mesh)
    bpy.context.scene.collection.objects.link(face)
    face.parent = rig
    face.vertex_groups.new(name="Face").add([0, 1, 2], 1.0, "REPLACE")
    face.modifiers.new("Skin", "ARMATURE").object = rig
    mesh.materials.append(bpy.data.materials.new("FixtureMaterial"))
    uv = mesh.uv_layers.new(name="UVMap")
    for loop, value in zip(uv.data, [(0, 0), (1, 0), (0, 1)]):
        loop.uv = value
    face.shape_key_add(name="Basis", from_mix=False)
    for i, name in enumerate(ARKIT52_CHANNELS):
        key = face.shape_key_add(name=name, from_mix=False)
        key.data[0].co.z += (i + 1) * 0.01
    directory = PROJECT / ".test-tmp" / ("glb-blender-" + uuid.uuid4().hex)
    directory.mkdir(parents=True)
    try:
        path = directory / "exported-character.glb"
        result = bpy.ops.export_scene.gltf(filepath=str(path), export_format="GLB", export_animations=False)
        assert result == {"FINISHED"}, result
        before = (len(bpy.data.objects), len(bpy.data.meshes), tuple(k.value for k in face.data.shape_keys.key_blocks), bpy.context.scene.frame_current)
        response = inspect_glb_character(str(path))
        assert not response["isError"], response
        data = response["structuredContent"]["data"]
        assert data["export_verdict"] == "pass", json.dumps(data)
        assert data["verdict"] == "unverified", data
        assert len(data["channels"]) == 52, data
        assert next(check for check in data["checks"] if check["id"] == "uv_material_retention")["verdict"] == "pass", data
        assert before == (len(bpy.data.objects), len(bpy.data.meshes), tuple(k.value for k in face.data.shape_keys.key_blocks), bpy.context.scene.frame_current)
        # This fixture additionally characterizes a real native roundtrip. The
        # inspector itself neither imports an asset nor certifies this behavior.
        existing = set(bpy.data.objects)
        imported = bpy.ops.import_scene.gltf(filepath=str(path))
        assert imported == {"FINISHED"}, imported
        added = set(bpy.data.objects) - existing
        # Native glTF import may also create an Icosphere bone display helper.
        imported_faces = [obj for obj in added if obj.type == "MESH" and obj.data.shape_keys]
        assert len(imported_faces) == 1, added
        imported_face = imported_faces[0]
        imported_uv = imported_face.data.uv_layers.active
        assert imported_uv and len(imported_uv.data) == len(imported_face.data.loops), "Native reimport lost UV coordinates"
        assert all(math.isfinite(value) for loop in imported_uv.data for value in loop.uv), "Native reimport has nonfinite UV coordinates"
        assert all(polygon.material_index < len(imported_face.material_slots)
                   and imported_face.material_slots[polygon.material_index].material is not None
                   for polygon in imported_face.data.polygons), "Native reimport lost assigned material"
        imported_keys = imported_face.data.shape_keys.key_blocks
        assert set(ARKIT52_CHANNELS).issubset(imported_keys.keys()), imported_keys.keys()
        assert len(imported_keys) == 53, imported_keys.keys()
        imported_rigs = [modifier.object for modifier in imported_face.modifiers if modifier.type == "ARMATURE"]
        assert len(imported_rigs) == 1 and imported_rigs[0] in added, imported_rigs
        bone_names = set(imported_rigs[0].data.bones.keys())
        skin_groups = {group.index for group in imported_face.vertex_groups if group.name in bone_names}
        assert all(any(item.group in skin_groups and item.weight > 0 for item in vertex.groups)
                   for vertex in imported_face.data.vertices), "Native reimport lost skin weights"
        print("GLB_CHARACTER_BLENDER_OK", bpy.app.version_string, len(data["channels"]), "channels; export pass; delivery unverified")
        print("GLB_CHARACTER_NATIVE_ROUNDTRIP_OK", len(imported_keys) - 1, "keys; joint-linked skin weights, UV and material preserved")
    finally:
        shutil.rmtree(directory)


main()

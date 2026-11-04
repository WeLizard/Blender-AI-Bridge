# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for rest-vs-pose deformation evidence."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    armature = bpy.data.armatures.new("DeformRig")
    rig = bpy.data.objects.new("DeformRig", armature)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    bone = armature.edit_bones.new("Bone")
    bone.head = (0, 0, 0)
    bone.tail = (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")

    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 1))
    mesh_obj = bpy.context.active_object
    mesh_obj.name = "DeformMesh"
    mesh_obj.parent = rig
    modifier = mesh_obj.modifiers.new("Armature", "ARMATURE")
    modifier.object = rig
    group = mesh_obj.vertex_groups.new(name="Bone")
    group.add(list(range(len(mesh_obj.data.vertices))), 1.0, "REPLACE")

    rig.pose.bones["Bone"].rotation_mode = "XYZ"
    rig.pose.bones["Bone"].rotation_euler[2] = 0.6
    bpy.context.view_layer.update()
    frame_before = bpy.context.scene.frame_current
    pose_position_before = armature.pose_position
    active_before = bpy.context.view_layer.objects.active.name
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)

    result, data = call("inspect_deformation", {"rig_id": "DeformRig", "frame": 3})
    payload = data.get("data") or {}
    mesh_entry = (payload.get("meshes") or [{}])[0]
    checks = {}
    checks["success"] = not result.get("isError") and data.get("status") == "complete"
    checks["deformed"] = (
        mesh_entry.get("object") == "DeformMesh"
        and mesh_entry.get("topology_match") is True
        and mesh_entry.get("moved_vertices", 0) > 0
        and mesh_entry.get("max_displacement", 0.0) > 0.0
        and mesh_entry.get("mean_displacement", 0.0) > 0.0
    )
    checks["restored"] = (
        bpy.context.scene.frame_current == frame_before
        and armature.pose_position == pose_position_before
        and bpy.context.view_layer.objects.active.name == active_before
        and sorted(obj.name for obj in bpy.context.selected_objects) == selected_before
    )

    rig.pose.bones["Bone"].rotation_euler[2] = 0.0
    bpy.context.view_layer.update()
    rest_result, rest_data = call("inspect_deformation", {"rig_id": "DeformRig"})
    rest_entry = ((rest_data.get("data") or {}).get("meshes") or [{}])[0]
    checks["rest_zero"] = (
        not rest_result.get("isError")
        and rest_entry.get("moved_vertices") == 0
        and rest_entry.get("max_displacement") == 0.0
    )

    missing_result, missing = call("inspect_deformation", {"rig_id": "NoSuchRig"})
    checks["missing_rig"] = missing_result.get("isError") is True and code(missing) == "RIG_NOT_FOUND"
    checks["no_mutation"] = (
        len(bpy.context.scene.objects) == 2
        and mesh_obj.parent is rig
        and armature.pose_position == pose_position_before
    )

    print(json.dumps({"checks": checks, "mesh": mesh_entry, "restored": checks["restored"]}, indent=2))
    print("DEFORMATION_OK" if all(checks.values()) else "DEFORMATION_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

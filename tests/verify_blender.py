"""Headless acceptance for verify_geometry: measured-vs-expected verdicts, read-only.

Run: BLENDER_USER_CONFIG=<tmp> blender -b --disable-autoexec --python-exit-code 1 \
     --python tests/verify_blender.py
"""
import json
import sys
from pathlib import Path

import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))


def call(arguments):
    from blender_ai_bridge.tools import verify
    return verify.verify_geometry(**arguments)


def result_of(payload, kind, obj=None):
    for item in payload["results"]:
        if item["kind"] == kind and (obj is None or item["object"] == obj):
            return item
    raise AssertionError(f"missing result {kind} {obj}")


def main():
    from blender_ai_bridge import revision_context
    revision_context.initialize("verify-test-epoch")

    bpy.ops.mesh.primitive_cube_add(size=2, location=(1, 0, 0))
    cube = bpy.context.active_object
    cube.name = "VerifyCube"
    bpy.ops.mesh.primitive_uv_sphere_add(radius=1, location=(6, 0, 0))
    sphere = bpy.context.active_object
    sphere.name = "VerifySphere"

    checks = {}
    payload = call({
        "checks": [
            {"kind": "dimensions", "object": "VerifyCube", "expected": [2, 2, 2], "tolerance": 1e-4},
            {"kind": "dimensions", "object": "VerifyCube", "expected": [3, 3, 3], "tolerance": 1e-4},
            {"kind": "location", "object": "VerifyCube", "expected": [1, 0, 0], "tolerance": 1e-4},
            {"kind": "volume", "object": "VerifyCube", "expected": 8.0, "tolerance": 1e-3},
            {"kind": "closed", "object": "VerifyCube", "expected": True},
            {"kind": "manifold", "object": "VerifyCube", "expected": 0},
            {"kind": "counts", "object": "VerifyCube", "expected": {"verts": 8, "polys": 6}},
            {"kind": "counts", "object": "VerifySphere", "expected": {"verts": 8}},
        ],
    })
    checks["overall_failed_when_any_fails"] = payload["passed"] is False
    dims = [item for item in payload["results"] if item["kind"] == "dimensions"]
    checks["dimensions_pass_and_fail"] = [item["passed"] for item in dims] == [True, False]
    checks["dimensions_measured"] = all(abs(a - b) < 1e-4 for a, b in zip(dims[0]["measured"], [2, 2, 2]))
    checks["location_pass"] = result_of(payload, "location")["passed"] is True
    checks["volume_pass"] = result_of(payload, "volume")["passed"] is True
    checks["closed_pass"] = result_of(payload, "closed")["passed"] is True
    checks["manifold_pass"] = result_of(payload, "manifold")["passed"] is True
    counts = [item for item in payload["results"] if item["kind"] == "counts"]
    checks["counts_pass_and_fail"] = [item["passed"] for item in counts] == [True, False]
    checks["revision_present"] = isinstance(payload["scene_revision"], str)

    open_mesh = bpy.data.meshes.new("VerifyOpen")
    open_mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [(0, 1), (1, 2), (2, 3), (3, 0)], [(0, 1, 2, 3)])
    open_obj = bpy.data.objects.new("VerifyOpen", open_mesh)
    bpy.context.scene.collection.objects.link(open_obj)
    payload = call({"checks": [
        {"kind": "closed", "object": "VerifyOpen", "expected": True},
        {"kind": "manifold", "object": "VerifyOpen", "expected": 0},
    ]})
    checks["open_plane_not_closed"] = result_of(payload, "closed")["passed"] is False
    checks["open_plane_boundary_reported"] = result_of(payload, "manifold")["measured"]["boundary_edges"] == 4

    arm = bpy.data.armatures.new("VerifyArm")
    arm_obj = bpy.data.objects.new("VerifyArm", arm)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bone = arm.edit_bones.new("Bone")
    bone.head = (0, 0, 0)
    bone.tail = (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.context.view_layer.objects.active = cube
    cube.parent = arm_obj
    mod = cube.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_obj
    group = cube.vertex_groups.new(name="Bone")
    group.add(list(range(8)), 0.5, "REPLACE")
    payload = call({"checks": [{"kind": "weights_gltf", "object": "VerifyCube"}]})
    item = result_of(payload, "weights_gltf")
    checks["raw_half_weights_fail"] = item["passed"] is False
    checks["raw_sum_deviation_measured"] = abs(item["measured"]["max_sum_deviation"] - 0.5) < 1e-6
    for vertex in cube.data.vertices:
        for element in vertex.groups:
            group.add([vertex.index], 1.0, "REPLACE")
    payload = call({"checks": [{"kind": "weights_gltf", "object": "VerifyCube"}]})
    checks["normalized_weights_pass"] = result_of(payload, "weights_gltf")["passed"] is True

    before = (len(bpy.data.objects), tuple(cube.location), tuple(cube.dimensions))
    call({"checks": [{"kind": "dimensions", "object": "VerifyCube", "expected": [2, 2, 2]}]})
    checks["read_only"] = (len(bpy.data.objects), tuple(cube.location), tuple(cube.dimensions)) == before

    print("VERIFY_CHECKS " + json.dumps(checks, sort_keys=True))
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        print("VERIFY_FAIL " + json.dumps(failed))
        sys.exit(1)
    print("VERIFY_OK")


main()
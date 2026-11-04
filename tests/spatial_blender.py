# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for inspect_spatial_constraints."""

import json
import math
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


def same_matrix(first, second, tolerance=1e-5):
    return all(
        abs(first[row][column] - second[row][column]) <= tolerance
        for row in range(4)
        for column in range(4)
    )


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    def cube(name, location):
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
        obj = bpy.context.active_object
        obj.name = name
        return obj

    first = cube("SpatialA", (0, 0, 0))
    second = cube("SpatialB", (0.4, 0, 0))
    third = cube("SpatialC", (3, 0, 0))
    child = cube("SpatialChild", (0, 0, 2))
    child.parent = first
    constraint = second.constraints.new("LIMIT_DISTANCE")
    constraint.name = "DistanceToC"
    constraint.target = third

    checks = {}
    result, data = call(
        "inspect_spatial_constraints",
        {"object_ids": ["SpatialA", "SpatialB", "SpatialC", "SpatialChild"], "tolerance": 0.25, "ground_z": 0.0},
    )
    envelope_data = data.get("data") or {}
    pairs = {tuple(sorted((pair.get("a"), pair.get("b")))): pair for pair in envelope_data.get("pairs", [])}
    checks["success"] = not result.get("isError") and data.get("status") == "complete"
    checks["scope"] = envelope_data.get("scope_count") == 4 and envelope_data.get("pair_count") == 6
    checks["overlap"] = pairs.get(("SpatialA", "SpatialB"), {}).get("relationship") == "overlap"
    checks["separate"] = pairs.get(("SpatialA", "SpatialC"), {}).get("relationship") == "separate"
    checks["parent_child"] = pairs.get(("SpatialA", "SpatialChild"), {}).get("parent_child") is True
    checks["constraint"] = any(
        item.get("name") == "DistanceToC" and item.get("target") == "SpatialC"
        for item in next((entry for entry in envelope_data.get("objects", []) if entry.get("name") == "SpatialB"), {}).get("constraints", [])
    )
    checks["below_ground"] = {item.get("name") for item in envelope_data.get("below_ground", [])} == {"SpatialA", "SpatialB", "SpatialC"}
    checks["relationships"] = envelope_data.get("relationship_counts", {}).get("overlap") == 1

    missing_result, missing = call("inspect_spatial_constraints", {"object_ids": ["SpatialA", "NoSuch"]})
    checks["missing"] = missing_result.get("isError") is True and code(missing) == "OBJECT_NOT_FOUND"

    positions_before = {name: list(bpy.data.objects[name].location) for name in ("SpatialA", "SpatialB", "SpatialC")}
    selected_before = sorted(obj.name for obj in bpy.context.selected_objects)
    active_before = bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None
    move_result, moved = call(
        "move_groups",
        {"groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}], "offset": [0, 2, 0]},
    )
    move_data = moved.get("data") or {}
    checks["move_success"] = (
        not move_result.get("isError")
        and moved.get("status") == "complete"
        and move_data.get("moved_count") == 2
        and abs(bpy.data.objects["SpatialA"].location.y - (positions_before["SpatialA"][1] + 2)) < 1e-6
        and abs(bpy.data.objects["SpatialB"].location.y - (positions_before["SpatialB"][1] + 2)) < 1e-6
        and abs(bpy.data.objects["SpatialC"].location.y - positions_before["SpatialC"][1]) < 1e-6
    )
    checks["move_revision"] = move_data.get("scene_revision_before") != move_data.get("scene_revision_after")
    checks["move_preserves_selection"] = (
        move_data.get("selection_unchanged") is True
        and move_data.get("active_unchanged") is True
        and selected_before == sorted(obj.name for obj in bpy.context.selected_objects)
        and active_before == (bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None)
    )

    stale_result, stale = call(
        "move_groups",
        {"groups": [{"name": "Near", "object_ids": ["SpatialA"]}], "offset": [1, 0, 0], "expected_scene_revision": "bogus"},
    )
    checks["move_stale"] = stale_result.get("isError") is True and code(stale) == "STALE_OBSERVATION"
    checks["move_stale_noop"] = abs(bpy.data.objects["SpatialA"].location.x - positions_before["SpatialA"][0]) < 1e-6

    missing_move_result, missing_move = call(
        "move_groups",
        {"groups": [{"name": "Broken", "object_ids": ["SpatialA", "NoSuch"]}], "offset": [1, 0, 0]},
    )
    checks["move_missing"] = missing_move_result.get("isError") is True and code(missing_move) == "OBJECT_NOT_FOUND"

    restore_result, restore = call(
        "move_groups",
        {"groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}], "offset": [0, -2, 0]},
    )
    checks["move_restore"] = (
        not restore_result.get("isError")
        and abs(bpy.data.objects["SpatialA"].location.y - positions_before["SpatialA"][1]) < 1e-6
        and abs(bpy.data.objects["SpatialB"].location.y - positions_before["SpatialB"][1]) < 1e-6
    )

    basis_before = {
        name: bpy.data.objects[name].matrix_basis.copy() for name in ("SpatialA", "SpatialB")
    }
    rotate_result, rotated = call(
        "move_groups",
        {
            "groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}],
            "rotation": [0, 0, 90],
            "pivot": "origin",
        },
    )
    rotate_data = rotated.get("data") or {}
    rotated_b = bpy.data.objects["SpatialB"]
    rotated_a = bpy.data.objects["SpatialA"]
    checks["rotate_success"] = (
        not rotate_result.get("isError")
        and rotated.get("status") == "complete"
        and rotate_data.get("transformed_count") == 2
        and rotate_data.get("rotation_degrees") == [0.0, 0.0, 90.0]
        and rotate_data.get("pivot") == [0.0, 0.0, 0.0]
        and abs(rotated_b.location.x) < 1e-5
        and abs(rotated_b.location.y - 0.4) < 1e-5
        and abs(rotated_a.rotation_euler.z - math.radians(90)) < 1e-5
    )
    checks["rotate_selection"] = rotate_data.get("selection_unchanged") is True and rotate_data.get("active_unchanged") is True
    restore_rotation_result, _ = call(
        "move_groups",
        {
            "groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}],
            "rotation": [0, 0, -90],
            "pivot": "origin",
        },
    )
    checks["rotate_restore"] = (
        not restore_rotation_result.get("isError")
        and all(same_matrix(bpy.data.objects[name].matrix_basis, basis_before[name]) for name in basis_before)
    )

    scale_result, scaled = call(
        "move_groups",
        {
            "groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}],
            "scale": 2.0,
            "pivot": "origin",
        },
    )
    scale_data = scaled.get("data") or {}
    debug_b = bpy.data.objects["SpatialB"]
    scale_after = next(
        (entry.get("after", {}) for entry in scale_data.get("groups", []) if entry.get("name") == "Near"),
        {},
    )
    checks["scale_success"] = (
        not scale_result.get("isError")
        and scaled.get("status") == "complete"
        and scale_data.get("scale") == 2.0
        and (scale_after.get("SpatialB") or {}).get("location") == [0.8, 0.0, 0.0]
        and (scale_after.get("SpatialB") or {}).get("scale") == [2.0, 2.0, 2.0]
        and all(abs(value - 2.0) < 1e-5 for value in debug_b.scale)
        and scale_data.get("constrained_objects") == ["SpatialB"]
    )
    restore_scale_result, _ = call(
        "move_groups",
        {
            "groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}],
            "scale": 0.5,
            "pivot": "origin",
        },
    )
    checks["scale_restore"] = (
        not restore_scale_result.get("isError")
        and all(same_matrix(bpy.data.objects[name].matrix_basis, basis_before[name]) for name in basis_before)
    )

    stale_rotate_result, stale_rotate = call(
        "move_groups",
        {
            "groups": [{"name": "Near", "object_ids": ["SpatialA", "SpatialB"]}],
            "rotation": [0, 0, 45],
            "pivot": "origin",
            "expected_scene_revision": "bogus",
        },
    )
    checks["rotate_stale"] = (
        stale_rotate_result.get("isError") is True and code(stale_rotate) == "STALE_OBSERVATION"
    )
    checks["rotate_stale_noop"] = all(
        same_matrix(bpy.data.objects[name].matrix_basis, basis_before[name]) for name in basis_before
    )

    bpy.ops.object.empty_add(location=(0, 0, 0))
    shear_parent = bpy.context.active_object
    shear_parent.name = "SpatialShearParent"
    shear_parent.scale = (2.0, 1.0, 1.0)
    shear_child = cube("SpatialShearChild", (1, 0, 0))
    shear_child.parent = shear_parent
    shear_basis = shear_child.matrix_basis.copy()
    shear_result, shear = call(
        "move_groups",
        {
            "groups": [{"name": "Shear", "object_ids": ["SpatialShearChild"]}],
            "rotation": [0, 0, 45],
            "pivot": "origin",
        },
    )
    shear_details = ((shear.get("errors") or [{}])[0].get("details") or {})
    checks["shear_refused"] = (
        shear_result.get("isError") is True
        and code(shear) == "CAPABILITY_UNAVAILABLE"
        and same_matrix(shear_child.matrix_basis, shear_basis)
        and shear_details.get("rolled_back") is True
        and shear_details.get("objects") == ["SpatialShearChild"]
    )
    bpy.data.objects.remove(shear_child, do_unlink=True)
    bpy.data.objects.remove(shear_parent, do_unlink=True)

    group_result, groups = call(
        "measure_groups",
        {
            "groups": [
                {"name": "Near", "object_ids": ["SpatialA", "SpatialB"]},
                {"name": "Far", "object_ids": ["SpatialC"]},
            ],
            "tolerance": 0.25,
        },
    )
    group_data = groups.get("data") or {}
    near = next((entry for entry in group_data.get("groups", []) if entry.get("name") == "Near"), {})
    far = next((entry for entry in group_data.get("groups", []) if entry.get("name") == "Far"), {})
    group_pairs = {tuple(sorted((pair.get("a"), pair.get("b")))): pair for pair in group_data.get("pairs", [])}
    checks["groups_success"] = not group_result.get("isError") and groups.get("status") == "complete"
    checks["groups_bounds"] = (
        near.get("object_count") == 2
        and far.get("object_count") == 1
        and near.get("bounds", {}).get("min", [0, 0, 0])[0] == -0.5
        and far.get("bounds", {}).get("max", [0, 0, 0])[0] == 3.5
    )
    checks["groups_pair"] = group_pairs.get(("Far", "Near"), {}).get("relationship") == "separate"

    partial_result, partial = call(
        "measure_groups",
        {"groups": [{"name": "Broken", "object_ids": ["SpatialA", "NoSuch"]}]},
    )
    partial_data = partial.get("data") or {}
    checks["groups_missing_partial"] = (
        not partial_result.get("isError")
        and partial.get("status") == "partial"
        and partial_data.get("missing", {}).get("Broken") == ["NoSuch"]
        and partial_data.get("groups", [{}])[0].get("object_count") == 1
    )
    checks["no_mutation"] = (
        len(bpy.context.scene.objects) == 4
        and len(second.constraints) == 1
        and child.parent is first
    )

    print(json.dumps({"checks": checks, "positions": {name: list(bpy.data.objects[name].location) for name in ("SpatialA", "SpatialB")}, "before": positions_before, "spatial": {k: envelope_data.get(k) for k in ("scope_count", "pair_count", "relationship_counts", "below_ground")}}, indent=2))
    print("SPATIAL_OK" if all(checks.values()) else "SPATIAL_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

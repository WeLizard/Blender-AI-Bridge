# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for inspect_mesh_seams and inspect_uv_map."""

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


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    obj = bpy.context.active_object
    obj.name = "InspectCube"
    mesh = obj.data
    while mesh.uv_layers:
        mesh.uv_layers.remove(mesh.uv_layers[0])
    uv = mesh.uv_layers.new(name="UVMap")
    square = [(0.0, 0.0), (0.1, 0.0), (0.1, 0.1), (0.0, 0.1)]
    for polygon in mesh.polygons:
        offset = 0.15 * polygon.index
        for corner, loop_index in enumerate(polygon.loop_indices):
            uv.data[loop_index].uv = (square[corner][0] + offset, square[corner][1] + offset)
    flat = mesh.uv_layers.new(name="Flat")
    for loop in mesh.loops:
        flat.data[loop.index].uv = (0.0, 0.0)
    mesh.uv_layers.active_index = 0
    mesh.edges[0].use_seam = True
    mesh.edges[1].use_seam = True

    checks = {}
    seam_result, seams = call("inspect_mesh_seams", {"object_id": "InspectCube"})
    checks["seam_success"] = not seam_result.get("isError")
    checks["seam_counts"] = (
        seams.get("counts", {}).get("seam_edges") == 2
        and seams.get("counts", {}).get("boundary_edges") == 0
        and seams.get("counts", {}).get("nonmanifold_edges") == 0
        and seams.get("counts", {}).get("uv_seam_edges") == 12
    )
    checks["seam_by_layer"] = seams.get("counts", {}).get("uv_seam_edges_by_layer") == {"UVMap": 12, "Flat": 0}
    checks["seam_flagged"] = seams.get("flagged_edge_count") == 12 and seams.get("truncated") is False

    seam_selected, selected = call("inspect_mesh_seams", {"object_id": "InspectCube", "uv_set": "UVMap"})
    checks["seam_uv_set"] = (
        not seam_selected.get("isError")
        and selected.get("uv_layers") == ["UVMap"]
        and selected.get("counts", {}).get("uv_seam_edges_by_layer") == {"UVMap": 12}
    )

    uv_result, uv_data = call("inspect_uv_map", {"object_id": "InspectCube"})
    layers = {layer["name"]: layer for layer in uv_data.get("layers", [])}
    checks["uv_success"] = not uv_result.get("isError") and uv_data.get("uv_layers") == ["UVMap", "Flat"]
    bounds = layers.get("UVMap", {}).get("bounds", {})
    checks["uv_bounds"] = (
        bounds.get("min") == [0.0, 0.0]
        and abs(bounds.get("max", [0.0, 0.0])[0] - 0.85) < 1e-5
        and abs(bounds.get("max", [0.0, 0.0])[1] - 0.85) < 1e-5
    )
    checks["uv_area"] = (
        abs(layers.get("UVMap", {}).get("uv_area", 0.0) - 0.06) < 1e-6
        and layers.get("UVMap", {}).get("island_count") == 6
        and layers.get("UVMap", {}).get("degenerate_polygons") == 0
        and layers.get("UVMap", {}).get("outside_unit_square_polygons") == 0
        and layers.get("UVMap", {}).get("uv_seam_edges") == 12
    )
    checks["uv_flat"] = (
        layers.get("Flat", {}).get("island_count") == 1
        and layers.get("Flat", {}).get("uv_area") == 0.0
        and layers.get("Flat", {}).get("degenerate_polygons") == 6
        and layers.get("Flat", {}).get("uv_seam_edges") == 0
    )
    checks["uv_active"] = uv_data.get("active_uv") == "UVMap"
    checks["uv_ratio"] = abs(layers.get("UVMap", {}).get("uv_area_ratio", 0.0) - 0.06 / 6.0) < 1e-6

    uv_selected, uv_selected_data = call("inspect_uv_map", {"object_id": "InspectCube", "uv_set": "Flat"})
    checks["uv_selected"] = (
        not uv_selected.get("isError")
        and uv_selected_data.get("uv_layers") == ["Flat"]
        and uv_selected_data.get("layers", [{}])[0].get("island_count") == 1
    )
    missing_uv, missing_uv_data = call("inspect_uv_map", {"object_id": "InspectCube", "uv_set": "Missing"})
    checks["uv_missing_error"] = missing_uv.get("isError") is True and "not found" in str(missing_uv_data.get("error", ""))

    missing, missing_data = call("inspect_mesh_seams", {"object_id": "NoSuchObject"})
    checks["object_error"] = missing.get("isError") is True and "not found" in str(missing_data.get("error", ""))

    empty_mesh = bpy.data.meshes.new("EmptyMesh")
    empty = bpy.data.objects.new("EmptyMeshObject", empty_mesh)
    bpy.context.scene.collection.objects.link(empty)
    empty_seams, empty_seam_data = call("inspect_mesh_seams", {"object_id": "EmptyMeshObject"})
    empty_uv, empty_uv_data = call("inspect_uv_map", {"object_id": "EmptyMeshObject"})
    checks["empty_mesh"] = (
        not empty_seams.get("isError")
        and empty_seam_data.get("counts", {}).get("edges") == 0
        and empty_uv.get("isError") is True
        and "no UV layers" in str(empty_uv_data.get("error", ""))
    )

    preserve_modifier = obj.modifiers.new("PreserveTopology", "SIMPLE_DEFORM")
    preserve_modifier.deform_method = "TWIST"
    preserve_modifier.angle = 0.4
    preserve_result, preserved = call("inspect_evaluated_mesh", {"object_id": "InspectCube"})
    checks["evaluated_index_preserved"] = (
        not preserve_result.get("isError")
        and preserved.get("source_mapping") == "index_preserved"
        and preserved.get("seam_flags_available") is True
        and preserved.get("source_surface_map") is None
        and preserved.get("authored_counts", {}).get("edges") == 12
        and preserved.get("counts", {}).get("edges") == 12
        and preserved.get("counts", {}).get("polygons") == 6
    )
    obj.modifiers.remove(preserve_modifier)

    modifier = obj.modifiers.new("EvaluatedTest", "SUBSURF")
    modifier.levels = 1
    modifier.render_levels = 1
    evaluated_result, evaluated = call("inspect_evaluated_mesh", {"object_id": "InspectCube"})
    source_map = evaluated.get("source_surface_map") or {}
    checks["evaluated_mesh"] = (
        not evaluated_result.get("isError")
        and evaluated.get("evaluated") is True
        and evaluated.get("counts", {}).get("edges", 0) > 12
        and evaluated.get("counts", {}).get("polygons", 0) > 6
        and "UVMap" in (evaluated.get("uv_layers") or [])
        and bool(evaluated.get("uv_stats"))
        and evaluated.get("source_mapping") == "unavailable"
        and source_map.get("method") == "nearest_authored_surface"
        and source_map.get("exact") is False
        and source_map.get("available") is True
        and source_map.get("space") == "object_local"
        and source_map.get("sampled_vertices", 0) > 0
        and source_map.get("total_vertices") == evaluated.get("counts", {}).get("vertices")
        and (source_map.get("distance") or {}).get("max", 0) > 0
        and bool(source_map.get("samples"))
        and bool(source_map.get("samples", [{}])[0].get("source_vertices"))
    )
    disabled_result, disabled = call(
        "inspect_evaluated_mesh", {"object_id": "InspectCube", "source_map_sample": 0}
    )
    checks["evaluated_no_map"] = (
        not disabled_result.get("isError")
        and disabled.get("source_mapping") == "unavailable"
        and disabled.get("source_surface_map") is None
    )
    obj.modifiers.remove(modifier)

    first_uv = mesh.uv_layers["UVMap"].data[0].uv
    checks["no_mutation"] = (
        abs(first_uv.x - 0.0) < 1e-9
        and abs(first_uv.y - 0.0) < 1e-9
        and len(mesh.uv_layers) == 2
        and mesh.edges[0].use_seam is True
        and bpy.context.scene.objects.get("InspectCube") is obj
    )

    print(json.dumps({"checks": checks, "seams": seams.get("counts"), "uv": uv_data.get("layers")}, indent=2))
    print("MESH_INSPECT_OK" if all(checks.values()) else "MESH_INSPECT_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

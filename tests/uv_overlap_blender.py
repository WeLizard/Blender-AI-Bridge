# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for the UV overlap estimator."""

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


def set_face_square(layer, polygon, base, size):
    corners = [(0.0, 0.0), (size, 0.0), (size, size), (0.0, size)]
    for corner, loop_index in enumerate(polygon.loop_indices):
        layer.data[loop_index].uv = (base[0] + corners[corner][0], base[1] + corners[corner][1])


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    obj = bpy.context.active_object
    obj.name = "UVOverlapCube"
    mesh = obj.data
    while mesh.uv_layers:
        mesh.uv_layers.remove(mesh.uv_layers[0])
    overlap_layer = mesh.uv_layers.new(name="Overlap")
    for polygon in mesh.polygons:
        if polygon.index in (0, 1):
            set_face_square(overlap_layer, polygon, (0.1, 0.1), 0.4)
        else:
            set_face_square(overlap_layer, polygon, (0.55 + 0.1 * (polygon.index - 2), 0.55), 0.05)
    clean_layer = mesh.uv_layers.new(name="Clean")
    for polygon in mesh.polygons:
        set_face_square(clean_layer, polygon, (0.03 + 0.16 * polygon.index, 0.03), 0.05)
    mesh.uv_layers.active_index = 0

    checks = {}
    result, data = call("inspect_uv_overlap", {"object_id": "UVOverlapCube", "resolution": 128, "max_pairs": 50})
    checks["overlap_success"] = not result.get("isError") and data.get("status") == "complete"
    checks["overlap_found"] = (
        data.get("data", {}).get("overlap_cells", 0) > 0
        and data.get("data", {}).get("overlapping_polygon_pairs", 0) >= 1
        and data.get("data", {}).get("overlap_fraction_of_union", 0.0) > 0.0
    )
    pairs = data.get("data", {}).get("pairs", [])
    checks["pair_0_1"] = any(pair.get("a") == 0 and pair.get("b") == 1 and pair.get("shared_cells", 0) > 0 for pair in pairs)
    checks["layer_name"] = data.get("data", {}).get("uv_layer") == "Overlap"

    clean_result, clean = call(
        "inspect_uv_overlap",
        {"object_id": "UVOverlapCube", "uv_set": "Clean", "resolution": 128, "max_pairs": 50},
    )
    checks["clean_no_overlap"] = (
        not clean_result.get("isError")
        and clean.get("status") == "complete"
        and clean.get("data", {}).get("overlapping_polygon_pairs") == 0
        and clean.get("data", {}).get("overlap_cells") == 0
    )

    missing_result, missing = call("inspect_uv_overlap", {"object_id": "UVOverlapCube", "uv_set": "Missing"})
    checks["missing_uv"] = (
        missing_result.get("isError") is True
        and code(missing) == "UV_UNAVAILABLE"
    )

    before_uv = tuple(round(value, 6) for value in mesh.uv_layers["Overlap"].data[0].uv)
    checks["no_mutation"] = (
        len(mesh.uv_layers) == 2
        and tuple(round(value, 6) for value in mesh.uv_layers["Overlap"].data[0].uv) == before_uv
        and bpy.context.scene.objects.get("UVOverlapCube") is obj
    )

    print(json.dumps({"checks": checks, "overlap": data.get("data", {}), "clean": clean.get("data", {})}, indent=2))
    print("UV_OVERLAP_OK" if all(checks.values()) else "UV_OVERLAP_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

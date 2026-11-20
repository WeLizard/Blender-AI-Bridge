# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for exact UV overlap and texel density."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bmesh  # noqa: E402
import bpy  # noqa: E402
from blender_ai_bridge import principal_auth  # noqa: E402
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
    vertices = []
    faces = []
    for index in range(3):
        z = index * 2.0
        base = len(vertices)
        vertices.extend([(-1, -1, z), (1, -1, z), (1, 1, z), (-1, 1, z)])
        faces.append((base, base + 1, base + 2, base + 3))
    mesh = bpy.data.meshes.new("UVMetricsMesh")
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new("UVMetrics", mesh)
    bpy.context.scene.collection.objects.link(obj)
    overlap_layer = mesh.uv_layers.new(name="Overlap")
    separate_layer = mesh.uv_layers.new(name="Separate")
    square = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    for polygon in mesh.polygons:
        for offset, loop_index in enumerate(polygon.loop_indices):
            u, v = square[offset]
            overlap_layer.data[loop_index].uv = (u + (2.0 if polygon.index == 2 else 0.0), v)
            separate_layer.data[loop_index].uv = (u + polygon.index * 2.0, v)
    checks = {}
    result, envelope = call(
        "inspect_uv_metrics",
        {"object_id": "UVMetrics", "uv_set": "Overlap", "texel_resolution": 1024},
    )
    data = envelope.get("data") or {}
    checks["overlap"] = (
        not result.get("isError")
        and envelope.get("status") == "complete"
        and data.get("method") == "exact_uv_triangle_clipping"
        and data.get("polygon_count") == 3
        and data.get("triangle_count") == 6
        and abs(data.get("uv_area", 0) - 3.0) < 1e-6
        and abs(data.get("world_area", 0) - 12.0) < 1e-6
        and abs(data.get("overlap_area", 0) - 1.0) < 1e-6
        and data.get("overlapping_polygon_pairs") == 1
        and abs(data.get("overlap_fraction_of_total", 0) - 1.0 / 3.0) < 1e-5
        and abs(data.get("union_area", 0) - 2.0) < 1e-6
        and abs(data.get("overlap_fraction_of_union", 0) - 0.5) < 1e-6
        and abs(data.get("texel_density", 0) - 512.0) < 1e-5
        and data.get("truncated") is False
    )

    separate_result, separate = call(
        "inspect_uv_metrics",
        {"object_id": "UVMetrics", "uv_set": "Separate", "texel_resolution": 1024},
    )
    separate_data = separate.get("data") or {}
    checks["separate"] = (
        not separate_result.get("isError")
        and abs(separate_data.get("overlap_area", -1)) < 1e-9
        and separate_data.get("overlapping_polygon_pairs") == 0
        and abs(separate_data.get("texel_density", 0) - 512.0) < 1e-5
        and abs(separate_data.get("uv_area", 0) - 3.0) < 1e-6
    )

    missing_result, missing = call("inspect_uv_metrics", {"object_id": "UVMetrics", "uv_set": "Missing"})
    checks["missing_uv"] = missing_result.get("isError") is True and code(missing) == "UV_UNAVAILABLE"
    object_result, object_error = call("inspect_uv_metrics", {"object_id": "NoSuchUVObject"})
    checks["missing_object"] = object_result.get("isError") is True and code(object_error) == "OBJECT_NOT_FOUND"
    checks["unchanged"] = len(bpy.context.scene.objects) == 1 and obj.name in bpy.data.objects
    linked = bpy.data.objects.new("UVMetricsLinked", mesh)
    bpy.context.scene.collection.objects.link(linked)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    edit_mesh = bmesh.from_edit_mesh(mesh)
    face = next(iter(edit_mesh.faces))
    uv_slot = edit_mesh.loops.layers.uv["Overlap"]
    loop = face.loops[0]
    loop[uv_slot].uv.x += 0.125
    loop.vert.co.z += 0.5
    loop.edge.seam = True
    before_uv = tuple(loop[uv_slot].uv)
    before_vertex = tuple(loop.vert.co)
    authored_uv_size = len(mesh.uv_layers["Overlap"].data)
    authored_vertex = tuple(mesh.vertices[loop.vert.index].co)
    edit_responses = {}
    for tool in ("inspect_uv_metrics", "inspect_uv_overlap", "inspect_uv_map", "inspect_mesh_seams"):
        edit_result, edit_envelope = call(tool, {"object_id": obj.name, "uv_set": "Overlap"})
        errors = edit_envelope.get("errors") or [{}]
        details = errors[0].get("details") or {}
        checks[tool + "_edit_mode"] = (
            edit_result.get("isError") is True
            and edit_envelope.get("status") == "error"
            and code(edit_envelope) == "CAPABILITY_UNAVAILABLE"
            and details.get("object") == obj.name
            and details.get("mode") == "EDIT"
            and "Object Mode" in errors[0].get("reason", "")
        )
        edit_responses[tool] = edit_envelope
    linked_result, linked_error = call("inspect_uv_metrics", {"object_id": linked.name})
    checks["linked_mesh_edit_mode"] = (
        linked.mode == "OBJECT"
        and linked_result.get("isError") is True
        and code(linked_error) == "CAPABILITY_UNAVAILABLE"
        and linked_error["errors"][0]["details"] == {"object": linked.name, "mode": "EDIT"}
    )
    evaluated_result, evaluated = call(
        "inspect_evaluated_mesh", {"object_id": obj.name, "uv_set": "Overlap"}
    )
    checks["evaluated_edit_mode"] = (
        not evaluated_result.get("isError")
        and evaluated.get("evaluated") is True
        and abs((evaluated.get("uv_stats") or [{}])[0].get("uv_area", 0) - 2.9375) < 1e-6
    )
    checks["edit_state_unchanged"] = (
        obj.mode == "EDIT"
        and mesh.is_editmode
        and tuple(loop[uv_slot].uv) == before_uv
        and tuple(loop.vert.co) == before_vertex
        and loop.edge.seam
        and len(mesh.uv_layers["Overlap"].data) == authored_uv_size == 0
        and tuple(mesh.vertices[loop.vert.index].co) == authored_vertex
    )
    print(json.dumps({"edit_mode": edit_responses, "evaluated_uv": evaluated.get("uv_stats")}))
    print(json.dumps({"checks": checks, "overlap": data, "separate": separate_data}, indent=2))
    print("UV_METRICS_OK" if all(checks.values()) else "UV_METRICS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    credential = "fixture-local-admin"
    principal_auth.AUTHORITY = principal_auth.Authority(credential)
    with principal_auth.scope(principal_auth.AUTHORITY.authenticate(credential)):
        sys.exit(main())

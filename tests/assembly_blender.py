# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for inspect_assembly."""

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
    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(0, 0, 0))
    root = bpy.context.active_object
    root.name = "AssemblyRoot"

    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 1))
    cube = bpy.context.active_object
    cube.name = "AssemblyPart"
    cube.parent = root
    constraint = cube.constraints.new("LIMIT_LOCATION")
    constraint.name = "KeepOnAxis"

    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(2, 0, -1))
    low = bpy.context.active_object
    low.name = "AssemblyLow"
    low.parent = root

    twin = bpy.data.objects.new("AssemblyTwin", cube.data)
    bpy.context.scene.collection.objects.link(twin)
    twin.parent = root

    child_result, child = call("inspect_assembly", {"object_id": "AssemblyRoot", "max_depth": 3})
    data = child.get("data") or {}
    nodes = {node.get("name"): node for node in data.get("nodes", [])}
    checks = {}
    checks["success"] = not child_result.get("isError") and child.get("status") == "complete"
    checks["root"] = data.get("root") == "AssemblyRoot" and data.get("node_count") == 4
    checks["parts"] = data.get("part_count") == 3 and set(data.get("parts", [])) == {"AssemblyPart", "AssemblyLow", "AssemblyTwin"}
    checks["constraint"] = any(item.get("name") == "KeepOnAxis" for item in nodes.get("AssemblyPart", {}).get("constraints", []))
    checks["bounds"] = (
        data.get("bounds") is not None
        and data.get("bounds", {}).get("min", [0, 0, 0])[2] <= -1.4
        and data.get("bottom_z") == data.get("bounds", {}).get("min", [])[2]
    )
    checks["duplicates"] = data.get("duplicate_mesh_parts") == [{"mesh_data": cube.data.name, "objects": ["AssemblyPart", "AssemblyTwin"]}]
    checks["parent"] = nodes.get("AssemblyPart", {}).get("parent") == "AssemblyRoot"
    checks["mesh_stats"] = nodes.get("AssemblyPart", {}).get("mesh", {}).get("vertices") == 8

    shallow_result, shallow = call("inspect_assembly", {"object_id": "AssemblyRoot", "max_depth": 1, "include_constraints": False})
    shallow_data = shallow.get("data") or {}
    checks["shallow"] = (
        not shallow_result.get("isError")
        and shallow_data.get("node_count") == 1
        and "constraints" not in (shallow_data.get("nodes") or [{}])[0]
    )

    missing_result, missing = call("inspect_assembly", {"object_id": "NoSuchAssembly"})
    checks["missing"] = missing_result.get("isError") is True and code(missing) == "OBJECT_NOT_FOUND"

    checks["no_mutation"] = (
        len(bpy.context.scene.objects) == 4
        and len(cube.constraints) == 1
        and cube.parent is root
        and bpy.context.scene.objects.get("AssemblyTwin").data is cube.data
    )

    print(json.dumps({"checks": checks, "assembly": {k: data.get(k) for k in ("root", "node_count", "part_count", "bounds", "duplicate_mesh_parts")}}, indent=2))
    print("ASSEMBLY_OK" if all(checks.values()) else "ASSEMBLY_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for typed scene-graph queries."""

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
    root.name = "GraphRoot"
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(1, 0, 0))
    cube = bpy.context.active_object
    cube.name = "GraphCube"
    cube.parent = root
    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(2, 0, 0))
    nested = bpy.context.active_object
    nested.name = "GraphNested"
    nested.parent = cube

    checks = {}
    roots_result, roots = call("scene_graph_query", {"relation": "roots"})
    roots_data = roots.get("data") or {}
    checks["roots"] = (
        not roots_result.get("isError")
        and roots.get("status") == "complete"
        and [item.get("name") for item in roots_data.get("items", [])] == ["GraphRoot"]
    )

    children_result, children = call("scene_graph_query", {"relation": "children", "object_id": "GraphRoot"})
    checks["children"] = [item.get("name") for item in (children.get("data") or {}).get("items", [])] == ["GraphCube"]

    descendants_result, descendants = call(
        "scene_graph_query", {"relation": "descendants", "object_id": "GraphRoot", "max_depth": 2}
    )
    descendant_names = [item.get("name") for item in (descendants.get("data") or {}).get("items", [])]
    checks["descendants"] = descendant_names == ["GraphCube", "GraphNested"]

    ancestors_result, ancestors = call(
        "scene_graph_query", {"relation": "ancestors", "object_id": "GraphNested"}
    )
    checks["ancestors"] = [item.get("name") for item in (ancestors.get("data") or {}).get("items", [])] == ["GraphRoot", "GraphCube"]

    describe_result, described = call(
        "scene_graph_query", {"relation": "describe", "object_id": "GraphCube"}
    )
    entry = (described.get("data") or {}).get("items", [{}])[0]
    checks["describe"] = (
        not describe_result.get("isError")
        and entry.get("name") == "GraphCube"
        and entry.get("parent") == "GraphRoot"
        and entry.get("mesh", {}).get("vertices") == 8
        and entry.get("child_count") == 1
    )

    limit_result, limited = call(
        "scene_graph_query", {"relation": "descendants", "object_id": "GraphRoot", "max_items": 1}
    )
    checks["limit"] = (limited.get("data") or {}).get("node_count") == 1 and (limited.get("data") or {}).get("truncated") is True

    missing_result, missing = call("scene_graph_query", {"relation": "children", "object_id": "NoSuchGraph"})
    checks["missing"] = missing_result.get("isError") is True and code(missing) == "OBJECT_NOT_FOUND"

    checks["no_mutation"] = (
        len(bpy.context.scene.objects) == 3
        and cube.parent is root
        and nested.parent is cube
        and bpy.data.objects.get("GraphRoot") is root
    )

    print(json.dumps({"checks": checks, "relations": {"roots": roots_data.get("items"), "descendants": descendant_names}}, indent=2))
    print("SCENE_GRAPH_OK" if all(checks.values()) else "SCENE_GRAPH_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

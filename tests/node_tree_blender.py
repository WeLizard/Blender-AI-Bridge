# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for typed node-tree inspection."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    checks = {}
    material = bpy.data.materials.new("TreeMat")
    material.use_nodes = True
    tree = material.node_tree
    principled = next(node for node in tree.nodes if node.type == "BSDF_PRINCIPLED")
    noise = tree.nodes.new("ShaderNodeTexNoise")
    noise.name = "InspectNoise"
    bump = tree.nodes.new("ShaderNodeBump")
    bump.name = "InspectBump"
    tree.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    tree.links.new(bump.outputs["Normal"], principled.inputs["Normal"])
    tree.links.new(noise.outputs["Fac"], principled.inputs["Roughness"])

    result, envelope = call(
        "inspect_node_tree",
        {"owner_type": "MATERIAL", "owner_id": "TreeMat", "include_sockets": True},
    )
    data = envelope.get("data") or {}
    nodes = {node.get("name"): node for node in data.get("nodes") or []}
    links = data.get("links") or []
    checks["material"] = (
        not result.get("isError")
        and data.get("owner_type") == "MATERIAL"
        and data.get("owner") == "TreeMat"
        and data.get("tree_type") == "SHADER"
        and data.get("node_count") >= 3
        and data.get("link_count") >= 3
        and nodes.get("InspectNoise", {}).get("type") == "ShaderNodeTexNoise"
        and nodes.get("InspectBump", {}).get("type") == "ShaderNodeBump"
        and any(link.get("from_node") == "InspectNoise" and link.get("to_node") == "InspectBump" and link.get("to_socket") == "Height" for link in links)
        and any(link.get("from_node") == "InspectBump" and link.get("to_node") == principled.name and link.get("to_socket") == "Normal" for link in links)
    )
    noise_sockets = {socket.get("name"): socket for socket in nodes.get("InspectNoise", {}).get("inputs") or []}
    principled_sockets = {socket.get("name"): socket for socket in nodes.get(principled.name, {}).get("inputs") or []}
    checks["sockets"] = (
        noise_sockets.get("Scale", {}).get("default") == 5.0
        and noise_sockets.get("Scale", {}).get("type") == "VALUE"
        and principled_sockets.get("Normal", {}).get("linked") is True
        and principled_sockets.get("Base Color", {}).get("type") == "RGBA"
    )

    group = bpy.data.node_groups.new("TreeGroup", "GeometryNodeTree")
    group.nodes.new("NodeGroupInput")
    group.nodes.new("NodeGroupOutput")
    group_result, group_envelope = call(
        "inspect_node_tree",
        {"owner_type": "NODE_GROUP", "owner_id": "TreeGroup", "include_sockets": False},
    )
    group_data = group_envelope.get("data") or {}
    checks["group"] = (
        not group_result.get("isError")
        and group_data.get("tree_type") == "GEOMETRY"
        and group_data.get("owner") == "TreeGroup"
        and group_data.get("node_count") == 2
        and {node.get("name") for node in group_data.get("nodes") or []} == {"Group Input", "Group Output"}
        and all("inputs" not in node for node in group_data.get("nodes") or [])
    )

    world = bpy.context.scene.world
    world_result, world_envelope = call(
        "inspect_node_tree",
        {"owner_type": "WORLD", "owner_id": world.name if world else "", "max_nodes": 1},
    )
    world_data = world_envelope.get("data") or {}
    checks["world"] = (
        world is not None
        and not world_result.get("isError")
        and world_data.get("owner_type") == "WORLD"
        and world_data.get("tree_type") == "SHADER"
        and world_data.get("node_count") >= 1
        and len(world_data.get("nodes") or []) == 1
        and world_data.get("truncated_nodes") is True
    )

    missing_result, missing = call("inspect_node_tree", {"owner_type": "MATERIAL", "owner_id": "NoSuchMaterial"})
    checks["missing"] = missing_result.get("isError") is True and code(missing) == "NODE_TREE_NOT_FOUND"
    bad_type_result, bad_type = call("inspect_node_tree", {"owner_type": "AUDIO", "owner_id": "x"})
    checks["bad_type"] = bad_type_result.get("isError") is True and code(bad_type) == "INVALID_INPUT"

    print(json.dumps({"checks": checks}, indent=2))
    print("NODE_TREE_OK" if all(checks.values()) else "NODE_TREE_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

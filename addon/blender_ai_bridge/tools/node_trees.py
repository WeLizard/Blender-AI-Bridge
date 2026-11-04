# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only typed node-tree inspection.

Covers material and world shader trees, standalone node groups and the scene
compositor tree (legacy `scene.node_tree` or Blender 5.x compositing node group).
"""

from __future__ import annotations

import bpy

from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_NODES = 500
MAX_LINKS = 1000
MAX_SOCKETS = 24


def _owner_tree(owner_type, owner_id):
    owner_type = str(owner_type or "").upper()
    owner_id = str(owner_id or "").strip()
    if owner_type == "MATERIAL":
        material = bpy.data.materials.get(owner_id)
        if material is None:
            return None, None, f"Material '{owner_id}' not found"
        if not material.use_nodes or material.node_tree is None:
            return None, None, f"Material '{material.name}' has no node tree"
        return material, material.node_tree, None
    if owner_type == "WORLD":
        world = bpy.data.worlds.get(owner_id) if owner_id else bpy.context.scene.world
        if world is None:
            return None, None, "World not found"
        if not world.use_nodes or world.node_tree is None:
            return None, None, f"World '{world.name}' has no node tree"
        return world, world.node_tree, None
    if owner_type == "NODE_GROUP":
        group = bpy.data.node_groups.get(owner_id)
        if group is None:
            return None, None, f"Node group '{owner_id}' not found"
        return group, group, None
    if owner_type == "COMPOSITOR":
        scene = bpy.context.scene
        if owner_id:
            scene = bpy.data.scenes.get(owner_id)
            if scene is None:
                return None, None, f"Scene '{owner_id}' not found"
        tree = getattr(scene, "node_tree", None) or getattr(scene, "compositing_node_group", None)
        if tree is None:
            return None, None, f"Scene '{scene.name}' has no compositor node tree; create/assign a compositing node group"
        return scene, tree, None
    return None, None, f"Unknown owner_type: {owner_type}"


def _socket_value(socket):
    try:
        value = socket.default_value
    except Exception:
        return None
    if isinstance(value, bool) or isinstance(value, (int, float, str)):
        return value if not isinstance(value, str) else value[:200]
    try:
        if hasattr(value, "__len__"):
            values = []
            for item in list(value)[:8]:
                try:
                    values.append(round(float(item), 6))
                except (TypeError, ValueError):
                    values.append(str(item)[:80])
            return values
    except Exception:
        pass
    return None


def _socket_summary(socket):
    return {
        "name": socket.name,
        "type": socket.type,
        "enabled": bool(getattr(socket, "enabled", True)),
        "linked": bool(getattr(socket, "is_linked", False)),
        "default": _socket_value(socket),
    }


def _node_summary(node, include_sockets):
    summary = {
        "name": node.name,
        "type": node.bl_idname,
        "label": node.label or "",
        "mute": bool(node.mute),
        "parent": node.parent.name if getattr(node, "parent", None) else None,
        "location": [round(float(node.location[0]), 3), round(float(node.location[1]), 3)],
    }
    if getattr(node, "node_tree", None) is not None:
        summary["group"] = node.node_tree.name
    if include_sockets:
        summary["inputs"] = [_socket_summary(socket) for socket in list(node.inputs)[:MAX_SOCKETS]]
        summary["outputs"] = [_socket_summary(socket) for socket in list(node.outputs)[:MAX_SOCKETS]]
    return summary


def inspect_node_tree(owner_type, owner_id="", include_sockets=False, max_nodes=200, max_links=400):
    request_id = _request()
    owner_type = str(owner_type or "").upper()
    if owner_type not in {"MATERIAL", "WORLD", "NODE_GROUP", "COMPOSITOR"}:
        return _error("INVALID_INPUT", "owner_type must be MATERIAL, WORLD, NODE_GROUP or COMPOSITOR", {}, request_id)
    try:
        max_nodes = max(1, min(int(max_nodes), MAX_NODES))
        max_links = max(1, min(int(max_links), MAX_LINKS))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "max_nodes/max_links must be integers", {}, request_id)
    owner, tree, error = _owner_tree(owner_type, owner_id)
    if error:
        return _error("NODE_TREE_NOT_FOUND", error, {"owner_type": owner_type, "owner_id": owner_id}, request_id)
    nodes = sorted(tree.nodes, key=lambda node: node.name)
    node_summaries = [_node_summary(node, bool(include_sockets)) for node in nodes[:max_nodes]]
    links = []
    for link in list(tree.links)[:max_links]:
        links.append(
            {
                "from_node": link.from_node.name,
                "from_socket": link.from_socket.name,
                "to_node": link.to_node.name,
                "to_socket": link.to_socket.name,
                "is_valid": bool(getattr(link, "is_valid", True)),
                "is_muted": bool(getattr(link, "is_muted", False)),
            }
        )
    groups = sorted({node.node_tree.name for node in nodes if getattr(node, "node_tree", None) is not None})
    data = {
        "owner_type": owner_type,
        "owner": getattr(owner, "name", None),
        "tree_name": tree.name,
        "tree_type": getattr(tree, "type", None) or tree.bl_idname,
        "tree_bl_idname": tree.bl_idname,
        "node_count": len(nodes),
        "link_count": len(tree.links),
        "nodes": node_summaries,
        "links": links,
        "groups": groups,
        "frames": [node.name for node in nodes if node.type == "FRAME"][:50],
        "truncated_nodes": len(nodes) > max_nodes,
        "truncated_links": len(tree.links) > max_links,
        "include_sockets": bool(include_sockets),
        "note": "Read-only node graph summary; it does not evaluate node output or prove a shading result.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_node_tree": {
        "fn": inspect_node_tree,
        "description": "Inspect a material/world shader tree, standalone node group, or scene compositor tree: node types, links, groups, frames and optional socket defaults. Read-only; no node evaluation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "owner_type": {"type": "string", "enum": ["MATERIAL", "WORLD", "NODE_GROUP", "COMPOSITOR"]},
                "owner_id": {"type": "string", "default": ""},
                "include_sockets": {"type": "boolean", "default": False},
                "max_nodes": {"type": "integer", "minimum": 1, "maximum": MAX_NODES, "default": 200},
                "max_links": {"type": "integer", "minimum": 1, "maximum": MAX_LINKS, "default": 400},
            },
            "required": ["owner_type"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

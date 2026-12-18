# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded Edit Mode handoff. No saved state, deferred bpy work or selection operators."""

import hashlib
import json
import struct
from collections import Counter

import bmesh
import bpy

from .. import revision_context
from .errors import ToolError

MAX_ELEMENTS = 100_000
MAX_SELECTED = 4096
MAX_CORNERS = 24_576


def _capture(max_ids):
    ctx = bpy.context
    obj = ctx.edit_object
    if (ctx.mode != "EDIT_MESH" or obj is None or obj != ctx.active_object
            or len(ctx.objects_in_mode) != 1):
        raise ToolError("EDIT_SINGLE_MESH_REQUIRED")
    mesh = obj.data
    if mesh.users != 1 or mesh.library or obj.library or not mesh.is_editable:
        raise ToolError("EDIT_LOCAL_SINGLE_USER_REQUIRED")
    bm = bmesh.from_edit_mesh(mesh)
    sizes = [len(bm.verts), len(bm.edges), len(bm.faces)]
    if sum(sizes) > MAX_ELEMENTS or len(obj.material_slots) > 256:
        raise ToolError("EDIT_MESH_TOO_LARGE")
    selected = []
    ids = []
    corners = 0
    for i, face in enumerate(bm.faces):
        if face.select:
            corners += len(face.verts)
            if len(selected) >= MAX_SELECTED or corners > MAX_CORNERS:
                raise ToolError("EDIT_SELECTION_TOO_LARGE")
            if face.hide:
                raise ToolError("EDIT_HIDDEN_SELECTION")
            selected.append(face)
            ids.append(i)

    slots = []
    for i, slot in enumerate(obj.material_slots):
        mat = slot.material
        slots.append((i, slot.link, mat.name if mat else None, mat.session_uid if mat else None))
    counts = Counter(face.material_index for face in selected)
    tracker = revision_context.TRACKER
    if tracker is None:
        raise ToolError("REVISION_CONTEXT_UNAVAILABLE")
    matrix = obj.matrix_world.copy()
    identity = [tracker.host_epoch, tracker.document_epoch, ctx.scene.session_uid, ctx.view_layer.name,
                obj.session_uid, obj.name, mesh.session_uid, mesh.name, sizes, slots,
                list(ctx.tool_settings.mesh_select_mode), [list(row) for row in matrix], ids]
    digest = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode())
    # Use current sequence positions even after topology edits. BMesh .index may be dirty.
    vertices = {v: i for i, v in enumerate(bm.verts)}
    points = []
    for face in selected:
        digest.update(struct.pack("<II", len(face.verts), face.material_index))
        for loop in face.loops:
            v, edge = loop.vert, loop.edge
            digest.update(struct.pack("<I3f??", vertices[v], *v.co, edge.seam, edge.smooth))
            points.append(matrix @ v.co)
    bbox = None
    if points:
        bbox = {key: [fn(pt[k] for pt in points) for k in range(3)]
                for key, fn in (("min", min), ("max", max))}
    return obj, selected, {
        "object": obj.name, "mesh": mesh.name, "topology": sizes, "selected_faces": len(ids),
        "face_ids": ids[:max_ids], "truncated": len(ids) > max_ids, "world_bbox": bbox,
        "slots": [{"slot": i, "material": name, "selected_faces": counts[i]}
                  for i, _, name, _ in slots],
        "selection_token": digest.hexdigest() if ids else None,
    }


def inspect_selection(max_ids):
    return _capture(max_ids)[2]


def _checkpoint(message):
    if not bpy.ops.ed.undo_push.poll() or "FINISHED" not in bpy.ops.ed.undo_push(message=message):
        raise ToolError("EDIT_UNDO_UNAVAILABLE")


def assign_edit_material(object_name, selection_token, slot, material_name):
    obj, faces, snap = _capture(0)
    if not faces or snap["object"] != object_name or snap["selection_token"] != selection_token:
        raise ToolError("EDIT_SELECTION_CHANGED: inspect the owner's selection again")
    if not 0 <= slot < len(snap["slots"]) or snap["slots"][slot]["material"] != material_name:
        raise ToolError("EDIT_MATERIAL_CHANGED")
    ctx = bpy.context
    wm = ctx.window_manager
    if wm.is_interface_locked or any(window.modal_operators for window in wm.windows):
        raise ToolError("EDIT_INTERACTION_BUSY")
    if ctx.window and (ctx.window.scene != ctx.scene or ctx.window.view_layer != ctx.view_layer):
        raise ToolError("EDIT_CONTEXT_CHANGED")
    if tuple(obj.users_scene) != (ctx.scene,):
        raise ToolError("EDIT_SHARED_SCENE")
    changed = [(face, face.material_index) for face in faces if face.material_index != slot]
    if changed:
        mesh = obj.data
        _checkpoint("Before Bridge face material")
        try:
            for face, _ in changed:
                face.material_index = slot
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
            _checkpoint("Bridge face material")
        except Exception:
            for face, previous in changed:
                face.material_index = previous
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
            raise
    return {"success": True, "object": object_name, "selected_faces": len(faces),
            "changed_faces": len(changed), "material": material_name, "slot": slot,
            "objects_modified": [object_name] if changed else [], "undo_pushed": bool(changed)}


TOOLS = {
    "assign_edit_material": {
        "fn": assign_edit_material,
        "description": (
            "With a write lease, assign an existing slot to exactly the selected faces from "
            "edit_journal(live_faces=true). Requires one local single-user Edit mesh. "
            "On conflict stop and check the new selection with the owner. Never retries or saves."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["object_name", "selection_token", "slot", "material_name"],
            "properties": {
                "object_name": {"type": "string", "minLength": 1},
                "selection_token": {"type": "string", "minLength": 64, "maxLength": 64},
                "slot": {"type": "integer", "minimum": 0, "maximum": 255},
                "material_name": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False,
                        "openWorldHint": False},
    },
}

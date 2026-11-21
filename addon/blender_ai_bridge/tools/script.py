# SPDX-License-Identifier: GPL-3.0-or-later
"""Guarded bpy execution with measured changes and an optional undo checkpoint.

Arbitrary bpy has full scene access. Neither the guard nor an undo policy can
enforce read-only execution.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
import time
import traceback

import bpy

from .. import prefs
from ..quantized_hash import _hash_quantized, quantized_bytes, read_floats
from . import sandbox

MAX_STEPS = 20
MAX_HASH_VERTS = 200_000
MAX_HASH_OBJECTS = 5000
HASH_DIGITS = 100_000


def _shape_keys_fingerprint(mesh, max_points=MAX_HASH_VERTS):
    """Every point of every key, one bulk read per key. The second value (sampled) stays for
    callers and is always False since 0.4.97; max_points is kept for signature compatibility."""
    keys = mesh.shape_keys
    if not keys:
        return None, False
    blocks = keys.key_blocks
    limited = False
    rows = []
    for key in blocks:
        count = len(key.data)
        digest = hashlib.blake2b(digest_size=8)
        # One bulk read per key (all points; no sampling).
        digest.update(quantized_bytes(read_floats(key.data, "co", 3)))
        rows.append((key.name, round(float(key.value), 5), bool(key.mute),
                     key.relative_key.name if key.relative_key else None,
                     key.vertex_group, key.interpolation, count, digest.hexdigest()))
    return (bool(keys.use_relative), round(float(keys.eval_time), 5), tuple(rows)), limited


def _modifier_fingerprint(modifier):
    """Track writable scalar/array RNA settings and ID targets, without evaluation.

    Nested non-ID RNA structs and collection contents are not traversed.
    Unavailable dynamic properties get stable markers without aborting the hash.
    """
    values = []
    for prop in modifier.bl_rna.properties:
        if prop.identifier == "rna_type" or prop.is_readonly:
            continue
        try:
            if prop.type not in {"BOOLEAN", "INT", "FLOAT", "STRING", "ENUM", "POINTER"}:
                continue
            value = getattr(modifier, prop.identifier)
            if prop.type == "POINTER":
                if value is not None and not isinstance(value, bpy.types.ID):
                    continue
                value = ((value.bl_rna.identifier, value.name,
                          value.library.filepath if value.library else None)
                         if value else None)
            elif getattr(prop, "is_array", False):
                value = tuple(round(float(item), 5) if isinstance(item, float) else item for item in value)
            elif isinstance(value, float):
                value = round(value, 5)
            elif isinstance(value, set):
                value = tuple(sorted(value))
        except Exception as exc:
            value = ("<unavailable>", type(exc).__name__)
        values.append((prop.identifier, value))
    return modifier.name, modifier.type, tuple(values)


def _mesh_fingerprint(mesh):
    # Bulk foreach_get reads of every vertex and UV (a Python walk per vertex cost ~8 s per
    # snapshot on a 1.9M-vertex scene); no sampling, so the diff is complete for these fields.
    vertices = len(mesh.vertices)
    digest = hashlib.blake2b(digest_size=8)
    digest.update(quantized_bytes(read_floats(mesh.vertices, "co", 3)))
    uv_hash = None
    loops = len(mesh.loops)
    uv_layer = mesh.uv_layers.active
    if uv_layer is not None and loops:
        uv_digest = hashlib.blake2b(digest_size=8)
        uv_digest.update(quantized_bytes(read_floats(uv_layer.data, "uv", 2)))
        uv_hash = uv_digest.hexdigest()
    shape_keys, shape_keys_limited = _shape_keys_fingerprint(mesh, MAX_HASH_VERTS)
    return (
        vertices,
        len(mesh.edges),
        len(mesh.polygons),
        digest.hexdigest(),
        uv_layer.name if uv_layer else None,
        uv_hash,
        shape_keys,
        shape_keys_limited,
    )


def _pose_fingerprint(obj):
    digest = hashlib.blake2b(digest_size=8)
    for bone in obj.pose.bones:
        for row in bone.matrix:
            _hash_quantized(digest, (int(round(value * HASH_DIGITS)) for value in row))
        local = (
            tuple(round(float(value), 5) for value in bone.location),
            tuple(round(float(value), 5) for value in bone.rotation_euler),
            tuple(round(float(value), 5) for value in bone.rotation_quaternion),
            tuple(round(float(value), 5) for value in bone.scale),
            bone.rotation_mode,
        )
        digest.update(str(local).encode())
        for constraint in bone.constraints:
            digest.update(constraint.name.encode("utf-8", "replace"))
            digest.update(str(round(float(constraint.influence), 5)).encode())
    return digest.hexdigest()


def _edit_bones_fingerprint(obj):
    digest = hashlib.blake2b(digest_size=8)
    for bone in obj.data.bones:
        for values in (bone.head_local, bone.tail_local):
            for value in values:
                _hash_quantized(digest, [int(round(value * HASH_DIGITS))])
        _hash_quantized(digest, [int(round(float(getattr(bone, "roll", 0.0)) * HASH_DIGITS))])
        digest.update(str((bone.parent.name if bone.parent else None, bone.use_connect, bone.use_deform)).encode())
    return digest.hexdigest()


def _weights_fingerprint(mesh, has_groups=True):
    digest = hashlib.blake2b(digest_size=8)
    if not has_groups:
        # An object without vertex groups has no weights to compare; skip the per-vertex walk.
        return digest.hexdigest(), False
    vertices = mesh.vertices
    step = max(1, math.ceil(len(vertices) / MAX_HASH_VERTS)) if len(vertices) else 1
    for index in range(0, len(vertices), step):
        for membership in vertices[index].groups:
            digest.update(struct.pack("<2i", int(membership.group), int(round(membership.weight * HASH_DIGITS))))
    return digest.hexdigest(), step > 1


def _material_fingerprint(material):
    if material is None:
        return None
    nodes = links = 0
    try:
        if material.use_nodes and material.node_tree:
            nodes = len(material.node_tree.nodes)
            links = len(material.node_tree.links)
    except Exception:
        pass
    return material.name, nodes, links


def _view_layer_visibility(obj):
    layer = getattr(bpy.context, "view_layer", None)
    if layer is None or obj.name not in layer.objects:
        return {"available": False, "reason": "not_in_current_view_layer"}
    return {"available": True, "hidden": bool(obj.hide_get(view_layer=layer))}


def _data_identity(obj):
    data = getattr(obj, "data", None)
    if data is None:
        return None
    return (data.bl_rna.identifier, data.name, getattr(data, "session_uid", None),
            data.library.filepath if data.library else None)


def _object_fingerprint(obj, heavy=False):
    entry = {
        "type": obj.type,
        "data_identity": _data_identity(obj),
        "view_layer_visibility": _view_layer_visibility(obj),
        "parent": obj.parent.name if obj.parent else None,
        "hide_viewport": bool(obj.hide_viewport),
        "hide_render": bool(obj.hide_render),
        "location": tuple(round(float(value), 5) for value in obj.location),
        "rotation": tuple(round(float(value), 5) for value in obj.rotation_euler),
        "scale": tuple(round(float(value), 5) for value in obj.scale),
        "dimensions": tuple(round(float(value), 5) for value in obj.dimensions),
        "vertex_groups": tuple((group.index, group.name) for group in obj.vertex_groups),
        "modifiers": tuple(_modifier_fingerprint(modifier) for modifier in obj.modifiers),
        "materials": tuple(_material_fingerprint(slot.material) for slot in getattr(obj, "material_slots", [])),
    }
    if obj.type == "MESH" and obj.data and not heavy:
        entry["mesh"] = _mesh_fingerprint(obj.data)
        entry["weights"] = _weights_fingerprint(obj.data, bool(obj.vertex_groups))
    if obj.type == "ARMATURE" and obj.data:
        entry["pose"] = _pose_fingerprint(obj)
        entry["edit_bones"] = _edit_bones_fingerprint(obj)
        entry["pose_position"] = obj.data.pose_position
    if obj.animation_data:
        action = obj.animation_data.action
        entry["animation"] = (
            action.name if action else None,
            len(obj.animation_data.nla_tracks),
            len(obj.animation_data.drivers),
        )
    return entry


def _scene_fingerprint():
    scene = bpy.context.scene
    if scene is None:
        return {}
    render = scene.render
    return {
        "engine": render.engine,
        "resolution": (render.resolution_x, render.resolution_y, render.resolution_percentage),
        "frame": (scene.frame_start, scene.frame_end, scene.frame_current),
        "camera": scene.camera.name if scene.camera else None,
        "world": scene.world.name if scene.world else None,
        "unit_scale": round(float(scene.unit_settings.scale_length), 5),
    }


def _snapshot():
    total = len(bpy.data.objects)
    heavy = total > MAX_HASH_OBJECTS
    objects = {}
    limited = heavy
    for obj in bpy.data.objects:
        try:
            entry = _object_fingerprint(obj, heavy=heavy)
            objects[obj.name] = entry
            if "mesh" in entry:
                limited |= entry["mesh"][-1]
            if "weights" in entry:  # the weight walk is the one part still sampled
                limited |= entry["weights"][1]
        except Exception:
            limited = True
            continue
    return {"objects": objects, "scene": _scene_fingerprint(), "limited": limited}


def _diff(before, after):
    old, new = before["objects"], after["objects"]
    created = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(name for name in old.keys() & new.keys() if old[name] != new[name])
    modified_fields = {}
    for name in modified:
        before_value, after_value = old[name], new[name]
        if isinstance(before_value, dict) and isinstance(after_value, dict):
            modified_fields[name] = sorted(
                key for key in before_value.keys() | after_value.keys()
                if before_value.get(key) != after_value.get(key)
            )
    scene_changes = sorted(
        key for key in before["scene"].keys() | after["scene"].keys()
        if before["scene"].get(key) != after["scene"].get(key)
    )
    return {
        "created": created[:100],
        "removed": removed[:100],
        "modified": modified[:100],
        "created_count": len(created),
        "removed_count": len(removed),
        "modified_count": len(modified),
        "modified_fields": modified_fields,
        "scene_changes": scene_changes,
        "limited": before.get("limited") or after.get("limited"),
    }


def _json_safe(value):
    try:
        text = json.dumps(value, default=str, ensure_ascii=False)
    except Exception:
        return str(value)[:2000]
    if len(text) > 20000:
        return text[:20000] + "...(truncated)"
    return json.loads(text)


def _push_undo(label="Blender AI Bridge"):
    try:
        if hasattr(bpy.ops.ed, "undo_push"):
            bpy.ops.ed.undo_push(message=str(label or "Blender AI Bridge")[:80])
            return True
    except Exception:
        pass
    return False


def _run_one(code, index):
    output = []

    def capture_print(*args, sep=" ", end="\n", **kwargs):
        output.append(sep.join(str(arg) for arg in args))

    before = _snapshot()
    started = time.perf_counter()
    success = True
    error = None
    error_traceback = None
    result = None
    try:
        from . import agent_desk
        namespace = sandbox.run(code, capture_print, max_bytes=prefs.max_script_bytes(),
                                extra_globals=agent_desk.script_globals())
        if "result" in namespace:
            result = _json_safe(namespace["result"])
    except sandbox.SandboxError as exc:
        success = False
        error = f"SandboxError: {exc}"
    except Exception as exc:
        success = False
        error = f"{type(exc).__name__}: {exc}"
        error_traceback = traceback.format_exc(limit=8)
    after = _snapshot()
    return {
        "index": index,
        "success": success,
        "output": "\n".join(output)[-20000:],
        "result": result,
        "error": error,
        "traceback": error_traceback,
        "diff": _diff(before, after),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


def execute_bpy_script(code="", steps=None, script="", label="", read_only=False, no_undo=False, diff_scope=None):
    if script:
        if str(code).strip() and str(script) != str(code):
            raise ValueError("Pass either code or script, not both")
        code = script
    if steps is not None and not isinstance(steps, list):
        raise ValueError("steps must be a list of strings")
    if steps:
        if str(code).strip():
            raise ValueError("Pass either code or steps, not both")
        if len(steps) > MAX_STEPS:
            raise ValueError(f"At most {MAX_STEPS} steps per call")
        scripts = [str(step) for step in steps]
    else:
        if not str(code).strip():
            raise ValueError("Provide code (alias: script) or steps")
        scripts = [str(code)]

    # Keep the legacy read_only flag as declared intent, not an access guarantee.
    read_only = bool(read_only)
    no_undo = bool(no_undo or read_only)
    undo_pushed = False if no_undo else _push_undo(label)
    started = time.perf_counter()
    results = []
    overall = True
    for index, script in enumerate(scripts):
        step = _run_one(script, index)
        results.append(step)
        if not step["success"]:
            overall = False
            break

    created = sorted({name for step in results for name in step["diff"]["created"]})
    removed = sorted({name for step in results for name in step["diff"]["removed"]})
    modified = sorted({name for step in results for name in step["diff"]["modified"]})
    scene_changes = sorted({change for step in results for change in step["diff"]["scene_changes"]})
    modified_fields = {}
    for step in results:
        for name, fields in step["diff"].get("modified_fields", {}).items():
            modified_fields.setdefault(name, set()).update(fields)
    modified_fields = {name: sorted(fields) for name, fields in modified_fields.items()}
    changes_detected = any(
        step["diff"][key]
        for step in results
        for key in ("created_count", "removed_count", "modified_count", "scene_changes")
    )
    # read_only runs without a write lease (effect_manifest), so a detected change is an error.
    read_only_violation = read_only and changes_detected
    if read_only_violation:
        overall = False
    out_of_scope = None
    if diff_scope:
        scope = {str(name) for name in diff_scope}
        out_of_scope = {
            "created": len([name for name in created if name not in scope]),
            "removed": len([name for name in removed if name not in scope]),
            "modified": len([name for name in modified if name not in scope]),
        }
        created = [name for name in created if name in scope]
        removed = [name for name in removed if name in scope]
        modified = [name for name in modified if name in scope]
        modified_fields = {name: fields for name, fields in modified_fields.items() if name in scope}
    return {
        "success": overall,
        "executed_steps": len(results),
        "steps": results,
        "output": "\n".join(
            f"[step {step['index']}]\n{step['output']}" for step in results if step["output"]
        )[-20000:],
        "result": next(
            (step["result"] for step in reversed(results) if step["result"] is not None),
            None,
        ),
        "objects_created": created[:100],
        "objects_removed": removed[:100],
        "objects_modified": modified[:100],
        "objects_modified_fields": modified_fields,
        "diff_scope": sorted(diff_scope) if diff_scope else None,
        "out_of_scope": out_of_scope,
        "scene_changes": scene_changes,
        "undo_pushed": undo_pushed,
        "undo_policy": "skip" if no_undo else "checkpoint",
        "no_undo": no_undo,
        "read_only": read_only,
        "read_only_enforced": False,
        "read_only_violation": read_only_violation,
        "error": (
            "READ_ONLY_SCRIPT_CHANGED_SCENE: a read_only script runs without a write lease and must not change "
            "the scene; take a lease and run it without read_only"
        ) if read_only_violation else None,
        "changes_detected": changes_detected,
        "execution_note": (
            "read_only is an inspection: it needs no write lease and skips the undo checkpoint; it does not prevent "
            "mutations, and a change seen by the bounded diff fails the call with READ_ONLY_SCRIPT_CHANGED_SCENE. "
            "no_undo only skips the checkpoint. changes_detected uses the bounded diff; false is not proof of no changes."
        ),
        "diff_note": (
            "Compares names, datablock identity, transforms, current-view-layer visibility, parents, ordered vertex-group names, modifier scalar/array RNA settings and ID targets, "
            "material/node counts, vertex/UV/shape-key coordinate hashes and render settings. "
            "Coordinate hashes round to 5 decimals and cover every vertex, UV and shape-key point; vertex weights of very large meshes are sampled and diff.limited reports that or skipped objects. "
            "Image pixels, in-place custom normals, nested modifier collections and some node-property edits are not tracked."
        ),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


TOOLS = {
    "execute_bpy_script": {
        "fn": execute_bpy_script,
        "description": (
            "Run bpy Python in Blender's main thread. Arguments: code (string; alias script), steps (array), "
            "label (undo label), no_undo (skip the undo checkpoint), read_only (inspection without a write lease, also skips undo; a detected change fails the call), "
            "diff_scope (only these object names). Neither flag prevents scene mutations; read_only_enforced is always false. "
            "Every invocation is recorded in local operation history, including read_only/no_undo. "
            "Pushes an undo checkpoint by default, then returns a measured scene diff including pose/edit bones, "
            "weights, shape keys and scene changes. Use one part or change per script, print measurements, "
            "and set a JSON-serializable `result` variable to return data. Sandbox: no os/sys/pathlib/subprocess/"
            "socket/threading, no open/eval/exec, no dunder attributes; allowed imports include bpy, bmesh, "
            "mathutils, numpy, math, json, re, random, collections. Not a security boundary against a hostile "
            "script. Verify visible changes with render_viewport."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "default": ""},
                "script": {"type": "string", "default": "", "description": "Alias for code"},
                "label": {"type": "string", "default": "", "description": "Undo step label"},
                "read_only": {"type": "boolean", "default": False, "description": "Inspection: runs without a write lease and skips the undo checkpoint. Mutations are not prevented; a change seen by the bounded diff fails the call (READ_ONLY_SCRIPT_CHANGED_SCENE). Prefer dedicated inspection tools."},
                "no_undo": {"type": "boolean", "default": False, "description": "Skip the undo checkpoint without declaring read-only intent; mutations remain possible and the call is logged."},
                "diff_scope": {"type": "array", "items": {"type": "string"}, "default": [], "description": "Only report these object names in the diff"},
                "steps": {
                    "type": ["array", "null"],
                    "items": {"type": "string"},
                    "default": None,
                    "maxItems": MAX_STEPS,
                },
            },
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
}

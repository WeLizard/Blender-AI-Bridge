# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded source evidence, not a GLB export or facial-quality certificate.

The evaluated probe temporarily writes shape-key values, restores them in
finally, and checks restoration. It does not save files or change the frame.
"""
from __future__ import annotations

import math
import time

import bpy

from .contract import _error, _request, _result
from .vision_contract import envelope

ARKIT_VOCABULARY = "arkit52_v1"
# Apple's public BlendShapeLocation identifiers; no RigStudio runtime dependency.
ARKIT52_CHANNELS = (
    "eyeBlinkLeft", "eyeLookDownLeft", "eyeLookInLeft", "eyeLookOutLeft",
    "eyeLookUpLeft", "eyeSquintLeft", "eyeWideLeft", "eyeBlinkRight",
    "eyeLookDownRight", "eyeLookInRight", "eyeLookOutRight", "eyeLookUpRight",
    "eyeSquintRight", "eyeWideRight", "jawForward", "jawLeft", "jawRight", "jawOpen",
    "mouthClose", "mouthFunnel", "mouthPucker", "mouthLeft", "mouthRight",
    "mouthSmileLeft", "mouthSmileRight", "mouthFrownLeft", "mouthFrownRight",
    "mouthDimpleLeft", "mouthDimpleRight", "mouthStretchLeft", "mouthStretchRight",
    "mouthRollLower", "mouthRollUpper", "mouthShrugLower", "mouthShrugUpper",
    "mouthPressLeft", "mouthPressRight", "mouthLowerDownLeft", "mouthLowerDownRight",
    "mouthUpperUpLeft", "mouthUpperUpRight", "browDownLeft", "browDownRight",
    "browInnerUp", "browOuterUpLeft", "browOuterUpRight", "cheekPuff",
    "cheekSquintLeft", "cheekSquintRight", "noseSneerLeft", "noseSneerRight", "tongueOut",
)
EPSILON = 1e-7
MAX_VERTICES = 20000


def _verdict(values):
    values = list(values)
    return "fail" if "fail" in values else "unverified" if "unverified" in values or not values else "pass"


def _positions(obj):
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    try:
        if len(mesh.vertices) > MAX_VERTICES:
            raise ValueError("Evaluated vertex limit exceeded")
        return [tuple(vertex.co) for vertex in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()


def _distance(before, after):
    if len(before) != len(after):
        raise ValueError("Evaluated vertex count changed")
    maximum = 0.0
    for first, second in zip(before, after):
        if not all(math.isfinite(value) for value in (*first, *second)):
            raise ValueError("Non-finite vertex coordinates")
        distance = math.dist(first, second)
        if not math.isfinite(distance):
            raise ValueError("Non-finite vertex displacement")
        maximum = max(maximum, distance)
    return maximum


def _animated(block):
    animation = getattr(block, "animation_data", None)
    return bool(animation and (animation.action or animation.drivers or animation.nla_tracks))


def _stored_delta(key):
    try:
        if key.relative_key is None:
            raise ValueError("Missing relative shape key")
        delta = _distance([tuple(point.co) for point in key.relative_key.data],
                          [tuple(point.co) for point in key.data])
        return {"stored_max_displacement": delta,
                "stored_delta_verdict": "pass" if delta > EPSILON else "fail"}
    except (ValueError, AttributeError, TypeError, ReferenceError) as exc:
        return {"stored_delta_verdict": "fail", "reason": f"{type(exc).__name__}: {exc}"}


def _probe_reasons(rig, mesh, keys):
    reasons = []
    if bpy.context.mode != "OBJECT":
        reasons.append("object_mode_required")
    if not keys or not keys.use_relative:
        reasons.append("relative_shape_keys_required")
    if keys and (keys.library or mesh.library or mesh.data.library):
        reasons.append("linked_source")
    if keys and len(keys.key_blocks) > 256:
        reasons.append("shape_key_count_limit")
    if keys and len(keys.key_blocks) <= 256 and any(
            key.slider_min > 0 or key.slider_max < 1 for key in keys.key_blocks):
        reasons.append("unsupported_slider_range")
    if mesh.show_only_shape_key:
        reasons.append("show_only_shape_key")
    if any(_animated(block) for block in (rig, rig.data, mesh, mesh.data, keys) if block):
        reasons.append("animation_or_drivers")
    if rig.constraints or mesh.constraints or any(bone.constraints for bone in rig.pose.bones):
        reasons.append("constraints")
    if rig.parent or mesh.parent and mesh.parent != rig:
        reasons.append("external_parent_dependency")
    if any(mod.type != "ARMATURE" or mod.object != rig for mod in mesh.modifiers):
        reasons.append("unsupported_modifier_stack")
    if keys and len(keys.key_blocks) <= 256 and any(
            key.relative_key != keys.reference_key for key in keys.key_blocks if key != keys.reference_key):
        reasons.append("non_basis_relative_key")
    if bpy.app.handlers.depsgraph_update_pre or bpy.app.handlers.depsgraph_update_post:
        reasons.append("depsgraph_handlers")
    return reasons


def _probe(rig, mesh, keys, channels, deadline):
    """Exercise 0 -> 0.5 -> 1 -> 0, restoring the original state even on failure."""
    values = [(key, key.value) for key in keys.key_blocks]
    selected = tuple(bpy.context.selected_objects)
    active = bpy.context.view_layer.objects.active
    scene = bpy.context.scene
    frame, subframe, pose = scene.frame_current, scene.frame_subframe, rig.data.pose_position
    original_geometry = None
    probe_error, restore_error = None, None
    recovered = 0
    recovery_maximum = 0.0
    try:
        original_geometry = _positions(mesh)
        for key, _ in values:
            key.value = 0.0
        bpy.context.view_layer.update()
        if any(key.value != 0.0 for key, _ in values):
            raise RuntimeError("Could not establish zero-valued neutral keys")
        neutral = _positions(mesh)
        for row in channels:
            if time.monotonic() > deadline:
                raise TimeoutError("Source probe time budget exceeded")
            key = keys.key_blocks.get(row["name"])
            if key is None:
                continue
            deltas = {}
            for weight in (0.5, 1.0):
                key.value = weight
                bpy.context.view_layer.update()
                if key.value != weight:
                    raise RuntimeError("Requested shape-key weight was not applied")
                deltas[str(weight)] = _distance(neutral, _positions(mesh))
                if time.monotonic() > deadline:
                    raise TimeoutError("Source probe time budget exceeded")
            key.value = 0.0
            bpy.context.view_layer.update()
            if key.value != 0.0:
                raise RuntimeError("Shape-key weight did not return to zero")
            recovery = _distance(neutral, _positions(mesh))
            recovery_maximum = max(recovery_maximum, recovery)
            recovered += 1
            row.update(evaluated_max_displacement=deltas,
                       evaluated_verdict="pass" if all(value > EPSILON for value in deltas.values()) else "fail",
                       neutral_recovery_verdict="pass" if recovery <= EPSILON else "fail")
    except Exception as exc:
        probe_error = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            for key, value in values:
                key.value = value
            if rig.data.pose_position != pose:
                rig.data.pose_position = pose
            if (scene.frame_current, scene.frame_subframe) != (frame, subframe):
                scene.frame_set(frame, subframe=subframe)
            if tuple(bpy.context.selected_objects) != selected:
                for obj in bpy.context.view_layer.objects:
                    obj.select_set(obj in selected)
            if bpy.context.view_layer.objects.active != active:
                bpy.context.view_layer.objects.active = active
            bpy.context.view_layer.update()
            if any(key.value != value for key, value in values):
                raise RuntimeError("Original shape-key values did not restore")
            if (scene.frame_current, scene.frame_subframe) != (frame, subframe) or rig.data.pose_position != pose:
                raise RuntimeError("Frame or pose position did not restore")
            if tuple(bpy.context.selected_objects) != selected or bpy.context.view_layer.objects.active != active:
                raise RuntimeError("Selection did not restore")
            if original_geometry is not None and _distance(original_geometry, _positions(mesh)) > EPSILON:
                raise RuntimeError("Original evaluated geometry did not restore")
        except Exception as exc:
            restore_error = f"{type(exc).__name__}: {exc}"
    return probe_error, restore_error, recovered, recovery_maximum


def inspect_character_source(rig_id, mesh_id, max_vertices=10000, max_seconds=8.0):
    """Inspect one explicit rig/face source; delivery verdict can never be pass."""
    request_id = _request()
    if (not isinstance(rig_id, (str, int)) or isinstance(rig_id, bool)
            or not isinstance(mesh_id, (str, int)) or isinstance(mesh_id, bool)
            or type(max_vertices) is not int or not 1 <= max_vertices <= MAX_VERTICES
            or isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float))
            or not 0.01 <= max_seconds <= 15 or not math.isfinite(max_seconds)):
        return _error("INVALID_INPUT", "Expected rig/mesh identifiers and bounded numeric limits",
                      {"violations": [{"path": "$", "message": "Invalid source probe arguments"}]}, request_id)
    scene = bpy.context.scene

    def find(identifier):
        return scene.objects.get(str(identifier)) or next(
            (obj for obj in scene.objects if str(getattr(obj, "session_uid", "")) == str(identifier)), None)

    rig, mesh = find(rig_id), find(mesh_id)
    if rig is None or rig.type != "ARMATURE" or mesh is None or mesh.type != "MESH":
        return _error("OBJECT_NOT_FOUND", "An armature and mesh in the current scene are required",
                      {"rig_id": rig_id, "mesh_id": mesh_id}, request_id)
    deadline = time.monotonic() + max_seconds
    checks = []

    def check(identifier, verdict, **evidence):
        checks.append({"id": identifier, "verdict": verdict, **evidence})

    bones = {bone.name for bone in rig.data.bones if bone.use_deform}
    check("armature", "pass" if bones else "fail", deform_bones=len(bones))
    modifiers = [mod for mod in mesh.modifiers if mod.type == "ARMATURE" and mod.object == rig
                 and mod.show_viewport and mod.show_render and mod.use_vertex_groups]
    groups = {group.index for group in mesh.vertex_groups if group.name in bones}
    limit_reasons = []
    if len(mesh.data.vertices) > max_vertices:
        limit_reasons.append("vertex_limit")
    if len(mesh.data.loops) > max_vertices * 8:
        limit_reasons.append("loop_limit")
    bounded = not limit_reasons
    weighted = 0
    if bounded:
        weighted = sum(any(group.group in groups and math.isfinite(group.weight) and group.weight > 0
                           for group in vertex.groups) for vertex in mesh.data.vertices)
    skin = "fail" if not modifiers or not groups or not mesh.data.vertices else (
        "unverified" if not bounded else "pass" if weighted == len(mesh.data.vertices) else "fail")
    check("skin_binding", skin, vertex_count=len(mesh.data.vertices), weighted_vertices=weighted,
          enabled_armature_modifiers=len(modifiers))
    if not bounded:
        check("uv", "unverified", reasons=limit_reasons)
        check("materials", "unverified", reasons=limit_reasons)
    else:
        uv = mesh.data.uv_layers.active
        valid_uv = bool(uv and len(uv.data) and all(math.isfinite(v) for loop in uv.data for v in loop.uv))
        area = 0.0
        if valid_uv:
            for polygon in mesh.data.polygons:
                points = [uv.data[index].uv for index in polygon.loop_indices]
                area += abs(sum(a.x * b.y - b.x * a.y for a, b in zip(points, points[1:] + points[:1]))) / 2
        check("uv", "pass" if valid_uv and area > EPSILON else "fail", layer=uv.name if uv else None,
              area=area, scope="Finite active UV coordinates and nonzero total polygon UV area only")
        materials = bool(mesh.data.polygons) and all(
            polygon.material_index < len(mesh.material_slots)
            and mesh.material_slots[polygon.material_index].material is not None for polygon in mesh.data.polygons)
        check("materials", "pass" if materials else "fail", scope="Assigned nonempty material slots only; no PBR/export compatibility claim")
    keys = mesh.data.shape_keys
    missing = [name for name in ARKIT52_CHANNELS if not keys or keys.key_blocks.get(name) is None
               or keys.key_blocks.get(name) == keys.reference_key]
    check("arkit52_names", "fail" if missing else "pass", vocabulary=ARKIT_VOCABULARY, missing=missing)
    channels = []
    for name in ARKIT52_CHANNELS:
        key = keys.key_blocks.get(name) if keys else None
        row = {"name": name, "stored_delta_verdict": "unverified", "evaluated_verdict": "unverified",
               "neutral_recovery_verdict": "unverified"}
        if key is None or key == keys.reference_key:
            row["stored_delta_verdict"] = "fail"
        elif bounded and time.monotonic() <= deadline:
            row.update(_stored_delta(key))
        channels.append(row)
    check("stored_channel_deltas", _verdict(row["stored_delta_verdict"] for row in channels),
          epsilon=EPSILON, scope="Object-space stored relative-key coordinates")
    reasons = _probe_reasons(rig, mesh, keys)
    reasons.extend(limit_reasons)
    if time.monotonic() > deadline:
        reasons.append("time_budget")
    if missing:
        reasons.append("missing_channels")
    if skin != "pass":
        reasons.append("skin_binding_not_verified")
    if reasons:
        check("evaluated_channels", "unverified", reasons=reasons)
        check("neutral_recovery", "unverified", reasons=reasons)
        check("state_restoration", "pass", scope="Probe skipped; no state written")
    else:
        probe_error, restore_error, recovered, maximum = _probe(rig, mesh, keys, channels, deadline)
        evaluated = _verdict(row["evaluated_verdict"] for row in channels)
        check("evaluated_channels", evaluated, error=probe_error, weights=[0, 0.5, 1, 0])
        check("neutral_recovery", _verdict(row["neutral_recovery_verdict"] for row in channels),
              checked_channels=recovered, max_displacement=maximum, error=probe_error, epsilon=EPSILON)
        check("state_restoration", "fail" if restore_error else "pass", error=restore_error,
              scope="Original values, frame/subframe, selection, active object, pose position and evaluated geometry")
    source_verdict = _verdict(item["verdict"] for item in checks)
    for identifier in ("expression_quality", "export_roundtrip", "target_runtime"):
        check(identifier, "unverified", reason="Not tested by this source inspection")
    data = {
        "schema_version": 1, "rig": rig.name, "mesh": mesh.name, "vocabulary": ARKIT_VOCABULARY,
        "verdict": _verdict(item["verdict"] for item in checks), "source_verdict": source_verdict,
        "checks": checks, "channels": channels, "epsilon": EPSILON,
        "limits": {"max_vertices": max_vertices, "max_seconds": max_seconds},
        "scope": "Current Blender source only. No export, runtime, expression semantics or game-ready certification.",
    }
    return _result(envelope(request_id, "partial" if data["verdict"] == "unverified" else "complete", data, []))


TOOLS = {
    "inspect_character_source": {
        "fn": inspect_character_source,
        "description": "Inspect one armature/skinned face mesh, UV/material presence and exact ARKit52 keys. Bounded evaluated 0→0.5→1→0 probe temporarily sets key values and verifies restoration. Returns source evidence; export/runtime/quality remain unverified.",
        "inputSchema": {
            "type": "object", "properties": {
                "rig_id": {"type": ["string", "integer"]},
                "mesh_id": {"type": ["string", "integer"]},
                "max_vertices": {"type": "integer", "minimum": 1, "maximum": MAX_VERTICES, "default": 10000},
                "max_seconds": {"type": "number", "minimum": 0.01, "maximum": 15, "default": 8.0},
            }, "required": ["rig_id", "mesh_id"], "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

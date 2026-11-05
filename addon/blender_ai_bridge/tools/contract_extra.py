# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tools beyond the first observation slice."""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path

import bpy

from . import comfy_bridge, geometry, inspection, scene, vision
from .contract import _error, _request, _result, _observation_id
from .render import VIEW_DIRECTIONS, _image_result, _unique_path
from .vision_contract import envelope, observation_core, registry
from .state import capture_scene_state, restore_scene_state
from .contract_schemas import SCHEMAS


class SnapshotUnavailable(Exception):
    pass


def _record(observation):
    observation_id = _observation_id(observation)
    if not observation_id:
        raise ValueError("observation id is required")
    record = vision._load(observation_id)
    access_mode = observation.get("access_mode") if isinstance(observation, dict) else None
    if access_mode == "immutable_snapshot":
        raise SnapshotUnavailable(
            "Only pick_surface supports immutable_snapshot; this query still reads the live scene"
        )
    return observation_id, record


def _stale(record):
    return record.get("scene_revision") != vision._scene_revision()


def _weight_summary(mesh_obj):
    groups = list(mesh_obj.vertex_groups)
    stats = {group.index: [group.name, 0, 0.0] for group in groups[:200]}
    sums = []
    for vertex in mesh_obj.data.vertices:
        total = 0.0
        for membership in vertex.groups:
            total += membership.weight
            if membership.group in stats:
                stats[membership.group][1] += 1
                stats[membership.group][2] += membership.weight
        if vertex.groups:
            sums.append(total)
    entries = [
        {
            "name": name,
            "vertices": count,
            "mean": round(total / count, 5) if count else 0.0,
        }
        for name, count, total in stats.values()
    ]
    return {
        "groups": entries,
        "group_count": len(groups),
        "truncated": len(groups) > 200,
        "vertex_sum": {
            "min": round(min(sums), 5) if sums else None,
            "max": round(max(sums), 5) if sums else None,
            "mean": round(sum(sums) / len(sums), 5) if sums else None,
        },
    }


def _find_object(identifier):
    scene = bpy.context.scene
    obj = scene.objects.get(str(identifier))
    if obj is not None:
        return obj
    try:
        uid = int(identifier)
    except (TypeError, ValueError):
        return None
    return next((item for item in scene.objects if getattr(item, "session_uid", None) == uid), None)


def inspect_object(observation, object_id, fields=None, geometry_state="both", component_ids=None):
    request_id = _request()
    try:
        observation_id, record = _record(observation)
    except SnapshotUnavailable as exc:
        return _error("SNAPSHOT_GEOMETRY_UNAVAILABLE", str(exc), {"observation": observation}, request_id)
    except Exception as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    if _stale(record):
        return _error("STALE_OBSERVATION", "Observation is stale", {"observation_revision": record["scene_revision"]}, request_id)
    obj = _find_object(object_id)
    if obj is None:
        return _error("OBJECT_NOT_FOUND", f"Object '{object_id}' not found", {}, request_id)
    details = scene.get_object_details([obj.name])["objects"][0]
    data = {
        "observation_id": observation_id,
        "object": details,
        "object_id": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "fields": fields or [],
        "geometry_state": geometry_state,
        "component_ids": component_ids or [],
        "geometry_note": "authored and evaluated details are returned together; the request does not switch the scene.",
    }
    return _result(envelope(request_id, "complete", data, []))


def inspect_rig(observation, rig_id, states=None, fields=None, mesh_ids=None, region_component_ids=None):
    request_id = _request()
    try:
        observation_id, record = _record(observation)
    except SnapshotUnavailable as exc:
        return _error("SNAPSHOT_GEOMETRY_UNAVAILABLE", str(exc), {"observation": observation}, request_id)
    except Exception as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    if _stale(record):
        return _error("STALE_OBSERVATION", "Observation is stale", {"observation_revision": record["scene_revision"]}, request_id)
    obj = _find_object(rig_id)
    if obj is None or obj.type != "ARMATURE":
        return _error("OBJECT_NOT_FOUND", f"Armature '{rig_id}' not found", {}, request_id)
    states = set(states or ["rest", "evaluated_pose"])
    rest = []
    if "rest" in states:
        for bone in obj.data.bones:
            rest.append(
                {
                    "name": bone.name,
                    "parent": bone.parent.name if bone.parent else None,
                    "head_local": [round(float(value), 6) for value in bone.head_local],
                    "tail_local": [round(float(value), 6) for value in bone.tail_local],
                    "roll": round(float(getattr(bone, "roll", 0.0)), 6) if hasattr(bone, "roll") else None,
                    "matrix_local": [round(float(value), 6) for row in bone.matrix_local for value in row],
                    "use_connect": bool(bone.use_connect),
                    "use_deform": bool(bone.use_deform),
                }
            )
    pose = []
    if "pose" in states or "evaluated_pose" in states:
        for bone in obj.pose.bones:
            pose.append(
                {
                    "name": bone.name,
                    "matrix": [round(float(value), 6) for row in bone.matrix for value in row],
                    "location": [round(float(value), 6) for value in bone.location],
                    "rotation_mode": bone.rotation_mode,
                    "constraints": [
                        {
                            "name": c.name,
                            "type": c.type,
                            "target": getattr(getattr(c, "target", None), "name", None),
                            "influence": round(float(c.influence), 5),
                        }
                        for c in bone.constraints
                    ],
                }
            )
    meshes = []
    for name in mesh_ids or []:
        mesh_obj = bpy.context.scene.objects.get(name)
        if mesh_obj is None or mesh_obj.type != "MESH":
            continue
        meshes.append(
            {
                "name": mesh_obj.name,
                "vertex_groups": [group.name for group in mesh_obj.vertex_groups],
                "weights": _weight_summary(mesh_obj),
                "armature_modifiers": [m.name for m in mesh_obj.modifiers if m.type == "ARMATURE"],
                "shape_keys": [key.name for key in mesh_obj.data.shape_keys.key_blocks] if mesh_obj.data.shape_keys else [],
            }
        )
    data = {
        "observation_id": observation_id,
        "rig_id": obj.name,
        "session_uid": getattr(obj, "session_uid", None),
        "states": sorted(states),
        "fields": fields or [],
        "rest_bones": rest,
        "pose_bones": pose,
        "meshes": meshes,
        "region_component_ids": region_component_ids or [],
        "bone_count": len(obj.data.bones),
    }
    return _result(envelope(request_id, "complete", data, []))


def _prepare_capture_views(observation, delivery=None, allow_render_fallback=True):
    request_id = _request()
    try:
        observation_id, base = _record(observation)
    except SnapshotUnavailable as exc:
        return _error("SNAPSHOT_GEOMETRY_UNAVAILABLE", str(exc), {"observation": observation}, request_id)
    except Exception as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    if _stale(base):
        return _error("STALE_OBSERVATION", "Base observation is stale", {"observation_revision": base["scene_revision"]}, request_id)
    delivery = delivery or {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
    if delivery.get("image_delivery") == "verified_client_resource":
        return _error("CAPABILITY_UNAVAILABLE", "verified_client_resource delivery is not implemented", {"delivery": delivery}, request_id)
    if not allow_render_fallback:
        return _error("CAPABILITY_UNAVAILABLE", "Viewport capture is not implemented; allow render fallback", {}, request_id)
    return request_id, observation_id, base, delivery


def _preflight_capture_views(observation, delivery=None, allow_render_fallback=True, **_arguments):
    """Retain observation/stale precedence before no-effect capability refusal."""
    # Only an explicit unsupported request needs the early rejection path.
    # Normal capture still calls _prepare_capture_views in its handler below,
    # unconditionally checking _record then _stale before capture effects.
    if allow_render_fallback and (delivery or {}).get("image_delivery") != "verified_client_resource":
        return None
    prepared = _prepare_capture_views(observation, delivery, allow_render_fallback)
    return prepared if isinstance(prepared, dict) else None


def capture_views(observation, views, channels=None, delivery=None, allow_render_fallback=True, frames=None, isolation=None):
    prepared = _prepare_capture_views(observation, delivery, allow_render_fallback)
    if isinstance(prepared, dict):
        return prepared
    request_id, observation_id, base, delivery = prepared
    channels = list(channels or ["rgb"])
    unsupported = [channel for channel in channels if channel not in {"rgb", "object_id"}]
    if unsupported:
        return _error("CHANNEL_UNAVAILABLE", "Requested channels are unavailable", {"channels": unsupported}, request_id)
    missing = ["object_id"] if {"rgb", "object_id"}.issubset(set(channels)) else []
    mode = "object_id" if set(channels) == {"object_id"} else "rgb"
    if isolation and isolation.get("exclude_object_ids"):
        return _error("CAPABILITY_UNAVAILABLE", "Isolation exclude_object_ids is not implemented", {"isolation": isolation}, request_id)
    focus = (isolation or {}).get("include_object_ids") or []
    shots = []
    for item in views or []:
        if isinstance(item, str):
            key = item.strip()
            if key in {"scene_camera", "camera"}:
                shots.append({"view": "camera", "camera_id": None, "targets": []})
            elif key in VIEW_DIRECTIONS:
                shots.append({"view": key, "camera_id": None, "targets": []})
            else:
                return _error("INVALID_INPUT", f"Unknown view '{item}'", {}, request_id)
        elif isinstance(item, dict):
            kind = item.get("kind")
            if kind == "current_viewport":
                return _error("CAPABILITY_UNAVAILABLE", "Viewport capture is not implemented", {"view": item}, request_id)
            if kind == "diagnostic" and item.get("direction_world"):
                return _error("CAPABILITY_UNAVAILABLE", "direction_world views are not implemented", {"view": item}, request_id)
            camera_id = item.get("camera_id")
            name = item.get("name") or item.get("view")
            view_name = name if name in VIEW_DIRECTIONS else ("camera" if camera_id else "three_quarter")
            if kind == "scene_camera" and not camera_id:
                camera_id = getattr(bpy.context.scene.camera, "name", None)
            shots.append({"view": view_name, "camera_id": camera_id, "targets": list(item.get("target_object_ids") or [])})
        else:
            return _error("INVALID_INPUT", "views must contain strings or objects", {}, request_id)
    if not shots:
        shots = [{"view": "three_quarter", "camera_id": None, "targets": []}]
    frame_items = frames or [{"frame": base.get("frame", bpy.context.scene.frame_current), "subframe": 0.0}]
    frame_list = []
    for item in frame_items:
        if isinstance(item, dict):
            if float(item.get("subframe", 0.0)) != 0.0:
                return _error("CAPABILITY_UNAVAILABLE", "Subframe capture is not implemented", {"frame": item}, request_id)
            frame_list.append(int(item.get("frame", bpy.context.scene.frame_current)))
        else:
            frame_list.append(int(item))
    if len(shots) * len(frame_list) > 12:
        return _error("INVALID_INPUT", "At most 12 view/frame combinations are allowed", {}, request_id)
    width = max(256, min(int(base.get("width", 512)), 1024))
    height = max(256, min(int(base.get("height", 384)), 1024))
    scene_obj = bpy.context.scene
    state = capture_scene_state(scene_obj)
    restore_report = None
    saved_camera = scene_obj.camera
    saved_frame = scene_obj.frame_current
    records = []
    contents = []
    errors = []
    before = vision._scene_revision()
    try:
        for shot in shots:
            for frame in frame_list:
                try:
                    if shot["camera_id"]:
                        camera = scene_obj.objects.get(shot["camera_id"])
                        if camera is None or camera.type != "CAMERA":
                            raise ValueError(f"Camera '{shot['camera_id']}' not found")
                    result = vision.observe_scene(
                        mode=mode,
                        view=shot["view"],
                        frame=frame,
                        focus_objects=shot["targets"] or focus,
                        width=width,
                        height=height,
                        engine="auto",
                        samples=16,
                        camera_id=shot["camera_id"],
                    )
                    legacy = result.get("structuredContent") or {}
                    if legacy.get("isError"):
                        raise RuntimeError(legacy.get("error", "view capture failed"))
                    record = vision._load(legacy["observation_id"])
                    records.append(record)
                    contents.extend(result.get("content") or [])
                except Exception as exc:
                    errors.append({"view": shot, "frame": frame, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        scene_obj.camera = saved_camera
        scene_obj.frame_set(saved_frame)
        restore_report = restore_scene_state(scene_obj, state)
    after = vision._scene_revision()
    if not records:
        return _error("CAPABILITY_UNAVAILABLE", "No views were captured", {"errors": errors}, request_id)
    if restore_report and not restore_report.get("ok"):
        return _error(
            "STATE_RESTORE_FAILED",
            "Capture completed but the scene state could not be fully restored",
            {"restore": restore_report, "observations": [item["observation_id"] for item in records]},
            request_id,
        )
    if before != after:
        return _error(
            "STALE_OBSERVATION",
            "Scene revision changed during capture_views",
            {"before": before, "after": after, "observations": [item["observation_id"] for item in records]},
            request_id,
        )
    tile_width = int(records[0]["width"])
    tile_height = int(records[0]["height"])
    columns = min(4, max(1, math.ceil(math.sqrt(len(records)))))
    rows = math.ceil(len(records) / columns)
    sheet_path = _unique_path("capture-sheet")
    sheet_size = inspection._compose(
        [(record["image_path"], {"index": index}) for index, record in enumerate(records)],
        columns,
        rows,
        tile_width,
        tile_height,
        sheet_path,
    )
    tiles = [
        {
            "index": index,
            "observation_id": record["observation_id"],
            "x": (index % columns) * tile_width,
            "y": (index // columns) * tile_height,
            "width": tile_width,
            "height": tile_height,
        }
        for index, record in enumerate(records)
    ]
    sheet_result = _image_result(
        sheet_path,
        {
            "purpose": "capture_views",
            "columns": columns,
            "rows": rows,
            "tile_size": [tile_width, tile_height],
            "tiles": tiles,
        },
    )
    contents.extend(sheet_result.get("content") or [])
    cores = [observation_core(record) for record in records]
    artifacts = []
    transforms = []
    for index, record in enumerate(records):
        item = registry(record, index)
        artifacts.extend(item["artifacts"])
        transforms.extend(item["transforms"])
    data = {
        "base_observation_id": observation_id,
        "views": shots,
        "frames": frame_list,
        "channels": channels,
        "missing_channels": missing,
        "delivery": delivery,
        "observations": cores,
        "registry": {"artifacts": artifacts, "transforms": transforms},
        "contact_sheet": sheet_result.get("structuredContent") or {},
        "restore": restore_report,
        "allow_render_fallback": True,
        "errors": errors,
    }
    status = "partial" if errors or missing else "complete"
    return _result(envelope(request_id, status, data, contents, errors=errors))

def measure_geometry(observation, operation, scope, geometry_state="evaluated", tolerance_spec_id=None, point_refs=None, plane=None, other_scope=None):
    request_id = _request()
    try:
        observation_id, record = _record(observation)
    except SnapshotUnavailable as exc:
        return _error("SNAPSHOT_GEOMETRY_UNAVAILABLE", str(exc), {"observation": observation}, request_id)
    except Exception as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    if _stale(record):
        return _error("STALE_OBSERVATION", "Observation is stale", {"observation_revision": record["scene_revision"]}, request_id)
    if operation not in {"distance", "intersection"}:
        return _error("CAPABILITY_UNAVAILABLE", f"Operation '{operation}' is not implemented", {"operation": operation}, request_id)
    left = (scope or {}).get("object_ids") or []
    right = (other_scope or {}).get("object_ids") or []
    if not left or not right:
        return _error("INVALID_INPUT", "scope.object_ids and other_scope.object_ids are required", {}, request_id)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    a = geometry._eval_mesh(bpy.context.scene.objects[left[0]], depsgraph)
    b = geometry._eval_mesh(bpy.context.scene.objects[right[0]], depsgraph)
    overlaps = len(a.bvh.overlap(b.bvh))
    distance = 0.0 if overlaps else geometry._min_distance(a, b)
    value = overlaps if operation == "intersection" else distance
    data = {
        "observation_id": observation_id,
        "operation": operation,
        "geometry_state": geometry_state,
        "scope": scope,
        "other_scope": other_scope,
        "tolerance_spec_id": tolerance_spec_id,
        "result": {
            "value": value,
            "units": "count" if operation == "intersection" else "m",
            "semantics": "BVH overlap count" if operation == "intersection" else "Minimum sampled surface distance.",
        },
    }
    return _result(envelope(request_id, "complete", data, []))


def plan_next_view(observation, task_criteria, target_scope, allowed_modes, coverage_artifact_id=None, budget_spec_id=None):
    request_id = _request()
    try:
        observation_id, record = _record(observation)
    except SnapshotUnavailable as exc:
        return _error("SNAPSHOT_GEOMETRY_UNAVAILABLE", str(exc), {"observation": observation}, request_id)
    except Exception as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    allowed = set(allowed_modes or ["orbit"])
    current = record.get("view")
    suggestions = []
    if "orbit" in allowed:
        for view in ("front", "right", "back", "left", "top", "three_quarter"):
            if view != current:
                suggestions.append({"mode": "orbit", "view": view, "reason": "Orthogonal or complementary view for uncovered surfaces."})
    if "detail_crop" in allowed:
        suggestions.append({"mode": "detail_crop", "rectangle": {"x": int(record["width"] * 0.375), "y": int(record["height"] * 0.375), "width": max(16, int(record["width"] * 0.25)), "height": max(16, int(record["height"] * 0.25))}, "reason": "Higher-resolution look at the current centre."})
    if "isolate" in allowed:
        suggestions.append({"mode": "isolate", "object_ids": (target_scope or {}).get("object_ids") or [], "reason": "Remove occluders and inspect the target geometry."})
    if "frame_sample" in allowed:
        suggestions.append({"mode": "frame_sample", "frames": [bpy.context.scene.frame_start, bpy.context.scene.frame_end], "reason": "Check animation endpoints."})
    data = {
        "observation_id": observation_id,
        "current_view": current,
        "criteria": task_criteria,
        "target_scope": target_scope,
        "allowed_modes": list(allowed),
        "coverage_artifact_id": coverage_artifact_id,
        "budget_spec_id": budget_spec_id,
        "suggestions": suggestions[:6],
        "note": "Heuristic ordering; no arbitrary acceptance thresholds are implied.",
    }
    return _result(envelope(request_id, "partial", data, []))


def validate_task_result(task_id, criteria, observation_ids, evidence_artifact_ids, allow_additional_readonly_checks=False, comparison_artifact_id=None):
    request_id = _request()
    records = []
    for observation_id in observation_ids or []:
        try:
            records.append(vision._load(observation_id))
        except Exception:
            pass
    verdicts = []
    for criterion in criteria or []:
        required = [str(item).lower() for item in criterion.get("required_evidence", [])]
        if not records:
            verdict = "unverified"
            reason = "No valid observation was supplied."
        else:
            verdict = "unverified"
            reason = "Evidence labels and observations do not establish a measured criterion result."
        verdicts.append(
            {
                "criterion_id": criterion.get("criterion_id"),
                "statement": criterion.get("statement"),
                "verdict": verdict,
                "reason": reason,
                "required_evidence": required,
                "evidence_ids_supplied": bool(evidence_artifact_ids),
            }
        )
    data = {
        "task_id": task_id,
        "observation_ids": observation_ids,
        "evidence_artifact_ids": evidence_artifact_ids,
        "comparison_artifact_id": comparison_artifact_id,
        "allow_additional_readonly_checks": allow_additional_readonly_checks,
        "verdicts": verdicts,
        "note": "This validator checks evidence presence only; it does not invent tolerances or visual judgments.",
    }
    return _result(envelope(request_id, "partial", data, []))


def _artifact_image(artifact_id):
    text = str(artifact_id or "")
    if not text.startswith("artifact-"):
        raise ValueError("image_artifact_id must be a registry artifact id")
    rest = text[len("artifact-"):]
    for suffix, role in (("-source", "source"), ("-delivered", "delivered")):
        if not rest.endswith(suffix):
            continue
        observation_id = rest[: -len(suffix)]
        record = vision._load(observation_id)
        path = record.get("source_image_path") if role == "source" else record.get("image_path")
        path = path or record.get("image_path")
        if not path or not Path(path).is_file():
            raise FileNotFoundError(f"Artifact image is unavailable: {artifact_id}")
        return record, Path(path)
    raise ValueError("image_artifact_id must end with -source or -delivered")


def analyze_reference(
    image_artifact_id,
    analyses=None,
    model_ids=None,
    requested_use="visual_hypothesis",
    delivery=None,
    known_metadata=None,
    _segmentation_prompt=None,
):
    request_id = _request()
    delivery = delivery or {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
    if delivery.get("image_delivery") == "verified_client_resource":
        return _error("CAPABILITY_UNAVAILABLE", "verified_client_resource delivery is not implemented", {"delivery": delivery}, request_id)
    try:
        record, image_path = _artifact_image(image_artifact_id)
    except (ValueError, FileNotFoundError) as exc:
        return _error("ARTIFACT_UNAVAILABLE", str(exc), {"image_artifact_id": image_artifact_id}, request_id)
    known_metadata = known_metadata or {}
    analyses = analyses or ["depth"]
    kinds = []
    segmentation_prompt = str(_segmentation_prompt or known_metadata.get("segmentation_prompt") or "")
    for item in analyses:
        if isinstance(item, str):
            kind, prompt = item.strip(), ""
        elif isinstance(item, dict):
            kind = str(item.get("kind") or item.get("analysis") or "").strip()
            prompt = str(item.get("prompt") or "")
        else:
            return _error("INVALID_INPUT", "analyses must contain strings or objects", {}, request_id)
        if kind not in {"depth", "normals", "segmentation"}:
            return _error("MODEL_UNAVAILABLE", f"Analysis '{kind}' is not available", {"analyses": analyses}, request_id)
        if kind not in kinds:
            kinds.append(kind)
        if prompt:
            segmentation_prompt = prompt
    model_ids = model_ids or []
    for kind in kinds:
        if kind in {"depth", "normals"}:
            if model_ids and not any("moge" in str(model).lower() for model in model_ids):
                return _error("MODEL_UNAVAILABLE", "Depth/normals require MoGe", {"model_ids": model_ids}, request_id)
        if kind == "segmentation":
            if model_ids and not any("sam3" in str(model).lower() for model in model_ids):
                return _error("MODEL_UNAVAILABLE", "Segmentation requires SAM3", {"model_ids": model_ids}, request_id)
            if not segmentation_prompt:
                return _error("INVALID_INPUT", "Segmentation requires known_metadata.segmentation_prompt", {}, request_id)
    try:
        result = comfy_bridge.analyze(
            image_path,
            kinds,
            segmentation_prompt=segmentation_prompt,
            fov_x_degrees=float(known_metadata.get("fov_x_degrees") or 0.0),
            timeout=int(known_metadata.get("timeout_seconds") or 600),
        )
    except Exception as exc:
        return _error("MODEL_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"comfy_url": comfy_bridge.BASE_URL}, request_id)
    predictions = []
    contents = []
    for image in result["images"]:
        kind = image["kind"]
        meta = {
            "kind": kind,
            "model": comfy_bridge.MOGE_MODEL if kind in {"depth", "normals"} else comfy_bridge.SAM3_CHECKPOINT,
            "prompt_id": image.get("prompt_id"),
            "sha256": image.get("sha256"),
        }
        if kind == "depth":
            meta.update(
                {
                    "scale_status": "relative",
                    "units": None,
                    "representation": "relative_depth",
                    "larger_values_mean": "unknown",
                    "note": "MoGe PNG preview; not metric camera_z or ray_distance.",
                }
            )
        elif kind == "normals":
            meta.update(
                {
                    "space": "unknown",
                    "surface_definition": "model_estimated",
                    "raw_encoding": "rgb_zero_one",
                    "note": "OpenGL normal preview; not geometric or shading normals from the mesh.",
                }
            )
        else:
            meta.update(
                {
                    "prompt": segmentation_prompt,
                    "note": "SAM3 promptable mask; not semantic ground truth.",
                }
            )
        provenance = {
            "origin": "model_estimated",
            "method": "ComfyUI MoGe v2" if kind in {"depth", "normals"} else "ComfyUI SAM3",
            "producer": f"ComfyUI at {comfy_bridge.BASE_URL}",
            "model": {
                "identifier": meta["model"],
                "revision": None,
                "weights_sha256": None,
            },
            "input_ids": [image_artifact_id],
            "confidence": None,
            "confidence_kind": "not_applicable",
        }
        meta["provenance"] = provenance
        image_result = _image_result(image["path"], meta)
        contents.extend(image_result.get("content") or [])
        predictions.append(
            {
                "kind": kind,
                "path": image["path"],
                "sha256": image.get("sha256"),
                "size_bytes": image.get("size_bytes"),
                **meta,
            }
        )
    if not contents:
        return _error("IMAGE_NOT_DELIVERED", "ComfyUI produced no deliverable image", {"jobs": result.get("jobs")}, request_id)
    warnings = []
    if "depth" in kinds and requested_use == "task_evidence":
        warnings.append("Depth is relative; it is not a metric measurement and cannot be task evidence without calibration.")
    data = {
        "source_artifact_id": image_artifact_id,
        "source_observation_id": record["observation_id"],
        "analyses": kinds,
        "requested_use": requested_use,
        "model_ids": model_ids,
        "predictions": predictions,
        "jobs": result.get("jobs") or [],
        "comfy_url": result.get("comfy_url"),
        "delivery": delivery,
        "warnings": warnings,
        "observations": [observation_core(record)],
        "registry": registry(record),
    }
    return _result(
        envelope(
            request_id,
            "partial" if warnings else "complete",
            data,
            contents,
            provenance_value="model_estimated",
        )
    )


def segment_reference(
    image_artifact_id,
    prompt,
    model_ids=None,
    requested_use="visual_hypothesis",
    delivery=None,
):
    """Promptable SAM3 segmentation on an existing observation image (extension tool)."""
    prompt = str(prompt or "").strip()
    if not prompt:
        return _error("INVALID_INPUT", "prompt must be a non-empty string", {}, _request())
    return analyze_reference(
        image_artifact_id,
        analyses=["segmentation"],
        model_ids=model_ids or ["sam3"],
        requested_use=requested_use,
        delivery=delivery,
        known_metadata={},
        _segmentation_prompt=prompt,
    )


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "inspect_object": {
        "fn": inspect_object,
        "description": "Inspect one object in a canonical observation; returns authored/evaluated details and geometry-state context.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                "object_id": {"type": "string"},
                "fields": {"type": "array", "items": {"type": "string"}, "default": []},
                "geometry_state": {"type": "string", "enum": ["authored", "evaluated", "both"], "default": "both"},
                "component_ids": {"type": "array", "items": {"type": "string"}, "default": []},
            },
            "required": ["object_id"],
        },
        "annotations": READ_ONLY,
    },
    "inspect_rig": {
        "fn": inspect_rig,
        "description": "Inspect a rig in a canonical observation: rest and pose bones, constraints, meshes and shape keys.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                "rig_id": {"type": "string"},
                "states": {"type": "array", "items": {"type": "string"}, "default": ["rest", "pose"]},
                "fields": {"type": "array", "items": {"type": "string"}, "default": []},
                "mesh_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "region_component_ids": {"type": "array", "items": {"type": "string"}, "default": []},
            },
            "required": ["rig_id"],
        },
        "annotations": READ_ONLY,
    },
    "capture_views": {
        "fn": capture_views,
        "description": "Capture named views/cameras and frames as per-view canonical observations plus a contact sheet with tile bounds and a merged registry.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                "views": {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "object"}]}, "default": []},
                "channels": {"type": "array", "items": {"type": "string"}, "default": ["rgb"]},
                "delivery": {"type": "object"},
                "allow_render_fallback": {"type": "boolean", "default": True},
                "frames": {"type": "array", "items": {"type": "integer"}, "default": []},
                "isolation": {"type": "object"},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "measure_geometry": {
        "fn": measure_geometry,
        "description": "Measure minimum surface distance or intersection count between two object scopes in a canonical observation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                "operation": {"type": "string", "enum": ["distance", "section", "intersection", "nearest_surface", "local_surface"]},
                "scope": {"type": "object"},
                "other_scope": {"type": "object"},
                "geometry_state": {"type": "string", "enum": ["authored", "evaluated"], "default": "evaluated"},
                "tolerance_spec_id": {"type": ["string", "null"], "default": None},
            },
            "required": ["operation", "scope"],
        },
        "annotations": READ_ONLY,
    },
    "plan_next_view": {
        "fn": plan_next_view,
        "description": "Suggest the next useful observation view or crop from allowed modes and task criteria.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                "task_criteria": {"type": "array", "items": {"type": "object"}, "default": []},
                "target_scope": {"type": "object"},
                "allowed_modes": {"type": "array", "items": {"type": "string"}, "default": ["orbit"]},
                "coverage_artifact_id": {"type": "string"},
                "budget_spec_id": {"type": "string"},
            },
        },
        "annotations": READ_ONLY,
    },
    "validate_task_result": {
        "fn": validate_task_result,
        "description": "Check task criteria against supplied observations/evidence. It verifies evidence presence, not artistic quality.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "criteria": {"type": "array", "items": {"type": "object"}, "default": []},
                "observation_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "evidence_artifact_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "comparison_artifact_id": {"type": "string"},
                "allow_additional_readonly_checks": {"type": "boolean", "default": False},
            },
            "required": ["task_id"],
        },
        "annotations": READ_ONLY,
    },
    "analyze_reference": {
        "fn": analyze_reference,
        "description": "Strict contract analysis of a source artifact with local ComfyUI MoGe: relative depth and OpenGL normals. Returns model_estimated predictions and images; depth is not metric. Does not accept a segmentation prompt; use segment_reference for SAM3.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_artifact_id": {"type": "string"},
                "analyses": {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "object"}]}, "default": ["depth"]},
                "model_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "requested_use": {"type": "string", "enum": ["visual_hypothesis", "alignment_assistance", "task_evidence"], "default": "visual_hypothesis"},
                "delivery": {"type": "object"},
                "known_metadata": {"type": "object"},
            },
            "required": ["image_artifact_id"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },    "segment_reference": {
        "fn": segment_reference,
        "description": (
            "Promptable SAM3 segmentation on an existing image artifact. Extension beyond the 12-tool "
            "Agent Eyes contract because the contract's analyze_reference has no prompt field."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_artifact_id": {"type": "string", "minLength": 1},
                "prompt": {"type": "string", "minLength": 1},
                "model_ids": {"type": "array", "items": {"type": "string"}, "default": ["sam3"]},
                "requested_use": {
                    "type": "string",
                    "enum": ["visual_hypothesis", "alignment_assistance", "task_evidence"],
                    "default": "visual_hypothesis",
                },
                "delivery": {"type": "object"},
            },
            "required": ["image_artifact_id", "prompt"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },

}

for _name, _spec in TOOLS.items():
    if _name in SCHEMAS:
        _spec["inputSchema"] = SCHEMAS[_name]

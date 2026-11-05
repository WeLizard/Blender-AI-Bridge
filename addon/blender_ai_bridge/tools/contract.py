# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract-facing vision tools: canonical observations, registry and envelopes."""

from __future__ import annotations

import json
import uuid

import bpy

from . import surface as surface_module, vision
from .contract_schemas import SCHEMAS
from .vision_contract import (
    envelope,
    error as error_envelope,
    image_transform,
    invert_affine,
    observation_core,
    registry,
    source_size,
)

SESSION_DEFAULT = "blender"
IMAGE_DELIVERY = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}


def _result(env, content=None):
    content = content if content is not None else env.get("content", [])
    return {"content": content, "structuredContent": env, "isError": env.get("status") == "error"}


def _error(code, reason, details=None, request_id=None):
    env = error_envelope(request_id, code, reason, details)
    return {
        "content": [{"type": "text", "text": json.dumps(env, ensure_ascii=False)}],
        "structuredContent": env,
        "isError": True,
    }


def _request():
    return uuid.uuid4().hex


def _legacy(result):
    return result.get("structuredContent") or {}


def _compact_snapshot(record):
    snapshot = record.get("snapshot") or {}
    keep = (
        "scene", "object_count", "counts_by_type", "root_count", "roots", "active",
        "selected", "mode", "frame", "frame_range", "camera", "engine", "resolution",
        "units", "unit_scale", "collections", "world",
    )
    summary = {key: snapshot[key] for key in keep if key in snapshot}
    summary.update(
        {
            "snapshot_uri": record.get("snapshot_uri"),
            "snapshot_sha256": record.get("snapshot_sha256"),
            "note": "Full scene snapshot is stored at snapshot_uri; this response carries a compact summary.",
        }
    )
    return summary


def _observation_id(value):
    if isinstance(value, dict):
        return value.get("observation_id") or (value.get("observation") or {}).get("observation_id")
    return str(value) if value else ""


def _build(request_id, legacy, record, content, extra=None, status="complete", errors=None):
    core = observation_core(record)
    record["canonical"] = core
    vision._save(record)
    data = {**legacy, **(extra or {}), "observations": [core], "registry": registry(record)}
    env = envelope(request_id, status, data, content, errors=errors)
    return _result(env, content)


def _stale(record):
    return record.get("scene_revision") != vision._scene_revision()


def get_capabilities(session_id=SESSION_DEFAULT, client_profile_id=""):
    request_id = _request()
    if not isinstance(session_id, str) or not session_id.strip():
        return _error("INVALID_INPUT", "session_id must be a non-empty string", {"session_id": session_id}, request_id)
    data = vision.get_capabilities(session_id.strip(), client_profile_id or "")
    return _result(envelope(request_id, "complete", data, []))


def _prepare_observe_scene(
    session_id=SESSION_DEFAULT,
    view=None,
    channels=None,
    consistency="live_revision_guarded",
    allow_partial=True,
    delivery=None,
    scope=None,
    mode=None,
    frame=None,
    focus_objects=None,
    width=1024,
    height=768,
    engine="auto",
    samples=16,
):
    request_id = _request()
    if not isinstance(session_id, str) or not session_id.strip():
        return _error("INVALID_INPUT", "session_id must be a non-empty string", {"session_id": session_id}, request_id)
    try:
        vision.require_session(session_id.strip())
    except Exception as exc:
        return _error("SESSION_NOT_FOUND", str(exc), {"session_id": session_id}, request_id)
    delivery = delivery or IMAGE_DELIVERY
    if delivery.get("image_delivery") == "verified_client_resource":
        return _error("CAPABILITY_UNAVAILABLE", "verified_client_resource delivery is not implemented", {"delivery": delivery}, request_id)
    channels = list(channels or ["rgb"])
    unsupported = [channel for channel in channels if channel not in {"rgb", "object_id"}]
    if unsupported and not allow_partial:
        return _error("CHANNEL_UNAVAILABLE", "Requested channels are unavailable", {"channels": unsupported}, request_id)
    mode = mode or ("object_id" if "object_id" in channels else "rgb")
    contract_view = view if isinstance(view, dict) else None
    internal_view = "camera"
    if isinstance(view, str) and view:
        key = view.strip().lower()
        if key in {"scene_camera", "camera"}:
            internal_view = "camera"
        elif key == "diagnostic":
            internal_view = "three_quarter"
        elif key == "current_viewport":
            return _error(
                "CAPABILITY_UNAVAILABLE",
                "A true viewport capture with a pick-compatible camera is not implemented; use scene_camera or a diagnostic view",
                {"view": view},
                request_id,
            )
        else:
            internal_view = view
    camera_id = None
    extra = {"session_id": session_id, "requested_channels": channels, "unavailable_channels": unsupported}
    if contract_view:
        kind = contract_view.get("kind")
        if kind == "current_viewport":
            return _error(
                "CAPABILITY_UNAVAILABLE",
                "A true viewport capture with a pick-compatible camera is not implemented; use scene_camera or a diagnostic view",
                {"view": contract_view},
                request_id,
            )
        if kind == "scene_camera":
            internal_view = "camera"
            camera_id = contract_view.get("camera_id")
        elif kind == "diagnostic":
            if contract_view.get("direction_world"):
                return _error(
                    "CAPABILITY_UNAVAILABLE",
                    "direction_world cameras are not implemented; use a view preset or scene_camera",
                    {"view": contract_view},
                    request_id,
                )
            internal_view = "three_quarter"
            extra["diagnostic_projection"] = contract_view.get("projection", "perspective")
        else:
            return _error("INVALID_INPUT", f"Unknown view kind: {kind!r}", {"view": contract_view}, request_id)
        resolution = contract_view.get("resolution") or {}
        width = int(resolution.get("width", width))
        height = int(resolution.get("height", height))
        if contract_view.get("target_object_ids"):
            focus_objects = list(contract_view["target_object_ids"])
    if scope and scope.get("object_ids"):
        focus_objects = list(scope["object_ids"])
    scene = bpy.context.scene
    if camera_id:
        camera = scene.objects.get(camera_id)
        if camera is None or camera.type != "CAMERA":
            return _error("OBJECT_NOT_FOUND", f"Camera '{camera_id}' not found", {"camera_id": camera_id}, request_id)
    return (request_id, delivery, channels, unsupported, mode, internal_view, camera_id, extra, focus_objects, width, height)


def _preflight_observe_scene(**arguments):
    """Trusted scene-no-effect validation; existing session metadata may be touched."""
    prepared = _prepare_observe_scene(**arguments)
    return prepared if isinstance(prepared, dict) else None


def observe_scene(
    session_id=SESSION_DEFAULT,
    view=None,
    channels=None,
    consistency="live_revision_guarded",
    allow_partial=True,
    delivery=None,
    scope=None,
    mode=None,
    frame=None,
    focus_objects=None,
    width=1024,
    height=768,
    engine="auto",
    samples=16,
):
    prepared = _prepare_observe_scene(**locals())
    if isinstance(prepared, dict):
        return prepared
    request_id, delivery, channels, unsupported, mode, internal_view, camera_id, extra, focus_objects, width, height = prepared
    legacy_result = vision.observe_scene(
        mode=mode,
        view=internal_view,
        frame=frame,
        focus_objects=focus_objects or [],
        width=width,
        height=height,
        engine=engine,
        samples=samples,
        consistency=consistency,
        camera_id=camera_id,
    )
    legacy = _legacy(legacy_result)
    if legacy.get("isError"):
        return _error("INVALID_INPUT", legacy.get("error", "Observation failed"), legacy, request_id)
    restore = legacy.get("restore") or {}
    if restore and not restore.get("ok"):
        return _error(
            "STATE_RESTORE_FAILED",
            "Observation completed but the scene state could not be fully restored",
            {"restore": restore, "observation_id": legacy.get("observation_id")},
            request_id,
        )
    record = vision._load(legacy["observation_id"])
    missing = list(record.get("missing_channels") or [])
    for channel in unsupported:
        if channel not in missing:
            missing.append(channel)
    record["missing_channels"] = missing
    record["requested_channels"] = channels
    legacy["missing_channels"] = missing
    legacy["requested_channels"] = channels
    legacy.pop("snapshot", None)
    extra["snapshot_summary"] = _compact_snapshot(record)
    extra["snapshot_uri"] = record.get("snapshot_uri")
    if delivery.get("numeric_delivery") == "artifact_reference":
        extra["snapshot_ref"] = {
            "uri": record.get("snapshot_uri"),
            "sha256": record.get("snapshot_sha256"),
        }
    snapshot_geometry = bool(record.get("geometry_snapshot"))
    status = "partial" if missing or (consistency == "immutable_snapshot" and not snapshot_geometry) else "complete"
    if consistency == "immutable_snapshot":
        if snapshot_geometry:
            extra["consistency_note"] = (
                "The image and evaluated mesh geometry/camera are frozen at observation time; "
                "immutable_snapshot picks use the stored snapshot and do not consult the live scene."
            )
        else:
            extra["consistency_note"] = (
                "Geometry snapshot unavailable: "
                + str(record.get("geometry_snapshot_note") or "unknown reason")
            )
    extra["consistency"] = consistency
    extra["snapshot_geometry"] = snapshot_geometry
    extra["geometry_snapshot_uri"] = record.get("geometry_snapshot_uri")
    extra["geometry_snapshot_triangles"] = record.get("geometry_snapshot_triangles")
    extra["delivery"] = delivery
    return _build(request_id, legacy, record, legacy_result.get("content", []), extra, status=status)


def crop_observation(
    observation_id,
    source_image_artifact_id="",
    rectangle=None,
    coordinate_space="source_pixels",
    resampling="none",
    delivery=None,
    display_transform_id="",
    x0=None,
    y0=None,
    x1=None,
    y1=None,
    padding=0,
):
    request_id = _request()
    delivery = delivery or IMAGE_DELIVERY
    if delivery.get("image_delivery") == "verified_client_resource":
        return _error("CAPABILITY_UNAVAILABLE", "verified_client_resource delivery is not implemented", {"delivery": delivery}, request_id)
    if resampling != "none":
        return _error("CAPABILITY_UNAVAILABLE", "Resampling is not implemented; use resampling='none'", {"resampling": resampling}, request_id)
    record = vision._load(observation_id)
    artifact = source_image_artifact_id or f"artifact-{observation_id}-source"
    source_artifact = f"artifact-{observation_id}-source"
    delivered_artifact = f"artifact-{observation_id}-delivered"
    if artifact != source_artifact:
        return _error("INVALID_INPUT", "source_image_artifact_id must be the source_image artifact", {"artifact": artifact}, request_id)
    if rectangle:
        x0, y0 = rectangle["x"], rectangle["y"]
        x1, y1 = x0 + rectangle["width"], y0 + rectangle["height"]
    if None in (x0, y0, x1, y1):
        return _error("INVALID_INPUT", "rectangle or x0/y0/x1/y1 is required", {}, request_id)
    source_width, source_height = source_size(record)
    if coordinate_space == "display_pixels":
        if display_transform_id != f"transform-{observation_id}":
            return _error(
                "INVALID_INPUT",
                "display_transform_id must bind this observation's delivered image",
                {"display_transform_id": display_transform_id},
                request_id,
            )
        if x0 < 0 or y0 < 0 or x1 > record["width"] or y1 > record["height"] or x1 <= x0 or y1 <= y0:
            return _error(
                "OUT_OF_BOUNDS",
                "Crop rectangle is outside the delivered image",
                {"rectangle": [x0, y0, x1, y1], "delivered_size": [record["width"], record["height"]]},
                request_id,
            )
        matrix = image_transform(record)["source_to_delivered"]
        try:
            inverse = invert_affine(matrix)
        except ValueError:
            return _error(
                "CAPABILITY_UNAVAILABLE",
                "Display transform is not invertible",
                {"source_to_delivered": matrix},
                request_id,
            )
        corners = [
            (inverse[0][0] * x + inverse[0][1] * y + inverse[0][2], inverse[1][0] * x + inverse[1][1] * y + inverse[1][2])
            for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        ]
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        if len({round(value, 6) for value in xs}) != 2 or len({round(value, 6) for value in ys}) != 2:
            return _error(
                "CAPABILITY_UNAVAILABLE",
                "Crops of rotated display transforms are not axis-aligned; request explicit source pixels",
                {"rectangle": [x0, y0, x1, y1], "source_corners": corners},
                request_id,
            )
        mapped = (min(xs), min(ys), max(xs), max(ys))
        if any(abs(value - round(value)) > 1e-6 for value in mapped):
            return _error(
                "AMBIGUOUS_TARGET",
                "Display rectangle maps to fractional source pixels; request explicit source pixels",
                {"rectangle": [x0, y0, x1, y1], "source_rectangle": list(mapped)},
                request_id,
            )
        x0, y0, x1, y1 = (int(round(value)) for value in mapped)
        if x0 < 0 or y0 < 0 or x1 > source_width or y1 > source_height or x1 <= x0 or y1 <= y0:
            return _error(
                "OUT_OF_BOUNDS",
                "Mapped crop rectangle is outside the source image",
                {"source_rectangle": [x0, y0, x1, y1], "source_size": [source_width, source_height]},
                request_id,
            )
    else:
        if x0 < 0 or y0 < 0 or x1 > source_width or y1 > source_height or x1 <= x0 or y1 <= y0:
            return _error(
                "OUT_OF_BOUNDS",
                "Crop rectangle is outside the source image",
                {"rectangle": [x0, y0, x1, y1], "source_size": [source_width, source_height]},
                request_id,
            )
    legacy_result = vision.crop_observation(observation_id, x0, y0, x1, y1)
    legacy = _legacy(legacy_result)
    new_record = vision._load(legacy["observation_id"])
    return _build(
        request_id,
        legacy,
        new_record,
        legacy_result.get("content", []),
        {
            "source_image_artifact_id": artifact,
            "delivered_artifact_id": delivered_artifact,
            "coordinate_space": coordinate_space,
            "display_transform_id": display_transform_id or None,
            "source_rectangle": [x0, y0, x1, y1],
            "resampling": resampling,
            "delivery": delivery,
        },
    )


def pick_surface(
    observation=None,
    image_artifact_id="",
    pixel=None,
    layer_policy="first_visible",
    include_uv_overlap_impact=False,
    pixel_transform_id="",
    object_ids=None,
    uv_set_id="",
    observation_id="",
    x=None,
    y=None,
    object_name="",
    allow_stale=False,
):
    request_id = _request()
    observation_id = _observation_id(observation) or observation_id
    if not observation_id:
        return _error("INVALID_INPUT", "observation is required", {}, request_id)
    record = vision._load(observation_id)
    access_mode = observation.get("access_mode") if isinstance(observation, dict) else None
    if access_mode == "immutable_snapshot" and not record.get("geometry_snapshot"):
        return _error(
            "SNAPSHOT_GEOMETRY_UNAVAILABLE",
            "Observation was captured without frozen geometry; immutable_snapshot pick is unavailable",
            {"observation": observation},
            request_id,
        )
    coordinate_space = pixel.get("coordinate_space", "source_pixels") if pixel else "source_pixels"
    if pixel:
        x, y = pixel.get("x"), pixel.get("y")
    if x is None or y is None:
        return _error("INVALID_INPUT", "pixel.x and pixel.y are required", {}, request_id)
    source_width, source_height = source_size(record)
    source_artifact = f"artifact-{observation_id}-source"
    delivered_artifact = f"artifact-{observation_id}-delivered"
    artifact = image_artifact_id or (source_artifact if coordinate_space == "source_pixels" else "")
    if coordinate_space == "source_pixels":
        if artifact != source_artifact:
            return _error("INVALID_INPUT", "source_pixels requires the source_image artifact", {"artifact": artifact}, request_id)
        if not (0 <= float(x) < source_width and 0 <= float(y) < source_height):
            return _error(
                "OUT_OF_BOUNDS",
                "pixel is outside the source raster",
                {"pixel": {"x": x, "y": y}, "source_size": {"width": source_width, "height": source_height}},
                request_id,
            )
        source_x, source_y = float(x), float(y)
    elif coordinate_space == "display_pixels":
        if artifact != delivered_artifact:
            return _error("INVALID_INPUT", "display_pixels requires the delivered_image artifact", {"artifact": artifact}, request_id)
        if pixel_transform_id != f"transform-{observation_id}":
            return _error(
                "INVALID_INPUT",
                "pixel_transform_id must bind this observation's delivered image",
                {"pixel_transform_id": pixel_transform_id},
                request_id,
            )
        width, height = int(record["width"]), int(record["height"])
        if not (0 <= float(x) < width and 0 <= float(y) < height):
            return _error(
                "OUT_OF_BOUNDS",
                "pixel is outside the delivered raster",
                {"pixel": {"x": x, "y": y}, "delivered_size": {"width": width, "height": height}},
                request_id,
            )
        matrix = image_transform(record)["source_to_delivered"]
        try:
            inverse = invert_affine(matrix)
        except ValueError:
            return _error(
                "CAPABILITY_UNAVAILABLE",
                "Display transform is not invertible",
                {"source_to_delivered": matrix},
                request_id,
            )
        source_x = inverse[0][0] * float(x) + inverse[0][1] * float(y) + inverse[0][2]
        source_y = inverse[1][0] * float(x) + inverse[1][1] * float(y) + inverse[1][2]
        if not (0 <= source_x < source_width and 0 <= source_y < source_height):
            return _error(
                "OUT_OF_BOUNDS",
                "Mapped pixel is outside the source raster",
                {"pixel": [source_x, source_y], "source_size": {"width": source_width, "height": source_height}},
                request_id,
            )
    else:
        return _error("CAPABILITY_UNAVAILABLE", f"Unsupported coordinate space: {coordinate_space}", {"pixel": pixel}, request_id)
    if layer_policy not in {"first_visible", "selected_objects_only", "all_intersections"}:
        return _error("CAPABILITY_UNAVAILABLE", f"Unsupported layer policy: {layer_policy}", {"layer_policy": layer_policy}, request_id)
    if layer_policy == "selected_objects_only" and not object_ids:
        return _error("INVALID_INPUT", "object_ids is required for selected_objects_only", {}, request_id)
    object_name = object_ids[0] if layer_policy == "selected_objects_only" and len(object_ids or []) == 1 else ""
    if access_mode == "immutable_snapshot":
        from . import geometry_snapshot
        snapshot = geometry_snapshot.load(record)
        if snapshot is None:
            return _error(
                "SNAPSHOT_GEOMETRY_UNAVAILABLE",
                "The frozen geometry file is missing or unreadable; capture a new immutable observation",
                {"observation_id": observation_id, "uri": record.get("geometry_snapshot_uri")},
                request_id,
            )
        legacy = geometry_snapshot.pick(
            record,
            snapshot,
            source_x,
            source_y,
            (int(x), int(y)),
            layer_policy=layer_policy,
            object_ids=object_ids if layer_policy == "selected_objects_only" else None,
            object_name=object_name,
            uv_set_id=uv_set_id,
        )
    else:
        legacy_result = surface_module.pick_surface(
            observation_id,
            source_x,
            source_y,
            object_name=object_name,
            allow_stale=allow_stale,
            coordinates_are_source=True,
            object_ids=object_ids if layer_policy == "selected_objects_only" else None,
            uv_set_id=uv_set_id,
            layer_policy=layer_policy,
        )
        if legacy_result.get("isError"):
            code = (legacy_result.get("structuredContent") or {}).get("code", "STALE_OBSERVATION")
            return _error(code, (legacy_result.get("structuredContent") or {}).get("error", "Pick failed"), legacy_result.get("structuredContent"), request_id)
        legacy = _legacy(legacy_result)
        if not legacy and isinstance(legacy_result, dict):
            legacy = legacy_result
    if not legacy.get("hit"):
        return _error(
            "NO_SURFACE_HIT",
            "The ray did not hit any visible mesh surface",
            {"ray": legacy.get("ray"), "hits": legacy.get("hits") or [], "layer_policy": layer_policy},
            request_id,
        )
    if uv_set_id and not (legacy.get("hit") or {}).get("uv"):
        return _error(
            "UV_UNAVAILABLE",
            "Requested UV set is not available on the hit surface",
            {"uv_set_id": uv_set_id, "uv_sets": (legacy.get("hit") or {}).get("uv_sets") or []},
            request_id,
        )
    legacy["requested_pixel"] = [x, y]
    legacy["source_pixel"] = [source_x, source_y]
    legacy["coordinate_space"] = coordinate_space
    if pixel_transform_id:
        legacy["pixel_transform_id"] = pixel_transform_id
    core = observation_core(record)
    entity_id = "entity-scene"
    hit = legacy.get("hit") or {}
    for entity in core.get("entities", []):
        if entity.get("name") == hit.get("object"):
            entity_id = entity["entity_id"]
            break
    certainty = "exact_in_snapshot" if hit.get("mapping_quality") == "exact" else "estimated"
    measurement = None
    if hit:
        measurement = {
            "value": hit.get("distance"),
            "units": "m",
            "semantics": "Euclidean ray distance to the first visible surface; not camera Z.",
        }
    evidence = [
        {
            "evidence_id": f"evidence-pick-{uuid.uuid4().hex[:12]}",
            "entity_id": entity_id,
            "kind": "derived_measurement",
            "statement": f"Pixel ({x}, {y}) hit {hit.get('object', 'nothing')}.",
            "certainty": certainty,
            "image_id": f"image-{observation_id}",
            "channel_id": f"channel-rgb-{observation_id}",
            "region": {"coordinate_space": "source_image", "bbox_xyxy": None, "point_xy": [x, y]},
            "native_property": None,
            "measurement": measurement,
            "provenance": {
                "origin": "derived",
                "method": "Camera ray cast through the saved observation.",
                "producer": "blender-ai-bridge 0.4.0",
                "model": None,
                "input_ids": [observation_id],
                "confidence": None,
                "confidence_kind": "not_applicable",
            },
        }
    ]
    data = {
        **legacy,
        "evidence": evidence,
        "observations": [core],
        "registry": registry(record),
        "layer_policy": layer_policy,
        "uv_overlap_impact": {
            "supported": False,
            "reason": "UV overlap impact analysis is not implemented; the hit UV is returned.",
        } if include_uv_overlap_impact else None,
        "uv_set_id": uv_set_id or None,
        "delivery": IMAGE_DELIVERY,
    }
    return _result(envelope(request_id, "complete", data, []))


def compare_observations(
    before_observation_id="",
    after_observation_id="",
    target_scope=None,
    channels=None,
    alignment="same_view_required",
    allowed_changes=None,
    protected_properties=None,
    task_criteria=None,
    threshold=0.02,
    before_id="",
    after_id="",
):
    request_id = _request()
    before_observation_id = before_observation_id or before_id
    after_observation_id = after_observation_id or after_id
    if not before_observation_id or not after_observation_id:
        return _error("INVALID_INPUT", "before_observation_id and after_observation_id are required", {}, request_id)
    if alignment != "same_view_required":
        return _error("CAPABILITY_UNAVAILABLE", "Only same_view_required comparison is implemented", {"alignment": alignment}, request_id)
    before = vision._load(before_observation_id)
    after = vision._load(after_observation_id)
    before_camera = (before.get("width"), before.get("height"), tuple(before.get("camera_matrix") or []), before.get("lens"), before.get("frame"), before.get("mode"))
    after_camera = (after.get("width"), after.get("height"), tuple(after.get("camera_matrix") or []), after.get("lens"), after.get("frame"), after.get("mode"))
    if before_camera != after_camera:
        return _error(
            "INCOMPARABLE_OBSERVATIONS",
            "Observations differ in size, camera, frame or mode",
            {"before": list(before_camera[:2]) + [before_camera[3], before_camera[4], before_camera[5]], "after": list(after_camera[:2]) + [after_camera[3], after_camera[4], after_camera[5]]},
            request_id,
        )
    legacy_result = vision.compare_observations(before_observation_id, after_observation_id, threshold=threshold)
    legacy = _legacy(legacy_result)
    before_registry = registry(before)
    after_registry = registry(after)
    data = {
        **legacy,
        "observations": [observation_core(before), observation_core(after)],
        "registry": {
            "artifacts": before_registry["artifacts"] + after_registry["artifacts"],
            "transforms": before_registry["transforms"] + after_registry["transforms"],
        },
        "target_scope": target_scope,
        "channels": channels or ["rgb"],
        "alignment": alignment,
        "allowed_changes": allowed_changes or [],
        "protected_properties": protected_properties or [],
        "task_criteria": task_criteria or [],
        "comparison_note": "Pixel diff only; protected_properties and task_criteria are echoed, not independently verified.",
    }
    return _result(envelope(request_id, "partial", data, legacy_result.get("content", [])))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
OBSERVE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
DELIVERY = {
    "type": "object",
    "properties": {
        "image_delivery": {"type": "string", "enum": ["inline_image", "verified_client_resource"]},
        "numeric_delivery": {"type": "string", "enum": ["artifact_reference", "inline_small_result"]},
    },
}

TOOLS = {
    "get_capabilities": {
        "fn": get_capabilities,
        "description": "Runtime capabilities and available observation modes for this Blender session.",
        "inputSchema": SCHEMAS["get_capabilities"],
        "annotations": READ_ONLY,
    },
    "observe_scene": {
        "fn": observe_scene,
        "description": (
            "Create a canonical observation: one image + compact scene summary + revision + camera, with "
            "channels, consistency, partial-channel policy and delivery. view accepts a contract object "
            "{kind: scene_camera|diagnostic|current_viewport} or a string scene_camera/diagnostic/view preset; "
            "current_viewport is not implemented. The full snapshot is written to snapshot_uri; use "
            "numeric_delivery='artifact_reference' for its reference."
        ),
        "inputSchema": SCHEMAS["observe_scene"],
        "annotations": OBSERVE,
    },
    "crop_observation": {
        "fn": crop_observation,
        "description": "Crop a source image into a new canonical observation with a source coordinate map.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string"},
                "source_image_artifact_id": {"type": "string", "default": ""},
                "rectangle": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0},
                        "width": {"type": "integer", "minimum": 1}, "height": {"type": "integer", "minimum": 1},
                    },
                    "required": ["x", "y", "width", "height"],
                },
                "coordinate_space": {"type": "string", "enum": ["source_pixels", "display_pixels"], "default": "source_pixels"},
                "resampling": {"type": "string", "enum": ["none", "display_only"], "default": "none"},
                "delivery": DELIVERY,
                "display_transform_id": {"type": "string", "default": ""},
                "x0": {"type": "integer"}, "y0": {"type": "integer"}, "x1": {"type": "integer"}, "y1": {"type": "integer"},
                "padding": {"type": "integer", "default": 0, "minimum": 0, "maximum": 128},
            },
            "required": ["observation_id"],
        },
        "annotations": OBSERVE,
    },
    "pick_surface": {
        "fn": pick_surface,
        "description": (
            "Map a source pixel to the evaluated surface through the saved observation camera, with layer policy, "
            "UV/UDIM, mapping quality, stale refusal and evidence records."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                "image_artifact_id": {"type": "string", "default": ""},
                "pixel": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number"}, "y": {"type": "number"},
                        "coordinate_space": {"type": "string", "enum": ["source_pixels", "display_pixels"], "default": "source_pixels"},
                    },
                    "required": ["x", "y", "coordinate_space"],
                },
                "layer_policy": {"type": "string", "enum": ["first_visible", "all_intersections", "selected_objects_only"], "default": "first_visible"},
                "include_uv_overlap_impact": {"type": "boolean", "default": False},
                "pixel_transform_id": {"type": "string", "default": ""},
                "object_ids": {"type": "array", "items": {"type": "string"}, "default": []},
                "uv_set_id": {"type": "string", "default": ""},
                "observation_id": {"type": "string", "default": ""},
                "x": {"type": "number"}, "y": {"type": "number"},
                "object_name": {"type": "string", "default": ""},
                "allow_stale": {"type": "boolean", "default": False},
            },
        },
        "annotations": READ_ONLY,
    },
    "compare_observations": {
        "fn": compare_observations,
        "description": "Compare two canonical observations on the same view: pixel diff, bounding box, heatmap and criteria echo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_observation_id": {"type": "string"},
                "after_observation_id": {"type": "string"},
                "before_id": {"type": "string"},
                "after_id": {"type": "string"},
                "target_scope": {"type": "object"},
                "channels": {"type": "array", "items": {"type": "string"}, "default": ["rgb"]},
                "alignment": {"type": "string", "enum": ["same_view_required", "native_reprojection", "explicit_alignment"], "default": "same_view_required"},
                "allowed_changes": {"type": "array", "items": {"type": "string"}, "default": []},
                "protected_properties": {"type": "array", "items": {"type": "string"}, "default": []},
                "task_criteria": {"type": "array", "items": {"type": "object"}, "default": []},
                "threshold": {"type": "number", "default": 0.02, "minimum": 0, "maximum": 1},
            },
            "required": [],
        },
        "annotations": READ_ONLY,
    },
}

for _name, _spec in TOOLS.items():
    if _name in SCHEMAS:
        _spec["inputSchema"] = SCHEMAS[_name]

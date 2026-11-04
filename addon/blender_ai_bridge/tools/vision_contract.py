# SPDX-License-Identifier: GPL-3.0-or-later
"""Canonical observation v0.1, registry and response envelope."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from mathutils import Matrix

SCHEMA_VERSION = "0.1.0-proposal"


def _uri(path):
    try:
        return Path(path).resolve().as_uri()
    except (OSError, ValueError):
        return str(path)


def provenance(method, origin="scene_native", model=None, input_ids=None, confidence=None):
    return {
        "origin": origin,
        "method": method,
        "producer": "blender-ai-bridge 0.4.0",
        "model": model,
        "input_ids": input_ids or [],
        "confidence": confidence,
        "confidence_kind": "not_applicable" if confidence is None else "uncalibrated_score",
    }


def _asset(path, width, height, digest):
    return {
        "uri": _uri(path),
        "mime_type": "image/png",
        "size": {"width": int(width), "height": int(height)},
        "sha256": digest,
        "available": Path(path).is_file(),
    }


def _intrinsics(record):
    width, height = int(record["width"]), int(record["height"])
    fit = record.get("sensor_fit", "AUTO")
    if fit == "AUTO":
        fit = "HORIZONTAL" if width >= height else "VERTICAL"
    if record.get("camera_type") == "ORTHO":
        scale = float(record.get("ortho_scale", 6.0))
        if fit == "HORIZONTAL":
            frame_width, frame_height = scale, scale * height / width
        else:
            frame_height, frame_width = scale, scale * width / height
        fx, fy = width / frame_width, height / frame_height
    elif fit == "HORIZONTAL":
        fx = width * max(1e-6, float(record.get("lens", 50.0))) / max(1e-6, float(record.get("sensor_width", 36.0)))
        fy = fx
    else:
        fy = height * max(1e-6, float(record.get("lens", 50.0))) / max(1e-6, float(record.get("sensor_height", 24.0)))
        fx = fy
    cx = width / 2.0 + float(record.get("shift_x", 0.0)) * width
    cy = height / 2.0 - float(record.get("shift_y", 0.0)) * height
    return {
        "matrix": [[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]],
        "image_size": {"width": width, "height": height},
        "distortion_model": "none",
        "distortion_coefficients": [],
    }


def _matrix(record, key, fallback=None):
    values = record.get(key)
    if values and len(values) == 16:
        return [list(values[index * 4:(index + 1) * 4]) for index in range(4)]
    if fallback:
        return [list(row) for row in fallback]
    return [[1 if row == column else 0 for column in range(4)] for row in range(4)]


def _camera(record, image_id):
    camera_to_world = _matrix(record, "camera_to_world")
    world_to_camera = _matrix(record, "world_to_camera", Matrix(camera_to_world).inverted())
    projection = _matrix(record, "projection_matrix")
    return {
        "camera_id": record.get("camera_name") or "camera",
        "projection": "orthographic" if record.get("camera_type") == "ORTHO" else "perspective",
        "calibration_image_id": image_id,
        "intrinsics": _intrinsics(record),
        "world_to_camera": world_to_camera,
        "camera_to_world": camera_to_world,
        "projection_matrix": projection,
        "near_clip": float(record.get("clip_start", 0.1)),
        "far_clip": float(record.get("clip_end", 1000.0)),
        "conventions": {
            "matrix_layout": "row_major",
            "vector_convention": "column_vectors",
            "world_axes": "Right-handed Blender world: +X right, +Y forward, +Z up. Length unit: scene unit.",
            "camera_axes": "Blender camera local axes: +X right, +Y up, -Z forward; not the CV convention.",
            "length_units": "scene_unit",
            "clip_space": "Blender projection matrix; intrinsics use source pixel-edge coordinates.",
        },
    }


def _transform(record):
    matrix = record.get("source_to_delivered")
    if matrix:
        transform = record.get("transform") or {}
        padding = int(transform.get("padding") or 0)
        return {
            "crop": {"x": 0, "y": 0, "width": int(record["width"]), "height": int(record["height"])},
            "resized_size": {"width": int(record["width"]), "height": int(record["height"])},
            "padding": {"left": padding, "top": padding, "right": padding, "bottom": padding},
            "rotation": int(transform.get("rotation") or 0),
            "source_to_delivered": matrix,
        }
    if record.get("crop"):
        crop = record["crop"]
        x, y = crop["x0"], crop["y0"]
        source_to_delivered = [[1.0, 0.0, -float(x)], [0.0, 1.0, -float(y)], [0.0, 0.0, 1.0]]
        return {
            "crop": {"x": int(x), "y": int(y), "width": int(record["width"]), "height": int(record["height"])},
            "resized_size": {"width": int(record["width"]), "height": int(record["height"])},
            "padding": {"left": 0, "top": 0, "right": 0, "bottom": 0},
            "source_to_delivered": source_to_delivered,
        }
    width, height = int(record["width"]), int(record["height"])
    return {
        "crop": {"x": 0, "y": 0, "width": width, "height": height},
        "resized_size": {"width": width, "height": height},
        "padding": {"left": 0, "top": 0, "right": 0, "bottom": 0},
        "source_to_delivered": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
    }


def source_size(record):
    if record.get("source_width") is not None and record.get("source_height") is not None:
        return int(record["source_width"]), int(record["source_height"])
    if record.get("crop"):
        crop = record["crop"]
        return int(crop.get("source_width", record["width"])), int(crop.get("source_height", record["height"]))
    return int(record["width"]), int(record["height"])


def image_transform(record):
    return _transform(record)


def invert_affine(matrix):
    a, b, c = matrix[0]
    d, e, f = matrix[1]
    g, h, i = matrix[2]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(determinant) < 1e-12:
        raise ValueError("Transform is not invertible")
    return [
        [(e * i - f * h) / determinant, (c * h - b * i) / determinant, (b * f - c * e) / determinant],
        [(f * g - d * i) / determinant, (a * i - c * g) / determinant, (c * d - a * f) / determinant],
        [(d * h - e * g) / determinant, (b * g - a * h) / determinant, (a * e - b * d) / determinant],
    ]


def _image(record, image_id):
    width, height = int(record["width"]), int(record["height"])
    digest = record.get("image_sha256") or record.get("image_digest")
    asset = _asset(record["image_path"], width, height, digest)
    source_path = record.get("source_image_path", record["image_path"])
    source_digest = record.get("source_image_sha256") or digest
    if record.get("crop"):
        source_width = int(record["crop"].get("source_width", width))
        source_height = int(record["crop"].get("source_height", height))
    else:
        source_width, source_height = width, height
    source_asset = _asset(source_path, source_width, source_height, source_digest)
    return {
        "image_id": image_id,
        "role": "detail" if record.get("crop") else "overview",
        "source_asset": source_asset,
        "delivered_asset": asset,
        "source_size": {"width": source_width, "height": source_height},
        "delivered_size": {"width": width, "height": height},
        "transform": _transform(record),
        "provenance": provenance(
            "Rendered through the saved camera; no resize or padding.",
            origin="scene_native" if not record.get("crop") else "derived",
            input_ids=[record.get("parent_id")] if record.get("parent_id") else [],
        ),
    }


def _channel(record, image_id):
    width, height = int(record["width"]), int(record["height"])
    digest = record.get("image_sha256") or record.get("image_digest")
    asset = _asset(record["image_path"], width, height, digest)
    kind = "object_id" if record.get("mode") == "object_id" else "rgb"
    return {
        "channel_id": f"channel-{kind}-{record['observation_id']}",
        "kind": kind,
        "raw": asset,
        "preview": {
            "asset": asset,
            "encoding": "id_palette" if kind == "object_id" else "true_color",
            "value_range": None,
            "description": record.get("mode_note") or "The image shown to the agent.",
        },
        "size": {"width": width, "height": height},
        "dtype": "uint8",
        "components": 3,
        "alignment": {
            "image_id": image_id,
            "coordinate_space": "source_image",
            "image_to_channel": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        },
        "units": None,
        "depth": None,
        "normals": None,
        "valid_mask_channel_id": None,
        "invalid_values": {"nan_is_invalid": False, "sentinel_values": []},
        "provenance": provenance("Native rendered channel.", origin="scene_native"),
    }


def _entities(record):
    entities = [
        {
            "entity_id": "entity-scene",
            "kind": "other",
            "name": record.get("scene_name") or "scene",
            "identity_scope": "snapshot",
            "native_locator": "scene",
            "id_channel_value": None,
            "evidence_ids": ["evidence-scene-revision"],
            "provenance": provenance("Scene snapshot."),
        }
    ]
    colors = record.get("object_colors") or {}
    for index, obj in enumerate(record.get("objects") or []):
        color = colors.get(obj.get("name"))
        entities.append(
            {
                "entity_id": f"entity-{index}",
                "kind": "object",
                "name": obj.get("name") or f"object-{index}",
                "identity_scope": "snapshot",
                "native_locator": f"objects[{obj.get('name')}]",
                "id_channel_value": index + 1 if color else None,
                "evidence_ids": [],
                "provenance": provenance("Scene object listing."),
            }
        )
    return entities


def _evidence(record, image_id, channel_id):
    region = {
        "coordinate_space": "source_image",
        "bbox_xyxy": [0, 0, int(record["width"]), int(record["height"])],
        "point_xy": None,
    }
    return [
        {
            "evidence_id": "evidence-scene-revision",
            "entity_id": "entity-scene",
            "kind": "native_property",
            "statement": f"Observation bound to scene revision {record['scene_revision']}.",
            "certainty": "exact_in_snapshot",
            "image_id": None,
            "channel_id": None,
            "region": None,
            "native_property": {"path": "scene.revision", "value": record["scene_revision"]},
            "measurement": None,
            "provenance": provenance("Scene revision recorded with the image."),
        },
        {
            "evidence_id": "evidence-image",
            "entity_id": "entity-scene",
            "kind": "image_region",
            "statement": f"{record.get('mode', 'rgb')} image captured for this observation.",
            "certainty": "exact_in_snapshot",
            "image_id": image_id,
            "channel_id": channel_id,
            "region": region,
            "native_property": None,
            "measurement": None,
            "provenance": provenance("The image was delivered inline with this response."),
        },
    ]


def observation_core(record):
    image_id = f"image-{record['observation_id']}"
    channel = _channel(record, image_id)
    notes = []
    if record.get("mode_note"):
        notes.append(str(record["mode_note"]))
    missing = record.get("missing_channels") or []
    if missing:
        notes.append("Missing channels: " + ", ".join(missing))
    notes.append(
        "Revision covers local/world transforms, mesh topology, vertex positions and UVs (bounded), weights, "
        "shape keys, modifiers, armature rest/pose, materials/world node identity and sampled socket values, "
        "lights, camera, frame/subframe, engine and color management. Image pixels and some linked data are not hashed."
    )
    notes.append(
        "No frozen geometry snapshot is stored; access_mode=immutable_snapshot returns "
        "SNAPSHOT_GEOMETRY_UNAVAILABLE until snapshot materialization is implemented."
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "data_status": "real_observation",
        "fixture": None,
        "observation_id": record["observation_id"],
        "timestamp": datetime.fromtimestamp(record.get("created_at", 0), timezone.utc).isoformat(),
        "source_kind": "native_scene",
        "pixel_coordinate_convention": "top_left_pixel_edges_xy",
        "provenance": provenance(
            "Blender render and scene snapshot bound to one revision.",
            input_ids=[record.get("parent_id")] if record.get("parent_id") else [],
        ),
        "scene": {
            "application": "Blender",
            "application_version": record.get("blender_version") or record.get("snapshot", {}).get("version") or "unknown",
            "scene_id": record.get("scene_name") or "scene",
            "frame": {"index": int(record.get("frame", 0)), "subframe": 0.0},
            "revision": record["scene_revision"],
            "snapshot_id": f"snapshot-{record['observation_id']}",
            "snapshot_uri": _uri(record["snapshot_uri"]) if record.get("snapshot_uri") else _uri(record["image_path"]),
            "capture_consistency": "single_snapshot",
            "unit_scale_meters": float(record.get("snapshot", {}).get("unit_scale", 1.0)),
        },
        "camera": _camera(record, image_id),
        "images": [_image(record, image_id)],
        "channels": [channel],
        "entities": _entities(record),
        "evidence": _evidence(record, image_id, channel["channel_id"]),
        "notes": notes,
    }


def registry(record, index=0):
    observation_id = record["observation_id"]
    image_id = f"image-{observation_id}"
    source = f"artifact-{observation_id}-source"
    delivered = f"artifact-{observation_id}-delivered"
    transform = f"transform-{observation_id}"
    return {
        "artifacts": [
            {
                "artifact_id": source,
                "observation_id": observation_id,
                "image_id": image_id,
                "role": "source_image",
                "resource_pointer": f"/data/observations/{index}/images/0/source_asset",
            },
            {
                "artifact_id": delivered,
                "observation_id": observation_id,
                "image_id": image_id,
                "role": "delivered_image",
                "resource_pointer": f"/data/observations/{index}/images/0/delivered_asset",
            },
            {
                "artifact_id": f"artifact-{observation_id}-channel-raw",
                "observation_id": observation_id,
                "image_id": image_id,
                "role": "channel_raw",
                "resource_pointer": f"/data/observations/{index}/channels/0/raw",
            },
            {
                "artifact_id": f"artifact-{observation_id}-channel-preview",
                "observation_id": observation_id,
                "image_id": image_id,
                "role": "channel_preview",
                "resource_pointer": f"/data/observations/{index}/channels/0/preview/asset",
            },
        ],
        "transforms": [
            {
                "transform_id": transform,
                "observation_id": observation_id,
                "image_id": image_id,
                "transform_pointer": f"/data/observations/{index}/images/0/transform",
                "source_artifact_id": source,
                "delivered_artifact_id": delivered,
            }
        ],
    }


def envelope(request_id, status, data, content, errors=None, provenance_value="scene_native", confidence=None):
    return {
        "request_id": request_id or uuid.uuid4().hex,
        "status": status,
        "data": data,
        "content": content or [],
        "errors": errors or [],
        "provenance": provenance_value,
        "confidence": confidence,
    }


def error(request_id, code, reason, details=None, retryable=False):
    payload = {
        "request_id": request_id or uuid.uuid4().hex,
        "status": "error",
        "data": None,
        "content": [],
        "errors": [{"code": code, "reason": reason, "details": details or {}, "retryable": retryable}],
        "provenance": None,
        "confidence": None,
    }
    return payload

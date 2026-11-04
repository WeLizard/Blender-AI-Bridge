# SPDX-License-Identifier: GPL-3.0-or-later
"""Resize, pad and rotate a delivered observation image with an explicit affine.

The new record keeps one source_to_delivered matrix from the root source raster to
the new image, so display-pixel picks can invert the whole chain.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path

import numpy as np

from . import vision
from .contract import _error, _request, _result
from .vision_contract import envelope, image_transform, source_size


def _resize(image, width, height, interpolation):
    source_height, source_width = image.shape[:2]
    if width == source_width and height == source_height:
        return image.copy()
    if interpolation == "nearest":
        ys = np.minimum(source_height - 1, (np.arange(height) + 0.5) * source_height / height).astype(int)
        xs = np.minimum(source_width - 1, (np.arange(width) + 0.5) * source_width / width).astype(int)
        return image[ys][:, xs].copy()
    ys = (np.arange(height) + 0.5) * source_height / height - 0.5
    xs = (np.arange(width) + 0.5) * source_width / width - 0.5
    y0 = np.floor(ys).astype(int)
    x0 = np.floor(xs).astype(int)
    y1 = np.clip(y0 + 1, 0, source_height - 1)
    x1 = np.clip(x0 + 1, 0, source_width - 1)
    y0 = np.clip(y0, 0, source_height - 1)
    x0 = np.clip(x0, 0, source_width - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    top = image[y0][:, x0] * (1.0 - wx) + image[y0][:, x1] * wx
    bottom = image[y1][:, x0] * (1.0 - wx) + image[y1][:, x1] * wx
    return (top * (1.0 - wy) + bottom * wy).astype(np.float32)


def _rotate(image, rotation):
    if rotation == 90:
        return np.rot90(image, k=-1).copy()
    if rotation == 180:
        return np.rot90(image, k=2).copy()
    if rotation == 270:
        return np.rot90(image, k=1).copy()
    return image


def _rotation_matrix(rotation, width, height):
    if rotation == 90:
        return [[0.0, -1.0, float(height)], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
    if rotation == 180:
        return [[-1.0, 0.0, float(width)], [0.0, -1.0, float(height)], [0.0, 0.0, 1.0]]
    if rotation == 270:
        return [[0.0, 1.0, 0.0], [-1.0, 0.0, float(width)], [0.0, 0.0, 1.0]]
    return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def _matmul(first, second):
    return [
        [sum(first[row][k] * second[k][column] for k in range(3)) for column in range(3)]
        for row in range(3)
    ]


def _apply(matrix, x, y):
    return (
        matrix[0][0] * x + matrix[0][1] * y + matrix[0][2],
        matrix[1][0] * x + matrix[1][1] * y + matrix[1][2],
    )


def transform_observation(
    observation_id,
    width=0,
    height=0,
    padding=0,
    rotation=0,
    interpolation="bilinear",
    background=None,
):
    request_id = _request()
    try:
        parent = vision._load(str(observation_id))
    except Exception as exc:
        return _error("OBSERVATION_NOT_FOUND", str(exc), {"observation_id": observation_id}, request_id)
    try:
        width = int(width or 0)
        height = int(height or 0)
        padding = int(padding or 0)
        rotation = int(rotation or 0)
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "width, height, padding and rotation must be integers", {}, request_id)
    if rotation not in {0, 90, 180, 270}:
        return _error("INVALID_INPUT", "rotation must be 0, 90, 180 or 270", {"rotation": rotation}, request_id)
    if padding < 0 or padding > 4096:
        return _error("INVALID_INPUT", "padding must be between 0 and 4096", {"padding": padding}, request_id)
    if width < 0 or height < 0 or width > 4096 or height > 4096:
        return _error("INVALID_INPUT", "width and height must be between 0 and 4096", {"width": width, "height": height}, request_id)
    if width == 0 and height == 0:
        return _error("INVALID_INPUT", "Provide width and/or height", {}, request_id)
    if interpolation not in {"bilinear", "nearest"}:
        return _error("INVALID_INPUT", "interpolation must be bilinear or nearest", {"interpolation": interpolation}, request_id)
    if width == 0:
        width = max(1, round(int(parent["width"]) * height / int(parent["height"])))
    if height == 0:
        height = max(1, round(int(parent["height"]) * width / int(parent["width"])))
    try:
        background = [max(0.0, min(1.0, float(value))) for value in (background or [0.0, 0.0, 0.0, 0.0])]
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "background must contain RGBA numbers", {"background": background}, request_id)
    if len(background) == 3:
        background.append(1.0)
    if len(background) != 4:
        return _error("INVALID_INPUT", "background must contain RGBA numbers", {"background": background}, request_id)

    pixels = vision._load_pixels(parent["image_path"])
    image = pixels[::-1].copy()
    image = _resize(image, width, height, interpolation)
    if padding:
        padded = np.empty((height + padding * 2, width + padding * 2, 4), dtype=np.float32)
        padded[:, :] = background
        padded[padding:padding + height, padding:padding + width] = image
        image = padded
    padded_height, padded_width = image.shape[:2]
    image = _rotate(image, rotation)
    output = image[::-1].copy()
    new_id = uuid.uuid4().hex
    path = vision.STORE / f"{new_id}.png"
    vision._save_array_png(output, path)

    scale = [[width / float(parent["width"]), 0.0, 0.0], [0.0, height / float(parent["height"]), 0.0], [0.0, 0.0, 1.0]]
    shift = [[1.0, 0.0, float(padding)], [0.0, 1.0, float(padding)], [0.0, 0.0, 1.0]]
    rotate = _rotation_matrix(rotation, padded_width, padded_height)
    local = _matmul(rotate, _matmul(shift, scale))
    parent_matrix = image_transform(parent)["source_to_delivered"]
    matrix = _matmul(local, parent_matrix)
    source_width, source_height = source_size(parent)
    record = {
        **parent,
        "observation_id": new_id,
        "created_at": time.time(),
        "parent_id": str(observation_id),
        "width": int(image.shape[1]),
        "height": int(image.shape[0]),
        "source_width": source_width,
        "source_height": source_height,
        "source_image_path": parent.get("source_image_path") or parent["image_path"],
        "source_image_sha256": parent.get("source_image_sha256") or parent.get("image_sha256"),
        "image_path": str(path),
        "image_digest": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source_to_delivered": matrix,
        "transform": {
            "rotation": rotation,
            "padding": padding,
            "resize": {"width": int(width), "height": int(height)},
            "interpolation": interpolation,
            "background": background,
        },
        "geometry_snapshot": False,
        "provenance": {**parent.get("provenance", {}), "derived_from": str(observation_id), "operation": "transform"},
    }
    record.pop("crop", None)
    vision._save(record)
    return _result(
        envelope(
            request_id,
            "complete",
            {
                "observation_id": new_id,
                "parent_id": str(observation_id),
                "width": record["width"],
                "height": record["height"],
                "source_size": {"width": source_width, "height": source_height},
                "rotation": rotation,
                "padding": padding,
                "resize": {"width": width, "height": height},
                "interpolation": interpolation,
                "source_to_delivered": matrix,
                "transform_id": f"transform-{new_id}",
                "note": "Derived delivered image with an explicit root-source-to-delivered affine; picks invert it. Immutable geometry is not propagated to derived records.",
            },
            [],
        )
    )


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "transform_observation": {
        "fn": transform_observation,
        "description": "Create a derived observation by resizing, padding and/or rotating (clockwise) the delivered image, with an explicit source_to_delivered affine for display-pixel crops/picks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1},
                "width": {"type": "integer", "minimum": 0, "maximum": 4096, "default": 0},
                "height": {"type": "integer", "minimum": 0, "maximum": 4096, "default": 0},
                "padding": {"type": "integer", "minimum": 0, "maximum": 4096, "default": 0},
                "rotation": {"type": "integer", "enum": [0, 90, 180, 270], "default": 0},
                "interpolation": {"type": "string", "enum": ["bilinear", "nearest"], "default": "bilinear"},
                "background": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4, "default": [0, 0, 0, 0]},
            },
            "required": ["observation_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

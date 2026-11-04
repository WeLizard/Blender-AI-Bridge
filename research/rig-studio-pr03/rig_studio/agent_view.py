"""Read-only, short-lived coordinate contract for annotated viewport captures."""
import hashlib
import math
import os
import time
import uuid
from collections import OrderedDict

from . import core, landmarks
from .window import runtime_id

_SNAPSHOTS = OrderedDict()
_LIMIT = 16
_TTL = 300.0


def clear():
    _SNAPSHOTS.clear()


def _matrix(matrix):
    return [[float(value) for value in row] for row in matrix]


def _identity(item):
    return runtime_id(item) if item is not None else None


def _profile(context, character_id):
    from . import adapter
    if not hasattr(context.scene, adapter.STORE_PROPERTY):
        core.fail("not_registered", "Register Rig Studio before observing landmarks")
    serialized = getattr(context.scene, adapter.STORE_PROPERTY)
    store = core.read_store(serialized)
    profile = core._profile(store, character_id)
    return profile, adapter._scene_token(context.scene, serialized)


def prepare(context, character_id):
    core._uuid(character_id, "character_id")
    profile, scene_token = _profile(context, character_id)
    inspected = landmarks.inspect(profile, context)
    if not inspected["compatible"]:
        core.fail("stale_source", inspected["reason"] or "Landmark source is unavailable")
    points = inspected["points"]
    if len(points) > 128:
        core.fail("limit", "Annotated observation supports at most 128 landmarks")
    return {"character_id": character_id, "revision": profile["revision"],
            "scene_token": scene_token,
            "source_fingerprint": profile["settings"]["model"]["source"]["fingerprint"],
            "points": points}


def project(point, view_matrix, projection_matrix, width, height):
    """Project to top-left pixel edges; reject homogeneous clipping."""
    xyz = point["world_position"]
    vector = [float(xyz[0]), float(xyz[1]), float(xyz[2]), 1.0]
    eye = [sum(row[k] * vector[k] for k in range(4)) for row in view_matrix]
    clip = [sum(row[k] * eye[k] for k in range(4)) for row in projection_matrix]
    w = clip[3]
    if not all(math.isfinite(value) for value in clip) or w <= 0:
        return None
    nx, ny, nz = (clip[i] / w for i in range(3))
    if not (-1 <= nx < 1 and -1 < ny <= 1 and -1 <= nz <= 1):
        return None
    return [(nx + 1) * width / 2, (1 - ny) * height / 2]


def annotated_points(points, view_matrix, projection_matrix, width, height):
    return [{"index": index, "id": point["id"], "name": point["name"], "role": point.get("role"),
             "locked": point["locked"], "local_xyz": list(point["position"]),
             "world_xyz": list(point["world_position"]),
             "pixel_xy": (pixel := project(point, view_matrix, projection_matrix, width, height)),
             "in_frame": pixel is not None} for index, point in enumerate(points, 1)]


def publish(context, window, area, region, view, path, digest, width, height, matrices, prepared):
    now = time.monotonic()
    for key, item in list(_SNAPSHOTS.items()):
        if now - item["created"] > _TTL:
            del _SNAPSHOTS[key]
    token = uuid.uuid4().hex
    snapshot = {"created": now, "path": path, "sha256": digest,
                "window_id": _identity(window), "area_id": _identity(area),
                "region_id": _identity(region), "scene_id": _identity(window.scene),
                "space_id": _identity(area.spaces.active),
                "view_layer_id": _identity(context.view_layer),
                "display": {"overlays": bool(area.spaces.active.overlay.show_overlays),
                            "shading": area.spaces.active.shading.type},
                "rectangle": [region.x, region.y, region.width, region.height],
                "width": width, "height": height,
                "view_matrix": matrices["view_matrix"],
                "projection_matrix": matrices["projection_matrix"],
                "character_id": prepared["character_id"], "revision": prepared["revision"],
                "scene_token": prepared["scene_token"],
                "source_fingerprint": prepared["source_fingerprint"]}
    _SNAPSHOTS[token] = snapshot
    while len(_SNAPSHOTS) > _LIMIT:
        _SNAPSHOTS.popitem(last=False)
    return token, snapshot


def locate(context, command):
    if set(command) != {"command", "snapshot_token", "pixel_xy", "depth_world"}:
        core.fail("schema", "Invalid view.locate fields")
    token = command["snapshot_token"]
    if not isinstance(token, str) or not token:
        core.fail("schema", "snapshot_token must be a nonempty string")
    snapshot = _SNAPSHOTS.get(token)
    if snapshot is None:
        core.fail("stale_snapshot", "Observation snapshot is unavailable")
    if time.monotonic() - snapshot["created"] > _TTL:
        del _SNAPSHOTS[token]
        core.fail("stale_snapshot", "Observation snapshot expired")
    pixel = command["pixel_xy"]
    depth = command["depth_world"]
    if (not isinstance(pixel, list) or len(pixel) != 2 or
            any(type(v) not in (int, float) or not math.isfinite(v) for v in pixel) or
            not 0 <= pixel[0] < snapshot["width"] or not 0 <= pixel[1] < snapshot["height"]):
        core.fail("schema", "pixel_xy must be inside the observed image")
    core._vector(depth, "depth_world")
    if not os.path.isfile(snapshot["path"]):
        core.fail("stale_snapshot", "Observed PNG is unavailable")
    with open(snapshot["path"], "rb") as image:
        if hashlib.file_digest(image, "sha256").hexdigest() != snapshot["sha256"]:
            core.fail("stale_snapshot", "Observed PNG changed")
    from . import live_view
    window, area, region, view = live_view._target(context, snapshot)
    if (_identity(window.scene) != snapshot["scene_id"] or
            _identity(area.spaces.active) != snapshot["space_id"] or
            _identity(context.view_layer) != snapshot["view_layer_id"] or
            {"overlays": bool(area.spaces.active.overlay.show_overlays),
             "shading": area.spaces.active.shading.type} != snapshot["display"] or
            [region.x, region.y, region.width, region.height] != snapshot["rectangle"]):
        core.fail("stale_snapshot", "Observed viewport changed")
    with context.temp_override(window=window, area=area, region=region):
        if _identity(context.scene) != snapshot["scene_id"]:
            core.fail("stale_snapshot", "Observed scene is no longer active")
        view.update()
        if (_matrix(view.view_matrix) != snapshot["view_matrix"] or
                _matrix(view.window_matrix) != snapshot["projection_matrix"]):
            core.fail("stale_snapshot", "Observed view matrices changed")
        profile, scene_token = _profile(context, snapshot["character_id"])
        if profile["revision"] != snapshot["revision"] or scene_token != snapshot["scene_token"]:
            core.fail("stale_snapshot", "Observed profile changed")
        if profile["settings"]["model"]["source"]["fingerprint"] != snapshot["source_fingerprint"]:
            core.fail("stale_snapshot", "Observed source changed")
        anchor = landmarks.preflight(profile, context)
        from mathutils import Vector
        from bpy_extras.view3d_utils import region_2d_to_location_3d
        local_pixel = (pixel[0] * region.width / snapshot["width"],
                       (1 - pixel[1] / snapshot["height"]) * region.height)
        world = region_2d_to_location_3d(region, view, local_pixel, Vector(depth))
        if any(not math.isfinite(v) for v in world):
            core.fail("range", "View returned nonfinite coordinates")
        try:
            local = anchor.matrix_world.inverted() @ world
        except (ValueError, OverflowError):
            core.fail("source_invalid", "Anchor transform is not invertible")
        if any(not math.isfinite(v) for v in local):
            core.fail("range", "Anchor returned nonfinite coordinates")
    return {"character_id": snapshot["character_id"],
            "expected_revision": snapshot["revision"],
            "expected_scene_token": snapshot["scene_token"],
            "position": list(world), "world_xyz": list(world), "local_xyz": list(local),
            "pixel_xy": list(pixel), "region_xy": list(local_pixel)}

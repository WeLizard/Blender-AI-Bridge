"""Versioned joint points: pure validation/transitions and lazy host conversion."""
import copy
import math
import uuid

from . import core

TYPE = "joint_point"
SPACE_MARKER = "rig_studio.landmark_space.v1"
MUTATIONS = {"landmark.add", "landmark.move", "landmark.lock", "landmark.remove"}
# This is the current stable humanoid role set. Other character families and
# module-specific roles need a separately versioned namespace.
ROLES = frozenset({
    "shoulder.L", "shoulder.R", "elbow.L", "elbow.R", "wrist.L", "wrist.R",
    "hip.L", "hip.R", "knee.L", "knee.R", "ankle.L", "ankle.R",
    "pelvis", "neck", "head",
})


def points(profile):
    """Only explicitly opted-in rows in a recognized space are managed points."""
    space = profile["settings"].get("landmark_space")
    if not isinstance(space, dict) or type(space.get("version")) is not int or space["version"] != 1 or space.get(
            "units") != "blender_units":
        return {}
    return {key: row for key, row in profile["landmarks"].items()
            if row.get("type") == TYPE and row.get("space") == SPACE_MARKER}


def initial_space(profile):
    source = profile["settings"].get("model", {}).get("source")
    if source is None:
        core.fail("source_missing", "Register a body model first")
    return {"version": 1, "units": "blender_units",
            "anchor_uuid": next(row["uuid"] for row in source["objects"] if row["role"] == "body"),
            "source_fingerprint": source["fingerprint"], "frame": copy.deepcopy(profile["frame"])}


def validate(profile):
    space = profile["settings"].get("landmark_space")
    joint_points = {key: row for key, row in profile["landmarks"].items()
                    if row.get("type") == TYPE and row.get("space") == SPACE_MARKER}
    if space is None:
        if "landmark_space" in profile["settings"] or joint_points:
            core.fail("schema", "Joint points require landmark_space", "settings.landmark_space")
        return
    path = "settings.landmark_space"
    core._keys(space, ("version", "units", "anchor_uuid", "source_fingerprint", "frame"), path)
    if type(space["version"]) is not int or space["version"] != 1 or space["units"] != "blender_units":
        core.fail("schema", "Unsupported landmark space", path)
    core._uuid(space["anchor_uuid"], path + ".anchor_uuid")
    digest = space["source_fingerprint"]
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        core.fail("schema", "Expected SHA-256 fingerprint", path + ".source_fingerprint")
    core._frame(space["frame"], path + ".frame")
    roles = set()
    for key, row in joint_points.items():
        fields = ("id", "type", "version", "space", "name", "position", "locked")
        if "role" in row:
            fields += ("role",)
        core._keys(row, fields, "landmarks." + key)
        if type(row["version"]) is not int or row["version"] != 1:
            core.fail("schema", "Unsupported joint point version", key)
        core._name(row["name"], key + ".name")
        core._vector(row["position"], key + ".position")
        if type(row["locked"]) is not bool:
            core.fail("schema", "locked must be boolean", key)
        role = row.get("role")
        if "role" in row:
            if not isinstance(role, str) or role not in ROLES:
                core.fail("schema", "Unsupported humanoid landmark role", key + ".role")
            if role in roles:
                core.fail("duplicate_landmark_role", "Humanoid landmark roles must be unique per character", role)
            roles.add(role)


def guard_update(previous, profile, action=None):
    """Generic patches cannot reset the coordinate contract or evade a lock."""
    before_space = previous["settings"].get("landmark_space")
    after_space = profile["settings"].get("landmark_space")
    if before_space is not None and after_space != before_space:
        core.fail("landmark_space", "Landmark space is frozen; import or restore explicitly")
    if before_space is None and after_space is not None and after_space != initial_space(previous):
        core.fail("landmark_space", "Initial landmark space must match the first registered body")
    for key, row in points(previous).items():
        after = profile["landmarks"].get(key)
        if after is not None and after.get("role") != row.get("role"):
            core.fail("landmark_role", "Landmark role is stable after creation; use explicit import to replace it", key)
        if row["locked"] and after != row:
            unlocked = dict(row, locked=False)
            if not (action == "landmark.lock" and after == unlocked):
                core.fail("landmark_locked", "Unlock the joint point before changing or removing it", key)
        if after is not None and action != "landmark.lock" and after.get("locked") != row["locked"]:
            core.fail("landmark_locked", "Use landmark.lock to change point locking", key)


def check_space(profile):
    space = profile["settings"].get("landmark_space")
    if space is None:
        return
    current = initial_space(profile)
    # The original anchor may differ from the first body after explicit re-registration.
    bodies = {row["uuid"] for row in profile["settings"]["model"]["source"]["objects"] if row["role"] == "body"}
    if space["anchor_uuid"] not in bodies or space["source_fingerprint"] != current["source_fingerprint"]:
        core.fail("stale_landmarks", "Landmark source changed; restore or explicitly import a compatible profile")
    if space["frame"] != profile["frame"]:
        core.fail("stale_landmarks", "Landmark character frame changed")


def preflight(profile, context):
    from . import model
    registered = model.current_model(profile, context)
    check_space(profile)
    space = profile["settings"].get("landmark_space") or initial_space(profile)
    return model._authoring_uuid_map_for_validated_model(profile, registered)[space["anchor_uuid"]]


def inspect(profile, context):
    try:
        anchor = preflight(profile, context)
    except core.StudioError as exc:
        return {"points": [], "compatible": False, "reason": str(exc)}
    from mathutils import Vector
    return {"points": [{"id": key, "name": row["name"], "role": row.get("role"),
                        "position": list(row["position"]),
                        "world_position": list(anchor.matrix_world @ Vector(row["position"])),
                        "locked": row["locked"]} for key, row in points(profile).items()],
            "compatible": True, "reason": None}


def propose(profile, command):
    """Return a reviewable source-backed suggestion without changing the profile.

    world_from_source is a row-major affine 4x4 transform. Recomputing the
    world point catches accidental frame or unit mismatches before display.
    """
    core._keys(command, ("command", "character_id", "expected_revision",
                         "expected_scene_token", "role", "xyz_world", "source"), "command")
    role = command["role"]
    if not isinstance(role, str) or role not in ROLES:
        core.fail("schema", "Unsupported humanoid landmark role", "role")
    world = command["xyz_world"]
    core._vector(world, "xyz_world")
    source = command["source"]
    core._keys(source, ("kind", "sha256", "joint", "xyz_source", "world_from_source"), "source")
    if source["kind"] != "skintokens":
        core.fail("schema", "Unsupported landmark suggestion source", "source.kind")
    digest = source["sha256"]
    if not isinstance(digest, str) or len(digest) != 64 or any(
            char not in "0123456789abcdef" for char in digest):
        core.fail("schema", "Expected source SHA-256", "source.sha256")
    core._identifier(source["joint"], "source.joint")
    xyz_source = source["xyz_source"]
    core._vector(xyz_source, "source.xyz_source")
    matrix = source["world_from_source"]
    if not isinstance(matrix, list) or len(matrix) != 16 or any(
            type(value) not in (int, float) or not math.isfinite(value) for value in matrix):
        core.fail("schema", "Expected finite row-major 4x4 transform", "source.world_from_source")
    if any(not math.isclose(matrix[12 + index], expected, rel_tol=0, abs_tol=1e-8)
           for index, expected in enumerate((0, 0, 0, 1))):
        core.fail("schema", "Transform must be affine", "source.world_from_source")
    a, b, c, _, d, e, f, _, g, h, i, _ = matrix[:12]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if not math.isfinite(determinant) or abs(determinant) <= 1e-12:
        core.fail("source_invalid", "Suggestion transform is singular", "source.world_from_source")
    x, y, z = xyz_source
    projected = [matrix[row * 4] * x + matrix[row * 4 + 1] * y +
                 matrix[row * 4 + 2] * z + matrix[row * 4 + 3] for row in range(3)]
    core._vector(projected, "source.world_from_source")
    if any(not math.isclose(expected, actual, rel_tol=1e-6, abs_tol=1e-4)
           for expected, actual in zip(projected, world)):
        core.fail("landmark_space", "Suggestion point and source transform disagree")
    accept = suggestion_accept_command(profile, command, world)
    return {"role": role, "world_position": list(world), "source": copy.deepcopy(source),
            "source_fingerprint": profile["settings"]["model"]["source"]["fingerprint"],
            "accept_command": accept, "saved": False}


def suggestion_target(profile, role):
    """Both suggestion sources respect the same role identity and point lock."""
    if not isinstance(role, str) or role not in ROLES:
        core.fail("schema", "Unsupported humanoid landmark role", "role")
    existing = next(((key, row) for key, row in points(profile).items()
                     if row.get("role") == role), None)
    if existing and existing[1]["locked"]:
        core.fail("landmark_locked", "Unlock the joint point before accepting a suggestion", existing[0])
    return existing


def suggestion_accept_command(profile, command, world):
    """Explicit acceptance reuses the normal guarded add/move implementation."""
    existing = suggestion_target(profile, command["role"])
    core._vector(world, "world_position")
    accept = {"command": "landmark.move" if existing else "landmark.add",
              "character_id": profile["id"], "expected_revision": profile["revision"],
              "expected_scene_token": command["expected_scene_token"], "position": list(world)}
    if existing:
        accept["landmark_id"] = existing[0]
    else:
        accept.update(name=command["role"], role=command["role"])
    return accept


def transition(profile, command, anchor):
    """Prepare a full landmark map, preserving uninterpreted legacy records."""
    op = command["command"]
    fields = {"command", "character_id", "expected_revision", "expected_scene_token"}
    fields |= {"name", "position"} if op == "landmark.add" else {"landmark_id"}
    if op == "landmark.add" and "role" in command:
        fields.add("role")
    if op == "landmark.move":
        fields.add("position")
    if op == "landmark.lock":
        fields.add("locked")
    core._keys(command, fields, "command")
    records = copy.deepcopy(profile["landmarks"])
    if op == "landmark.add":
        core._name(command["name"], "name")
        role = command.get("role")
        if "role" in command and (not isinstance(role, str) or role not in ROLES):
            core.fail("schema", "Unsupported humanoid landmark role", "role")
        key = str(uuid.uuid4())
        occupied = set().union(*(set(profile[domain]) for domain in ("modules", "landmarks", "regions")))
        while key in occupied:
            key = str(uuid.uuid4())
        records[key] = {"id": key, "type": TYPE, "version": 1, "space": SPACE_MARKER, "name": command["name"],
                        "position": [0, 0, 0], "locked": False}
        if role is not None:
            if any(row.get("role") == role for row in points(profile).values()):
                core.fail("duplicate_landmark_role", "Humanoid landmark roles must be unique per character", role)
            records[key]["role"] = role
    else:
        key = command["landmark_id"]
        core._identifier(key, "landmark_id")
        if key not in points(profile):
            core.fail("not_found", "Joint point does not exist", "landmark_id")
        if op != "landmark.lock" and records[key]["locked"]:
            core.fail("landmark_locked", "Unlock the joint point first", key)
    if op in {"landmark.add", "landmark.move"}:
        from mathutils import Vector
        core._vector(command["position"], "position")
        try:
            records[key]["position"] = list(anchor.matrix_world.inverted() @ Vector(command["position"]))
        except (ValueError, OverflowError):
            core.fail("source_invalid", "Anchor transform is not invertible")
        core._vector(records[key]["position"], "position")
    elif op == "landmark.lock":
        if type(command["locked"]) is not bool:
            core.fail("schema", "locked must be boolean", "locked")
        records[key]["locked"] = command["locked"]
    elif op == "landmark.remove":
        del records[key]
    settings = copy.deepcopy(profile["settings"])
    if "landmark_space" not in settings:
        settings["landmark_space"] = initial_space(profile)
    return {"landmarks": records, "settings": settings}

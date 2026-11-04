"""Read-only, source-backed plan for the first Rigify human body candidate.

This module never creates bones or claims that a mesh has good weights. It
identifies the exact joints that a future host adapter may fit and marks all
proportional estimates as unverified.
"""
import copy
import hashlib
import json
import math

from . import core, landmarks, modules

VERSION = "rigify_human_body_v1"
REQUIRED_ROLES = ("pelvis", "neck", "head") + tuple(
    f"{joint}.{side}" for side in ("L", "R")
    for joint in ("shoulder", "elbow", "wrist", "hip", "knee", "ankle"))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _add(a, b):
    return [a[i] + b[i] for i in range(3)]


def _sub(a, b):
    return [a[i] - b[i] for i in range(3)]


def _scale(a, value):
    return [component * value for component in a]


def _distance(a, b):
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def _world(matrix, point):
    return [sum(matrix[row * 4 + col] * point[col] for col in range(3)) +
            matrix[row * 4 + 3] for row in range(3)]


def _height_transform(matrix, up_axis, minimum_m, unit_m, ratio):
    """Uniform world-space scale about the registered lowest body plane."""
    axis = "XYZ".index(up_axis[-1])
    sign = -1 if up_axis.startswith("-") else 1
    column = [matrix[row * 4 + axis] for row in range(3)]
    length = math.sqrt(sum(value * value for value in column))
    if length <= 1e-12:
        core.fail("fit_frame", "Up axis is singular")
    origin = [matrix[i * 4 + 3] for i in range(3)]
    pivot = [origin[i] + column[i] / length * sign * minimum_m / unit_m for i in range(3)]
    return pivot, ratio


def _about(point, pivot, ratio):
    return [pivot[i] + (point[i] - pivot[i]) * ratio for i in range(3)]


def _matrix(matrix):
    if not isinstance(matrix, list) or len(matrix) != 16 or any(
            type(value) not in (int, float) or not math.isfinite(value) for value in matrix):
        core.fail("fit_frame", "Expected a finite row-major 4x4 anchor transform")
    if any(abs(matrix[12 + index] - expected) > 1e-8
           for index, expected in enumerate((0, 0, 0, 1))):
        core.fail("fit_frame", "Anchor transform must be affine")
    a, b, c, _, d, e, f, _, g, h, i, _ = matrix[:12]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if determinant <= 1e-10:
        core.fail("fit_frame", "Human v1 needs a nonreflected, nonsingular anchor transform")
    return (math.sqrt(a * a + d * d + g * g),
            math.sqrt(b * b + e * e + h * h),
            math.sqrt(c * c + f * f + i * i))


def _human_graph(profile):
    blank = copy.deepcopy(profile)
    blank["modules"] = {}
    expected = modules.template(blank, "human")["modules"]
    actual = profile["modules"]
    if set(actual) != set(expected):
        core.fail("fit_unsupported", "Human v1 requires the unchanged human module template")
    for key, row in actual.items():
        structural = {field: value for field, value in row.items() if field != "landmark_refs"}
        if structural != {field: value for field, value in expected[key].items()
                          if field != "landmark_refs"}:
            core.fail("fit_unsupported", "Human v1 requires the unchanged human module template", key)
    return actual


def preview(profile, anchor_matrix):
    """Return a guarded candidate plan, including incomplete reasons when needed."""
    if profile["frame"] != {"units": "meters", "up_axis": "Z", "forward_axis": "-Y",
                            "symmetry_axis": "X"}:
        core.fail("fit_frame", "Human v1 supports meters, Z up, -Y forward and X symmetry")
    x_scale, y_scale, z_scale = _matrix(anchor_matrix)
    graph = _human_graph(profile)
    report = modules.validate(profile)
    if report["unmanaged_landmarks"] or report["role_conflicts"] or report["duplicate_slots"]:
        core.fail("fit_bindings", "Resolve unmanaged, contradictory or duplicate module bindings")
    managed = landmarks.points(profile)
    roles = {row["role"]: (key, row) for key, row in managed.items() if row.get("role")}
    missing_roles = [role for role in REQUIRED_ROLES if role not in roles]
    missing_bindings = []
    for module_id, row in graph.items():
        for slot in modules.SPECS[row["module_type"]][2]:
            stem = modules._ROLE_SLOTS.get((row["module_type"], slot))
            if stem is None:
                continue
            role = stem + "." + row["side"] if row["side"] in ("L", "R") else stem
            point = roles.get(role)
            if point and row["landmark_refs"].get(slot) != point[0]:
                missing_bindings.append({"module_id": module_id, "slot": slot, "role": role})
    evidence = {"dependency_schema": 2, "adapter": VERSION, "profile_id": profile["id"],
                "frame": profile["frame"], "model": profile["settings"]["model"],
                "modules": profile["modules"], "landmarks": profile["landmarks"],
                "landmark_space": profile["settings"].get("landmark_space"),
                "anchor_matrix": anchor_matrix}
    dependency = _digest(evidence)
    digest = _digest({"dependency_fingerprint": dependency, "profile_revision": profile["revision"]})
    base = {"adapter": VERSION, "character_id": profile["id"],
            "profile_revision": profile["revision"], "plan_fingerprint": digest,
            "dependency_fingerprint": dependency,
            "source_fingerprint": profile["settings"]["model"]["source"]["fingerprint"], "ready_for_candidate": False,
            "missing_roles": missing_roles, "missing_bindings": missing_bindings,
            "omitted_modules": ["Look"], "anatomy_verified": False,
            "weights_verified": False, "candidate_generated": False}
    if missing_roles or missing_bindings:
        return base
    local = {role: list(roles[role][1]["position"]) for role in REQUIRED_ROLES}
    model = profile["settings"]["model"]
    height_m = model["height"]["measured_m"]
    unit_m = model["source"]["unit_scale_m"]
    if height_m <= 0 or unit_m <= 0:
        core.fail("fit_geometry", "Measured height and scene unit scale must be positive")
    height_world = height_m / unit_m
    target = model["target_height_m"]
    scale_ratio = (1.0 if model.get("version") == 2 else
                   target / height_m if target is not None else 1.0)
    pivot, _ = _height_transform(anchor_matrix, model["source"]["up_axis"],
                                 model["source_height"]["minimum_m"] if model.get("version") == 2
                                 else model["height"]["minimum_m"], unit_m, scale_ratio)
    height_local_z = height_world / z_scale
    if not (local["pelvis"][2] + height_local_z * 0.01 < local["neck"][2] <
            local["head"][2] - height_local_z * 0.01):
        core.fail("fit_geometry", "Pelvis, neck and head pivots must rise in neutral pose")
    checks = [("torso", "pelvis", "neck", 0.05, 0.7),
              ("neck", "neck", "head", 0.015, 0.35)]
    for side in ("L", "R"):
        sign = 1 if side == "L" else -1
        for joint in ("shoulder", "hip"):
            if sign * (local[f"{joint}.{side}"][0] - local["pelvis"][0]) <= height_world / x_scale * 0.005:
                core.fail("fit_geometry", "Paired joint is on the wrong side", joint + "." + side)
        for label, first, second in (("upper_arm", "shoulder", "elbow"),
                                     ("forearm", "elbow", "wrist"),
                                     ("thigh", "hip", "knee"),
                                     ("shin", "knee", "ankle")):
            checks.append((label + "." + side, first + "." + side,
                           second + "." + side, 0.02, 0.8))
    ratios = {}
    for label, first, second, minimum, maximum in checks:
        ratio = _distance(_world(anchor_matrix, local[first]),
                          _world(anchor_matrix, local[second])) / height_world
        if not minimum <= ratio <= maximum:
            core.fail("fit_geometry", "Joint segment length is implausible", label)
        ratios[label] = ratio
    estimated = {}
    explicit_auxiliary = {}
    auxiliary_slots = {"clavicle": ("base", "clavicle_base"),
                       "leg": ("toe", "toe")}
    for row in graph.values():
        auxiliary = auxiliary_slots.get(row["module_type"])
        if auxiliary is None:
            continue
        slot, stem = auxiliary
        point_id = row["landmark_refs"].get(slot)
        if point_id:
            explicit_auxiliary[f"{stem}.{row['side']}"] = list(managed[point_id]["position"])
    for side in ("L", "R"):
        shoulder, wrist, elbow, ankle = (local[f"{joint}.{side}"] for joint in (
            "shoulder", "wrist", "elbow", "ankle"))
        if f"clavicle_base.{side}" not in explicit_auxiliary:
            estimated[f"clavicle_base.{side}"] = _add(local["neck"],
                                                       _scale(_sub(shoulder, local["neck"]), 0.18))
        if f"toe.{side}" not in explicit_auxiliary:
            estimated[f"toe.{side}"] = _add(ankle, [0, -0.12 * height_world / y_scale,
                                                     -0.015 * height_local_z])
        estimated[f"hand_tip.{side}"] = _add(wrist, _scale(_sub(wrist, elbow), 0.28))
    estimated["head_tip"] = _add(local["head"], _scale(_sub(local["head"], local["neck"]), 0.5))
    base.update({"ready_for_candidate": True, "height_scale_ratio": scale_ratio,
                 "height_pivot_world": pivot,
                 "joint_world": {role: _about(_world(anchor_matrix, point), pivot, scale_ratio) for role, point in local.items()},
                 "explicit_auxiliary": {name: _about(_world(anchor_matrix, point), pivot, scale_ratio)
                                        for name, point in explicit_auxiliary.items()},
                 "estimates": [{"name": name, "world_position": _about(_world(anchor_matrix, point), pivot, scale_ratio),
                                "status": "unverified", "method": "human_v1_proportion"}
                               for name, point in estimated.items()],
                 "segment_height_ratios": ratios,
                 "unsupported_checks": ["mesh_surface_proximity", "foot_roll", "hand_digits",
                                        "skin_weights", "pose_deformation"]})
    return base

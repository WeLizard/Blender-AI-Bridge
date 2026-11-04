"""Pure RS6 diagnostic plans. This module neither exports nor inspects a host.

The adapter must supply fresh candidate/source hashes, select the destination
root, and enforce exclusive bundle creation itself. A valid plan proves only
that these explicit inputs satisfy this schema, never deformation or delivery.
"""
import hashlib
import json
import math
import re

from . import core

SCHEMA_VERSION = 1
VERSION = "rs6_export_plan_v1"
TARGET_AXES = {
    "unity_fbx_generic_v1": {"up_axis": "Y", "forward_axis": "Z"},
    "threejs_glb_v1": {"up_axis": "Y", "forward_axis": "-Z"},
}
REQUIRED_HASHES = frozenset(("source", "rig", "weights", "actions", "morphs"))
MAX_CLIPS = 256
MAX_SAMPLES = 1_000_000
MAX_HASHES = 128
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_BUNDLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_RESERVED = frozenset(("CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$") +
                      tuple(f"{prefix}{number}" for prefix in ("COM", "LPT")
                            for number in range(1, 10)))


def _fail(message, path):
    core.fail("export_plan", message, path)


def _keys(value, expected, path):
    if not isinstance(value, dict) or set(value) != set(expected):
        _fail("Expected exactly these fields: " + ", ".join(expected), path)


def _name(value, path, maximum=128):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum or
            any(ord(char) < 32 or ord(char) == 127 for char in value)):
        _fail("Expected a bounded nonempty name without control characters", path)
    return value


def _number(value, path):
    if type(value) not in (int, float) or not math.isfinite(value):
        _fail("Expected a finite number", path)
    # Stable fingerprints for equivalent integer/float JSON values and -0.0.
    return float(value) if value else 0.0


def _mapping(value, path):
    if not isinstance(value, dict) or len(value) > 4096:
        _fail("Expected a name mapping of at most 4096 entries", path)
    result, targets = {}, set()
    for source, target in value.items():
        _name(source, path)
        _name(target, path + "." + source)
        identity = target.casefold()
        if identity in targets:
            _fail("Exported names must be unique ignoring case", path + "." + source)
        targets.add(identity)
        result[source] = target
    return dict(sorted(result.items()))


def _frame(value):
    path = "settings.character_frame"
    if not isinstance(value, list) or len(value) != 16:
        _fail("Expected a row-major 4x4 character-to-world matrix", path)
    result = [_number(item, path) for item in value]
    if result[12:] != [0, 0, 0, 1]:
        _fail("Character frame must be affine", path)
    a, b, c, _, d, e, f, _, g, h, i, _ = result[:12]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if not math.isfinite(determinant) or determinant <= 1e-12:
        _fail("Character frame must be nonsingular and nonreflected", path)
    return result


def _clips(value):
    if not isinstance(value, list) or len(value) > MAX_CLIPS:
        _fail("Select an explicit list of 0..256 clips; [] means static", "settings.clips")
    result, names, total_samples = [], set(), 0
    for index, clip in enumerate(value):
        path = "settings.clips." + str(index)
        _keys(clip, ("action_id", "slot_id", "name", "frame_start", "frame_end", "fps", "step"), path)
        action = _name(clip["action_id"], path + ".action_id")
        slot = clip["slot_id"]
        if slot is not None:
            _name(slot, path + ".slot_id")
        name = _name(clip["name"], path + ".name")
        if name.casefold() in names:
            _fail("Each exported clip name must be unique", path)
        names.add(name.casefold())
        start = _number(clip["frame_start"], path + ".frame_start")
        end = _number(clip["frame_end"], path + ".frame_end")
        fps = _number(clip["fps"], path + ".fps")
        step = clip["step"]
        if not -1_000_000_000 <= start <= end <= 1_000_000_000:
            _fail("Expected an ordered frame range within +/- 1e9", path)
        if not 0 < fps <= 1000:
            _fail("FPS must be positive and at most 1000", path + ".fps")
        if type(step) is not int or not 1 <= step <= MAX_SAMPLES:
            _fail("Sampling step must be an integer in 1..1000000", path + ".step")
        total_samples += math.floor((end - start) / step) + 1
        if total_samples > MAX_SAMPLES:
            _fail("Clip selection exceeds one million sampled frames", "settings.clips")
        result.append({"action_id": action, "slot_id": slot, "name": name, "frame_start": start,
                       "frame_end": end, "fps": fps, "step": step})
    return sorted(result, key=lambda row: (row["name"], row["action_id"]))


def _destination(value):
    path = "settings.destination"
    _keys(value, ("bundle_name", "policy"), path)
    name = value["bundle_name"]
    if (not isinstance(name, str) or not _BUNDLE.fullmatch(name) or name.endswith(".") or
            name.split(".", 1)[0].upper() in _RESERVED):
        _fail("Expected one safe relative bundle name, without path components", path)
    if value["policy"] != "new_bundle_no_overwrite":
        _fail("A new exclusively created bundle is required", path + ".policy")
    return {"bundle_name": name, "policy": "new_bundle_no_overwrite"}


def _evidence(value):
    _keys(value, ("hashes", "has_bbone", "preserve_volume"), "evidence")
    for flag in ("has_bbone", "preserve_volume"):
        if value[flag] is not False:
            _fail("This diagnostic contract supports no B-Bones or preserve-volume skinning",
                  "evidence." + flag)
    hashes = value["hashes"]
    if (not isinstance(hashes, dict) or not REQUIRED_HASHES <= hashes.keys() or
            len(hashes) > MAX_HASHES):
        _fail("Provide source, rig, weights, actions and morphs hashes (at most 128)",
              "evidence.hashes")
    result = {}
    for name, digest in hashes.items():
        _name(name, "evidence.hashes")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            _fail("Evidence values must be SHA-256 hex digests", "evidence.hashes." + name)
        result[name] = digest.lower()
    return {"hashes": dict(sorted(result.items())), "has_bbone": False, "preserve_volume": False}


def canonical_plan(settings, *, character_id, profile_revision, scene_token,
                   weight_candidate_id, rig_id, evidence):
    """Validate and detach a bounded JSON plan, without host I/O or conversion.

    IDs are canonical UUIDs. Evidence hashes describe exact host input state;
    their freshness and truth are the caller's responsibility. ``unit_scale_m``
    is scene meters per Blender unit, and ``character_frame`` is the unmodified
    row-major character-to-world transform. They are evidence, never applied
    here: a future exporter must define and test conversion exactly once.

    Target axes describe the named preset's intended output frame; they are
    not Blender exporter keyword arguments. Names map source bone/morph names
    to unique export names; source existence must be checked by a host adapter.
    Each clip explicitly identifies an Action and its layered Action slot via
    ``slot_id`` (null only for legacy Actions). Several named clips may sample
    the same Action. Ranges include both endpoints when reached by integer step.
    The host must resolve Action/slot identifiers, bake constraints/drivers, enforce the
    no-overwrite policy, run ADR-070 for FBX, reimport and verify playback.
    """
    core.dumps({"settings": settings, "character_id": character_id,
                "profile_revision": profile_revision, "scene_token": scene_token,
                "weight_candidate_id": weight_candidate_id, "rig_id": rig_id,
                "evidence": evidence})
    _keys(settings, ("schema_version", "target", "clips", "bone_mapping", "morph_mapping",
                     "axes", "unit_scale_m", "character_frame", "destination"), "settings")
    if type(settings["schema_version"]) is not int or settings["schema_version"] != SCHEMA_VERSION:
        _fail("Unsupported export settings schema", "settings.schema_version")
    target = settings["target"]
    if not isinstance(target, str) or target not in TARGET_AXES:
        _fail("Unsupported versioned export preset", "settings.target")
    if settings["axes"] != TARGET_AXES[target]:
        _fail("Axes must exactly match the versioned target preset", "settings.axes")
    unit_scale = _number(settings["unit_scale_m"], "settings.unit_scale_m")
    if unit_scale <= 0:
        _fail("Scene unit scale must be positive", "settings.unit_scale_m")
    for name, value in (("character_id", character_id), ("weight_candidate_id", weight_candidate_id),
                        ("rig_id", rig_id)):
        core._uuid(value, name)
    core._revision(profile_revision, "profile_revision")
    _name(scene_token, "scene_token", 256)
    canonical = {"schema_version": SCHEMA_VERSION, "target": target, "clips": _clips(settings["clips"]),
                 "bone_mapping": _mapping(settings["bone_mapping"], "settings.bone_mapping"),
                 "morph_mapping": _mapping(settings["morph_mapping"], "settings.morph_mapping"),
                 "axes": dict(TARGET_AXES[target]), "unit_scale_m": unit_scale,
                 "character_frame": _frame(settings["character_frame"]),
                 "destination": _destination(settings["destination"])}
    return {"adapter": VERSION, "character_id": character_id, "profile_revision": profile_revision,
            "scene_token": scene_token, "weight_candidate_id": weight_candidate_id, "rig_id": rig_id,
            "settings": canonical, "evidence": _evidence(evidence), "status": "diagnostic_plan",
            "production_ready": False, "exported": False, "roundtrip_verified": False}


def plan_fingerprint(settings, **context):
    """Return (canonical plan, deterministic SHA-256) bound to all explicit inputs."""
    plan = canonical_plan(settings, **context)
    encoded = json.dumps(plan, ensure_ascii=False, allow_nan=False, sort_keys=True,
                         separators=(",", ":"))
    return plan, hashlib.sha256(encoded.encode("utf-8")).hexdigest()

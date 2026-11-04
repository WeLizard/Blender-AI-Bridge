"""Pure, versioned face-channel mapping schema for RS5-A.

This module deliberately has no Blender dependency. Host adapters pass a plain
inventory of registered source UUIDs and their shape-key names.
"""
import hashlib
import json
import re

from . import core

SCHEMA_VERSION = 1
ARKIT_VOCABULARY = "arkit52_v1"
CUSTOM_PREFIX = "custom:"

# Names and spelling follow Apple's ARFaceAnchor.BlendShapeLocation reference.
ARKIT52_CHANNELS = (
    "eyeBlinkLeft", "eyeLookDownLeft", "eyeLookInLeft", "eyeLookOutLeft",
    "eyeLookUpLeft", "eyeSquintLeft", "eyeWideLeft",
    "eyeBlinkRight", "eyeLookDownRight", "eyeLookInRight", "eyeLookOutRight",
    "eyeLookUpRight", "eyeSquintRight", "eyeWideRight",
    "jawForward", "jawLeft", "jawRight", "jawOpen",
    "mouthClose", "mouthFunnel", "mouthPucker", "mouthLeft", "mouthRight",
    "mouthSmileLeft", "mouthSmileRight", "mouthFrownLeft", "mouthFrownRight",
    "mouthDimpleLeft", "mouthDimpleRight", "mouthStretchLeft", "mouthStretchRight",
    "mouthRollLower", "mouthRollUpper", "mouthShrugLower", "mouthShrugUpper",
    "mouthPressLeft", "mouthPressRight", "mouthLowerDownLeft", "mouthLowerDownRight",
    "mouthUpperUpLeft", "mouthUpperUpRight",
    "browDownLeft", "browDownRight", "browInnerUp", "browOuterUpLeft",
    "browOuterUpRight", "cheekPuff", "cheekSquintLeft", "cheekSquintRight",
    "noseSneerLeft", "noseSneerRight", "tongueOut",
)
_ARKIT_SET = frozenset(ARKIT52_CHANNELS)
_CUSTOM_CHANNEL = re.compile(r"^custom:([a-z][a-z0-9_.-]{0,63}):([a-z][a-z0-9_.-]{0,63})$")


def _channel_name(value, path):
    if isinstance(value, str) and value in _ARKIT_SET:
        return
    if isinstance(value, str) and _CUSTOM_CHANNEL.fullmatch(value):
        return
    core.fail("face_mapping", "Unknown channel; custom names use custom:<namespace>:<name>", path)


def _inventory_index(inventory):
    """Validate and index {source_uuid: {shape_keys: [names]}} inventory."""
    if not isinstance(inventory, dict) or not inventory:
        core.fail("face_inventory", "A nonempty registered source inventory is required")
    result = {}
    for source_uuid, source in inventory.items():
        core._uuid(source_uuid, "inventory.source_uuid")
        core._keys(source, ("shape_keys",), "inventory." + source_uuid)
        names = source["shape_keys"]
        if (not isinstance(names, list) or any(not isinstance(name, str) or not name
                                               for name in names)):
            core.fail("face_inventory", "shape_keys must be a list of nonempty names",
                      "inventory." + source_uuid + ".shape_keys")
        if len(names) != len(set(names)):
            core.fail("face_inventory", "Duplicate shape-key names in source inventory",
                      "inventory." + source_uuid + ".shape_keys")
        result[source_uuid] = frozenset(names)
    return result


def canonical_mapping(mapping, inventory):
    """Validate a mapping and return its deterministic canonical JSON value.

    Mapping format: {schema_version, vocabulary, channels}, with each channel
    explicitly targeting a nonempty list of {source_uuid, shape_key_name}
    records. Unmapped vocabulary channels remain valid and can be configured
    later. Targets are ordered by source UUID and shape-key name.
    """
    core._keys(mapping, ("schema_version", "vocabulary", "channels"), "mapping")
    if type(mapping["schema_version"]) is not int or mapping["schema_version"] != SCHEMA_VERSION:
        core.fail("face_mapping", "Unsupported face mapping schema", "mapping.schema_version")
    if mapping["vocabulary"] != ARKIT_VOCABULARY:
        core.fail("face_mapping", "Unsupported channel vocabulary", "mapping.vocabulary")
    channels = mapping["channels"]
    if not isinstance(channels, dict) or len(channels) > 512:
        core.fail("face_mapping", "channels must be an object of at most 512 entries",
                  "mapping.channels")
    if any(not isinstance(channel, str) for channel in channels):
        core.fail("face_mapping", "Channel names must be strings", "mapping.channels")
    # None is used only for validating persisted schema before a host is available.
    # Adapter previews and reads always supply an actual source inventory.
    indexed = _inventory_index(inventory) if inventory is not None else None
    canonical_channels = {}
    targets = set()
    for channel in sorted(channels):
        path = "mapping.channels." + str(channel)
        _channel_name(channel, path)
        channel_targets = channels[channel]
        if not isinstance(channel_targets, list) or not channel_targets or len(channel_targets) > 256:
            core.fail("face_mapping", "Each mapped channel needs 1..256 explicit targets", path)
        normalized_targets = []
        local_targets = set()
        for index, target in enumerate(channel_targets):
            target_path = path + "." + str(index)
            core._keys(target, ("source_uuid", "shape_key_name"), target_path)
            source_uuid, key_name = target["source_uuid"], target["shape_key_name"]
            core._uuid(source_uuid, target_path + ".source_uuid")
            if indexed is not None and source_uuid not in indexed:
                core.fail("face_source_missing", "Target source is not registered",
                          target_path + ".source_uuid")
            if not isinstance(key_name, str) or not key_name.strip() or len(key_name) > 128:
                core.fail("face_mapping", "shape_key_name must contain 1..128 characters",
                          target_path + ".shape_key_name")
            if key_name == "Basis":
                core.fail("face_basis", "Basis cannot be used as a deformation target",
                          target_path + ".shape_key_name")
            if indexed is not None and key_name not in indexed[source_uuid]:
                core.fail("face_key_missing", "Target shape key is not registered on this source",
                          target_path + ".shape_key_name")
            target_id = (source_uuid, key_name)
            if target_id in targets or target_id in local_targets:
                core.fail("face_target_duplicate", "Two channels cannot target the same shape key",
                          target_path)
            local_targets.add(target_id)
            normalized_targets.append({"source_uuid": source_uuid, "shape_key_name": key_name})
        targets.update(local_targets)
        canonical_channels[channel] = sorted(
            normalized_targets, key=lambda row: (row["source_uuid"], row["shape_key_name"]))
    result = {"schema_version": SCHEMA_VERSION, "vocabulary": ARKIT_VOCABULARY,
              "channels": canonical_channels}
    core.dumps(result)
    return result


def validate_saved(value):
    """Validate saved data shape only; scene validity is checked on every face read."""
    core._keys(value, ("schema_version", "mapping", "source_evidence"), "settings.face")
    if type(value["schema_version"]) is not int or value["schema_version"] != SCHEMA_VERSION:
        core.fail("face_mapping", "Unsupported saved face schema", "settings.face.schema_version")
    evidence = value["source_evidence"]
    core._keys(evidence, ("schema_version", "fingerprint"), "settings.face.source_evidence")
    if type(evidence["schema_version"]) is not int or evidence["schema_version"] != 1:
        core.fail("face_mapping", "Unsupported facial source evidence schema")
    digest = evidence["fingerprint"]
    if (not isinstance(digest, str) or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)):
        core.fail("face_mapping", "Expected structural source SHA-256 fingerprint")
    return canonical_mapping(value["mapping"], None)


def mapping_status(saved, collected):
    """Report missing mappings and stale/missing targets without authorizing writes."""
    conflicts, canonical = [], None
    if saved is not None:
        try:
            validate_saved(saved)
            canonical = canonical_mapping(saved["mapping"], collected["inventory"])
            validate_reference_targets(canonical, collected)
            if saved["source_evidence"] != source_summary(collected):
                conflicts.append({"code": "face_stale_source", "path": "settings.face.source_evidence",
                                  "message": "Facial source authoring data changed; preview and save again"})
        except core.StudioError as exc:
            conflicts.append({"code": exc.code, "message": str(exc), "path": exc.path})
    if collected["unsupported"]:
        conflicts.append({"code": "face_unsupported", "path": "source_evidence",
                          "message": "Some source evidence is unsupported; saving is blocked"})
    mapped = canonical["channels"] if canonical else {}
    return {"mapping_present": saved is not None,
            "mapping_valid": saved is not None and canonical is not None and not conflicts,
            "mapping": canonical if canonical is not None else saved.get("mapping") if isinstance(saved, dict) else None,
            "conflicts": conflicts, "unmapped_channels": [name for name in ARKIT52_CHANNELS if name not in mapped],
            "mapped_channel_count": len(mapped)}


def source_summary(collected):
    evidence = collected["source_evidence"]
    return {"schema_version": evidence["schema_version"], "fingerprint": evidence["fingerprint"]}


def validate_reference_targets(mapping, collected):
    """A renamed reference shape remains a basis and cannot become a mapped target."""
    reference = {row["uuid"]: (row.get("keys") or {}).get("reference_key")
                 for row in collected["source_evidence"]["sources"]}
    for channel, targets in mapping["channels"].items():
        for target in targets:
            if target["shape_key_name"] == reference.get(target["source_uuid"]):
                core.fail("face_basis", "Reference shape cannot be used as a deformation target",
                          "mapping.channels." + channel)


def plan_fingerprint(mapping, inventory, *, source_evidence, profile_revision, scene_token, character_id=None):
    """Return (canonical mapping, SHA-256 plan fingerprint) for adapter guards.

    source_evidence is adapter-provided evidence (for example per-source
    geometry/shape-key hashes). Revision and opaque scene token prevent stale
    plans from surviving edits or undo/load ABA changes.
    """
    if type(profile_revision) is not int or not 0 <= profile_revision <= 2**53 - 1:
        core.fail("face_mapping", "profile_revision must be a nonnegative safe integer",
                  "profile_revision")
    if not isinstance(scene_token, str) or not scene_token or len(scene_token) > 256:
        core.fail("face_mapping", "scene_token must be a nonempty opaque string", "scene_token")
    canonical = canonical_mapping(mapping, inventory)
    if character_id is not None:
        core._uuid(character_id, "character_id")
    evidence = {"adapter": "rs5_face_mapping_v1", "mapping": canonical,
                "character_id": character_id,
                "source_evidence": source_evidence, "profile_revision": profile_revision,
                "scene_token": scene_token}
    encoded = json.dumps(evidence, sort_keys=True, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":"))
    core.dumps(evidence)
    return canonical, hashlib.sha256(encoded.encode("utf-8")).hexdigest()

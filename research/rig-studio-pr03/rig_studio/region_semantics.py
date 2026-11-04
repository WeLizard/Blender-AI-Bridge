"""Explicit names and directed intervals for accepted ring guides.

These records describe user intent. They do not classify vertices or edit weights.
"""
import copy
import hashlib
import json
import math
import uuid

from . import core, model


def fingerprint(record):
    encoded = json.dumps(record, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _source(profile):
    registered = profile["settings"].get("model")
    if not isinstance(registered, dict):
        core.fail("source_missing", "Register a body model first")
    return registered["source"]


def _guide(profile, guide_id, *, current=True):
    core._identifier(guide_id, "guide_id")
    guide = profile["regions"].get(guide_id)
    if not isinstance(guide, dict) or guide.get("type") != "ring_guide":
        core.fail("region_invalid", "Station requires an accepted ring guide", guide_id)
    if guide.get("version") != 1:
        core.fail("region_version", "Unsupported ring guide version", guide_id)
    evidence = guide.get("source")
    if not isinstance(evidence, dict):
        core.fail("region_invalid", "Ring guide lacks source evidence", guide_id)
    core._uuid(evidence.get("object_uuid"), guide_id + ".source.object_uuid")
    source_hash = evidence.get("fingerprint")
    if (not isinstance(source_hash, str) or len(source_hash) != 64
            or any(char not in "0123456789abcdef" for char in source_hash)):
        core.fail("region_invalid", "Ring guide has invalid source fingerprint", guide_id)
    core._vector(guide.get("axis_origin"), guide_id + ".axis_origin")
    core._vector(guide.get("axis_direction"), guide_id + ".axis_direction")
    boundaries = guide.get("boundaries")
    if not isinstance(boundaries, list) or len(boundaries) != 2:
        core.fail("region_invalid", "Ring guide has no pair of boundaries", guide_id)
    for index, center in enumerate(boundaries):
        core._vector(center, guide_id + f".boundaries.{index}")
    polygons = guide.get("polygon_indices")
    if (not isinstance(polygons, list) or not 1 <= len(polygons) <= 4096
            or any(type(index) is not int or index < 0 for index in polygons)
            or len(set(polygons)) != len(polygons)):
        core.fail("region_invalid", "Ring guide has invalid selected faces", guide_id)
    if guide.get("provenance") != "selected_annular_patch_centroid_axis" or guide.get("anatomical_validity") != "unverified":
        core.fail("region_invalid", "Ring guide has unsupported provenance", guide_id)
    if current:
        source = _source(profile)
        if source_hash != source["fingerprint"]:
            core.fail("stale_source", "Ring guide belongs to an older model", guide_id)
        if not any(row.get("uuid") == evidence["object_uuid"] and row.get("role") == "body"
                   for row in source["objects"]):
            core.fail("source_invalid", "Ring guide does not belong to a registered body", guide_id)
    return guide


def _station(profile, station_id, *, current=True):
    core._identifier(station_id, "station_id")
    station = profile["regions"].get(station_id)
    if (not isinstance(station, dict) or station.get("type") != "ring_station"
            or station.get("version") != 1 or not isinstance(station.get("region_ids"), list)
            or len(station["region_ids"]) != 1):
        core.fail("region_invalid", "Choose a supported ring station", station_id)
    guide = _guide(profile, station["region_ids"][0], current=current)
    return station, guide


def validate_saved(profile):
    """Validate only our record types; other extension regions stay readable."""
    regions = profile["regions"]
    station_guides = set()
    interval_pairs = set()
    for key, row in regions.items():
        if row.get("type") == "ring_station":
            core._keys(row, {"id", "type", "version", "name", "semantic_role",
                             "region_ids", "anatomical_validity"}, "regions." + key)
            if row["version"] != 1:
                core.fail("region_version", "Unsupported ring station version", key)
            core._name(row["name"], key + ".name")
            core._name(row["semantic_role"], key + ".semantic_role")
            if row["anatomical_validity"] != "unverified" or len(row["region_ids"]) != 1:
                core.fail("schema", "Station must reference one unverified guide", key)
            _guide(profile, row["region_ids"][0], current=False)
            if row["region_ids"][0] in station_guides:
                core.fail("duplicate_region", "Only one station is allowed per guide", key)
            station_guides.add(row["region_ids"][0])
        elif row.get("type") == "ring_interval":
            core._keys(row, {"id", "type", "version", "name", "region_ids",
                             "membership", "blend_policy"}, "regions." + key)
            if row["version"] != 1:
                core.fail("region_version", "Unsupported ring interval version", key)
            core._name(row["name"], key + ".name")
            ids = row["region_ids"]
            if len(ids) != 2 or ids[0] == ids[1] or row["membership"] != "unassigned" or row["blend_policy"] != "unassigned":
                core.fail("schema", "Interval requires distinct stations with unassigned weights", key)
            first, first_guide = _station(profile, ids[0], current=False)
            second, second_guide = _station(profile, ids[1], current=False)
            if (first_guide["source"]["object_uuid"] != second_guide["source"]["object_uuid"]
                    or first_guide["source"]["fingerprint"] != second_guide["source"]["fingerprint"]):
                core.fail("source_invalid", "Interval stations must share one body", key)
            if math.dist(first_guide["axis_origin"], second_guide["axis_origin"]) <= 1e-9:
                core.fail("region_invalid", "Interval stations have the same geometric center", key)
            endpoints = tuple(ids)
            if endpoints in interval_pairs:
                core.fail("duplicate_region", "Directed interval already exists", key)
            interval_pairs.add(endpoints)


def _check_source(profile, expected):
    core._identifier(expected, "expected_source_fingerprint")
    if expected != _source(profile)["fingerprint"]:
        core.fail("stale_source", "Read the current model source fingerprint")


def validate_current(profile, context):
    """Live guard for newly written semantics through generic profile routes."""
    model.current_model(profile, context)
    for row in profile["regions"].values():
        if row.get("type") == "ring_station":
            _station(profile, row["id"])
        elif row.get("type") == "ring_interval":
            _station(profile, row["region_ids"][0])
            _station(profile, row["region_ids"][1])


def changed_requires_live_guard(previous, updated):
    """Pure removal is allowed during recovery; new/edited semantics need a live body."""
    if updated is None:
        return False
    old_regions = previous["regions"] if previous is not None else {}
    new_regions = updated["regions"]
    semantic = {"ring_station", "ring_interval"}
    active = {key: row for key, row in new_regions.items() if row.get("type") in semantic}
    if any(old_regions.get(key) != row for key, row in active.items()):
        return True
    used_guides = {row["region_ids"][0] for row in active.values()
                   if row["type"] == "ring_station"}
    return any(old_regions.get(guide_id) != new_regions.get(guide_id)
               for guide_id in used_guides)


def inspect(profile, context):
    model.current_model(profile, context)
    guides, stations, intervals = [], [], []
    for key, row in sorted(profile["regions"].items()):
        if row.get("type") == "ring_guide":
            try:
                _guide(profile, key)
                status = "current"
            except core.StudioError as exc:
                status = exc.code
            evidence = row.get("source")
            guides.append({"id": key, "status": status, "fingerprint": fingerprint(row),
                           "object_uuid": evidence.get("object_uuid") if isinstance(evidence, dict) else None})
        elif row.get("type") == "ring_station":
            try:
                guide = _guide(profile, row["region_ids"][0])
                status, position = "current", copy.deepcopy(guide["axis_origin"])
            except core.StudioError as exc:
                status, position = exc.code, None
            stations.append({"id": key, "name": row["name"], "semantic_role": row["semantic_role"],
                             "guide_id": row["region_ids"][0], "status": status,
                             "world_position": position, "fingerprint": fingerprint(row)})
        elif row.get("type") == "ring_interval":
            try:
                _first, guide_a = _station(profile, row["region_ids"][0])
                _second, guide_b = _station(profile, row["region_ids"][1])
                status = "current"
                distance = math.dist(guide_a["axis_origin"], guide_b["axis_origin"])
            except core.StudioError as exc:
                status, distance = exc.code, None
            intervals.append({"id": key, "name": row["name"],
                              "from_station_id": row["region_ids"][0],
                              "to_station_id": row["region_ids"][1],
                              "status": status, "distance_world": distance})
    return {"source_fingerprint": _source(profile)["fingerprint"], "guides": guides,
            "stations": stations, "intervals": intervals,
            "weights_assigned": False, "anatomy_verified": False}


def assign_station(profile, command, context):
    core._keys(command, {"command", "character_id", "expected_revision", "expected_scene_token",
                         "expected_source_fingerprint", "guide_id", "expected_guide_fingerprint",
                         "station_id", "name", "semantic_role"}, "command")
    model.current_model(profile, context)
    _check_source(profile, command["expected_source_fingerprint"])
    guide = _guide(profile, command["guide_id"])
    if command["expected_guide_fingerprint"] != fingerprint(guide):
        core.fail("stale_region", "Ring guide changed; inspect it again")
    core._name(command["name"], "name")
    core._name(command["semantic_role"], "semantic_role")
    regions = copy.deepcopy(profile["regions"])
    station_id = command["station_id"]
    if station_id is None:
        if any(row.get("type") == "ring_station" and row.get("region_ids") == [command["guide_id"]]
               for row in regions.values()):
            core.fail("duplicate_region", "Ring guide already has a station")
        station_id = str(uuid.uuid4())
    else:
        core._uuid(station_id, "station_id")
        old = regions.get(station_id)
        if not isinstance(old, dict) or old.get("type") != "ring_station" or old.get("region_ids") != [command["guide_id"]]:
            core.fail("region_invalid", "Explicit station id must refer to this guide")
    regions[station_id] = {"id": station_id, "type": "ring_station", "version": 1,
                           "name": command["name"], "semantic_role": command["semantic_role"],
                           "region_ids": [command["guide_id"]], "anatomical_validity": "unverified"}
    return {"command": "profile.update", "character_id": profile["id"],
            "expected_revision": profile["revision"], "expected_scene_token": command["expected_scene_token"],
            "patch": {"regions": regions}}


def _interval_sample(profile, command, context):
    model.current_model(profile, context)
    _check_source(profile, command["expected_source_fingerprint"])
    first_id, second_id = command["from_station_id"], command["to_station_id"]
    if first_id == second_id:
        core.fail("region_invalid", "Choose two distinct stations")
    first, guide_a = _station(profile, first_id)
    second, guide_b = _station(profile, second_id)
    if guide_a["source"]["object_uuid"] != guide_b["source"]["object_uuid"]:
        core.fail("source_invalid", "Interval stations must share one body")
    records_fingerprint = fingerprint([first, guide_a, second, guide_b])
    distance = math.dist(guide_a["axis_origin"], guide_b["axis_origin"])
    if distance <= 1e-9:
        core.fail("region_invalid", "Stations have the same geometric center")
    return {"from_station_id": first_id, "to_station_id": second_id,
            "from_name": first["name"], "to_name": second["name"],
            "distance_world": distance,
            "records_fingerprint": records_fingerprint,
            "weights_assigned": False, "anatomy_verified": False}


def preview_interval(profile, command, context):
    core._keys(command, {"command", "character_id", "expected_revision", "expected_scene_token",
                         "expected_source_fingerprint",
                         "from_station_id", "to_station_id", "name"}, "command")
    core._name(command["name"], "name")
    result = _interval_sample(profile, command, context)
    accept = copy.deepcopy(command)
    accept["command"] = "region.accept_interval"
    accept["expected_records_fingerprint"] = result["records_fingerprint"]
    accept["expected_preview_fingerprint"] = fingerprint(result)
    result["accept_command"] = accept
    return result


def accept_interval(profile, command, context):
    core._keys(command, {"command", "character_id", "expected_revision", "expected_scene_token",
                         "expected_source_fingerprint", "expected_records_fingerprint",
                         "expected_preview_fingerprint", "from_station_id", "to_station_id", "name"}, "command")
    preview_command = {key: value for key, value in command.items()
                       if key not in {"expected_preview_fingerprint", "expected_records_fingerprint"}}
    preview_command["command"] = "region.preview_interval"
    result = preview_interval(profile, preview_command, context)
    actual = {k: v for k, v in result.items() if k != "accept_command"}
    if (command["expected_records_fingerprint"] != result["records_fingerprint"]
            or command["expected_preview_fingerprint"] != fingerprint(actual)):
        core.fail("stale_region", "Interval preview changed; inspect it again")
    endpoints = [command["from_station_id"], command["to_station_id"]]
    if any(row.get("type") == "ring_interval" and row.get("region_ids") == endpoints
           for row in profile["regions"].values()):
        core.fail("duplicate_region", "Directed interval already exists")
    regions = copy.deepcopy(profile["regions"])
    interval_id = str(uuid.uuid4())
    regions[interval_id] = {"id": interval_id, "type": "ring_interval", "version": 1,
                            "name": command["name"], "region_ids": endpoints,
                            "membership": "unassigned", "blend_policy": "unassigned"}
    return {"command": "profile.update", "character_id": profile["id"],
            "expected_revision": profile["revision"], "expected_scene_token": command["expected_scene_token"],
            "patch": {"regions": regions}}

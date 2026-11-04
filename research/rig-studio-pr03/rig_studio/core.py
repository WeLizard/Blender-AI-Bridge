"""Rig Studio's bounded, immutable JSON command engine. No Blender dependency."""
import copy
import hashlib
import json
import math
import uuid

API_VERSION = 1
SCHEMA_VERSION = 1
MAX_JSON_BYTES = 1_048_576
MAX_STORE_BYTES = 8_388_608
MAX_CHARACTERS = 64
MAX_KNOWN_IDS = 1024
MAX_RECORDS = 2048
EXPORT_TARGETS = ("unity", "unreal", "godot", "threejs", "custom")
COMMANDS = (
    "capabilities", "profile.create", "profile.read", "profile.update",
    "profile.import", "profile.export", "profile.validate", "profile.restore",
    "rig.build_probe", "model.inspect", "model.register", "model.refresh", "model.set_height",
    "model.setup", "workspace.open",
    "scene.inspect", "scene.object.inspect",
    "window.inspect", "window.restore", "view.inspect", "view.capture",
    "view.navigate", "view.observe", "view.locate",
    "landmark.inspect", "landmark.propose", "landmark.suggest_geometry", "landmark.accept_geometry",
    "region.preview_ring", "region.accept_ring", "region.inspect",
    "region.assign_station", "region.preview_interval", "region.accept_interval",
    "landmark.add", "landmark.move", "landmark.lock", "landmark.remove",
    "module.inspect", "module.template.preview", "module.template.apply", "module.bind", "module.unbind",
    "module.auto_bind.preview", "module.auto_bind.apply",
    "rig.fit.preview", "rig.fit.candidate",
    "weights.preview", "weights.candidate", "weights.inspect", "weights.pose_check",
    "face.inspect", "face.mapping.preview", "face.mapping.apply",
)
JOURNAL_COMMANDS = frozenset(COMMANDS) | {"profile.setup"}


class StudioError(ValueError):
    def __init__(self, code, message, path=""):
        super().__init__(message)
        self.code, self.path = code, path


def fail(code, message, path=""):
    raise StudioError(code, message, path)


def error(exc):
    return {"ok": False, "api_version": API_VERSION, "error": {
        "code": exc.code, "message": str(exc), "path": exc.path}}


def success(result):
    return {"ok": True, "api_version": API_VERSION, "result": result}


def _bounded(value, limit=MAX_JSON_BYTES):
    """Check depth/node count before serialization, including cyclic Python input."""
    count, active = 0, set()

    def walk(item, depth):
        nonlocal count
        count += 1
        if count > 50_000 or depth > 32:
            fail("payload_limit", "JSON is too large or deeply nested")
        if isinstance(item, (dict, list)):
            if id(item) in active:
                fail("invalid_json", "Cyclic Python value is not JSON")
            active.add(id(item))
            if isinstance(item, dict):
                for key, child in item.items():
                    if not isinstance(key, str):
                        fail("invalid_json", "JSON object keys must be strings")
                    walk(key, depth + 1)
                    walk(child, depth + 1)
            else:
                for child in item:
                    walk(child, depth + 1)
            active.remove(id(item))
        elif isinstance(item, str):
            if len(item) > limit:
                fail("payload_limit", "String exceeds payload limit")
        elif type(item) in (int, float):
            if type(item) is int and item.bit_length() > 256:
                fail("payload_limit", "Integer exceeds payload limit")
            if not math.isfinite(item):
                fail("nonfinite", "JSON numbers must be finite")
        elif item is not None and type(item) is not bool:
            fail("invalid_json", "Only JSON values are accepted")

    walk(value, 0)
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > limit:
        fail("payload_limit", "JSON exceeds byte limit")
    return encoded


def dumps(value, limit=MAX_JSON_BYTES):
    return _bounded(value, limit)


def loads(text, limit=MAX_JSON_BYTES):
    if not isinstance(text, str):
        fail("invalid_json", "Expected JSON text")
    if len(text) > limit or len(text.encode("utf-8")) > limit:
        fail("payload_limit", "JSON exceeds byte limit")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                fail("duplicate_id", "Duplicate JSON object key", key)
            result[key] = value
        return result

    try:
        value = json.loads(text, object_pairs_hook=pairs,
                           parse_constant=lambda value: fail("nonfinite", "Nonfinite JSON number"))
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, StudioError):
            raise
        fail("invalid_json", "Malformed JSON")
    _bounded(value, limit)
    return value


def empty_store():
    return {"schema_version": 1, "characters": {}, "revision_high_water": {}, "previous": {}, "journal": []}


def _object(value, path):
    if not isinstance(value, dict):
        fail("schema", "Expected object", path)


def _keys(value, required, path):
    _object(value, path)
    if set(value) != set(required):
        fail("schema", "Incorrect fields; expected " + ", ".join(required), path)


def _identifier(value, path):
    if not isinstance(value, str) or not value or len(value) > 128:
        fail("schema", "Expected nonempty identifier (max 128 characters)", path)


def _uuid(value, path):
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, AttributeError):
        fail("schema", "Expected canonical UUID", path)


def _name(value, path):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        fail("schema", "Name must contain 1..128 characters", path)


def _revision(value, path):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        fail("schema", "Revision must be a nonnegative safe integer", path)


def _vector(value, path):
    if not isinstance(value, list) or len(value) != 3 or any(
            type(v) not in (int, float) or not math.isfinite(v) for v in value):
        fail("schema", "Expected finite XYZ array", path)


def _frame(value, path):
    _keys(value, ("units", "up_axis", "forward_axis", "symmetry_axis"), path)
    if value["units"] not in ("meters", "centimeters", "millimeters"):
        fail("schema", "Unsupported units", path + ".units")
    axes = ("X", "-X", "Y", "-Y", "Z", "-Z")
    if value["up_axis"] not in axes or value["forward_axis"] not in axes:
        fail("schema", "Invalid signed axis", path)
    if value["up_axis"].lstrip("-") == value["forward_axis"].lstrip("-"):
        fail("schema", "Up and forward axes must be perpendicular", path)
    if value["symmetry_axis"] not in (None, "X", "Y", "Z"):
        fail("schema", "Invalid symmetry axis", path)


def _model(value):
    """Persisted source evidence. Host rechecks it against actual datablocks."""
    path = "settings.model"
    version = value.get("version")
    if version == 1:
        _keys(value, ("version", "source", "height", "target_height_m"), path)
    elif version == 2:
        _keys(value, ("version", "source", "source_height", "height", "target_height_m",
                      "working"), path)
    else:
        fail("schema", "Unsupported model contract", path + ".version")
    source = value["source"]
    _keys(source, ("objects", "fingerprint", "unit_scale_m", "up_axis"), path + ".source")
    objects = source["objects"]
    if not isinstance(objects, list) or not objects or len(objects) > 256:
        fail("schema", "Expected 1..256 source objects", path + ".source.objects")
    seen = set()
    body = 0
    for index, item in enumerate(objects):
        item_path = path + ".source.objects." + str(index)
        _keys(item, ("uuid", "role", "topology_hash", "positions_hash", "matrix_hash"), item_path)
        _uuid(item["uuid"], item_path + ".uuid")
        if item["uuid"] in seen:
            fail("duplicate_id", "Duplicate source UUID", item_path + ".uuid")
        seen.add(item["uuid"])
        if item["role"] not in ("body", "other"):
            fail("schema", "Source role must be body or other", item_path + ".role")
        body += item["role"] == "body"
        for key in ("topology_hash", "positions_hash", "matrix_hash"):
            digest = item[key]
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                fail("schema", "Expected SHA-256 hex digest", item_path + "." + key)
    if body == 0:
        fail("schema", "At least one body mesh is required", path + ".source.objects")
    digest = source["fingerprint"]
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        fail("schema", "Expected SHA-256 fingerprint", path + ".source.fingerprint")
    unit = source["unit_scale_m"]
    if type(unit) not in (int, float) or not math.isfinite(unit) or unit <= 0:
        fail("schema", "Unit scale must be positive meters per Blender unit", path + ".source.unit_scale_m")
    if source["up_axis"] not in ("X", "-X", "Y", "-Y", "Z", "-Z"):
        fail("schema", "Invalid source up axis", path + ".source.up_axis")
    height = value["height"]
    _keys(height, ("measured_m", "minimum_m", "maximum_m"), path + ".height")
    for key in height:
        number = height[key]
        if type(number) not in (int, float) or not math.isfinite(number):
            fail("schema", "Height values must be finite", path + ".height." + key)
    if height["measured_m"] <= 0 or height["maximum_m"] <= height["minimum_m"]:
        fail("schema", "Body height must be positive", path + ".height")
    target = value["target_height_m"]
    if target is not None and (type(target) not in (int, float) or not math.isfinite(target) or target <= 0):
        fail("schema", "Target height must be positive meters or null", path + ".target_height_m")
    if version == 2:
        _height(value["source_height"], path + ".source_height")
        working = value["working"]
        _keys(working, ("version", "source_fingerprint", "working_fingerprint",
                        "target_height_m", "scale_ratio", "pivot_world", "objects",
                        "fingerprint"), path + ".working")
        if type(working["version"]) is not int or working["version"] not in (1, 2):
            fail("schema", "Unsupported working model manifest", path + ".working.version")
        for field in ("source_fingerprint", "working_fingerprint", "fingerprint"):
            digest = working[field]
            if not isinstance(digest, str) or len(digest) != 64 or any(
                    c not in "0123456789abcdef" for c in digest):
                fail("schema", "Expected SHA-256 fingerprint", path + ".working." + field)
        if working["source_fingerprint"] != source["fingerprint"]:
            fail("schema", "Working manifest must bind to canonical source", path + ".working")
        if working["target_height_m"] != target:
            fail("schema", "Working target must match model target", path + ".working.target_height_m")
        ratio = working["scale_ratio"]
        if type(ratio) not in (int, float) or not math.isfinite(ratio) or ratio <= 0:
            fail("schema", "Working scale ratio must be positive", path + ".working.scale_ratio")
        expected_ratio = (target / value["source_height"]["measured_m"]
                          if target is not None else 1.0)
        if not math.isclose(ratio, expected_ratio, rel_tol=1e-9, abs_tol=1e-9):
            fail("schema", "Working scale ratio does not match target height", path + ".working.scale_ratio")
        manifest_payload = {key: item for key, item in working.items() if key != "fingerprint"}
        manifest_digest = hashlib.sha256(json.dumps(manifest_payload, sort_keys=True,
            allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        if working["fingerprint"] != manifest_digest:
            fail("schema", "Working manifest fingerprint does not match its contents",
                 path + ".working.fingerprint")
        _vector(working["pivot_world"], path + ".working.pivot_world")
        rows = working["objects"]
        if not isinstance(rows, list) or len(rows) != len(objects):
            fail("schema", "Working objects must map every source object", path + ".working.objects")
        by_uuid = {row["uuid"]: row["role"] for row in objects}
        found = set()
        for index, row in enumerate(rows):
            row_path = path + ".working.objects." + str(index)
            _keys(row, ("uuid", "role", "name"), row_path)
            _uuid(row["uuid"], row_path + ".uuid")
            _name(row["name"], row_path + ".name")
            if row["uuid"] not in by_uuid or by_uuid[row["uuid"]] != row["role"] or row["uuid"] in found:
                fail("schema", "Working object must map one canonical source object", row_path)
            found.add(row["uuid"])
        if found != set(by_uuid):
            fail("schema", "Every canonical source needs a working object", path + ".working.objects")


def _height(height, path):
    _keys(height, ("measured_m", "minimum_m", "maximum_m"), path)
    for key, number in height.items():
        if type(number) not in (int, float) or not math.isfinite(number):
            fail("schema", "Height values must be finite", path + "." + key)
    if height["measured_m"] <= 0 or height["maximum_m"] <= height["minimum_m"]:
        fail("schema", "Body height must be positive", path)


def validate_profile(profile):
    _bounded(profile)
    _keys(profile, ("schema_version", "id", "name", "revision", "frame", "export_target",
                    "modules", "landmarks", "regions", "settings"), "profile")
    if type(profile["schema_version"]) is not int or profile["schema_version"] != SCHEMA_VERSION:
        fail("schema_version", "Unsupported profile schema", "schema_version")
    _uuid(profile["id"], "id")
    _name(profile["name"], "name")
    _revision(profile["revision"], "revision")
    _frame(profile["frame"], "frame")
    if profile["export_target"] not in EXPORT_TARGETS:
        fail("schema", "Unknown export target", "export_target")
    _object(profile["settings"], "settings")
    if "model" in profile["settings"]:
        _model(profile["settings"]["model"])
    if "face" in profile["settings"]:
        from . import face_mapping
        face_mapping.validate_saved(profile["settings"]["face"])
    if "bone_names" in profile["settings"]:
        names = profile["settings"]["bone_names"]
        _object(names, "settings.bone_names")
        if len(names) > MAX_RECORDS:
            fail("payload_limit", "Too many bone name overrides")
        for role_id, name in names.items():
            _identifier(role_id, "settings.bone_names")
            _name(name, "settings.bone_names." + role_id)
    ids = set()
    for domain in ("modules", "landmarks", "regions"):
        records = profile[domain]
        _object(records, domain)
        if len(records) > MAX_RECORDS:
            fail("payload_limit", "Too many records", domain)
        for key, record in records.items():
            _identifier(key, domain)
            _object(record, domain + "." + key)
            if record.get("id") != key:
                fail("schema", "Record id must equal map key", domain + "." + key)
            if key in ids:
                fail("duplicate_id", "IDs must be unique across record maps", key)
            ids.add(key)
            _identifier(record.get("type"), domain + "." + key + ".type")
            if type(record.get("version")) is not int or record["version"] < 1:
                fail("schema", "Record version must be positive integer", key)
            if "frame" in record:
                _frame(record["frame"], key + ".frame")
            if domain == "landmarks":
                _vector(record.get("position"), key + ".position")
                if "locked" in record and type(record["locked"]) is not bool:
                    fail("schema", "locked must be boolean", key)
            mirror = record.get("mirror_id")
            if mirror is not None:
                if not isinstance(mirror, str) or mirror == key or mirror not in records:
                    fail("dangling_ref", "Invalid symmetry counterpart", key)
                if not isinstance(records[mirror], dict) or records[mirror].get("mirror_id") != key:
                    fail("schema", "Symmetry pair must be reciprocal", key)
    # Only typed reference fields are interpreted; extension payloads remain data.
    for domain in ("modules", "landmarks", "regions"):
        records = profile[domain]
        graph = {}
        for key, record in records.items():
            parent = record.get("parent_id")
            refs = [] if parent is None else [parent]
            dependencies = record.get("depends_on", [])
            if not isinstance(dependencies, list) or any(not isinstance(x, str) for x in dependencies):
                fail("schema", "depends_on must be an ID array", key)
            refs += dependencies
            if any(not isinstance(x, str) or x not in records for x in refs):
                fail("dangling_ref", "Missing parent/dependency in same domain", key)
            graph[key] = refs
            for field, target in (("module_ids", "modules"), ("landmark_ids", "landmarks"),
                                  ("region_ids", "regions")):
                if field in record:
                    links = record[field]
                    if not isinstance(links, list) or any(not isinstance(x, str) or
                            x not in profile[target] for x in links):
                        fail("dangling_ref", "Missing typed record reference", key + "." + field)
        # Iterative DFS avoids Python recursion for legal deep module chains.
        state = {}
        for root in graph:
            stack = [(root, False)]
            while stack:
                node, leaving = stack.pop()
                if leaving:
                    state[node] = 2
                    continue
                if state.get(node) == 1:
                    fail("cycle", "Hierarchy/dependency cycle", node)
                if state.get(node) == 2:
                    continue
                state[node] = 1
                stack.append((node, True))
                stack.extend((child, False) for child in graph[node])
    from . import landmarks
    landmarks.validate(profile)
    from . import modules
    modules.validate(profile)
    from . import region_semantics
    region_semantics.validate_saved(profile)
    return {"valid": True, "schema_version": SCHEMA_VERSION, "revision": profile["revision"],
            "counts": {name: len(profile[name]) for name in ("modules", "landmarks", "regions")}}


def validate_store(store):
    _bounded(store, MAX_STORE_BYTES)
    _keys(store, ("schema_version", "characters", "revision_high_water", "previous", "journal"), "store")
    if type(store["schema_version"]) is not int or store["schema_version"] != 1:
        fail("schema_version", "Unsupported scene store schema")
    _object(store["characters"], "characters")
    _object(store["previous"], "previous")
    _object(store["revision_high_water"], "revision_high_water")
    if len(store["revision_high_water"]) > MAX_KNOWN_IDS:
        fail("payload_limit", "Too many known character identities")
    for key, revision in store["revision_high_water"].items():
        _uuid(key, "revision_high_water")
        _revision(revision, "revision_high_water." + key)
    if len(store["characters"]) > MAX_CHARACTERS:
        fail("payload_limit", "Too many characters")
    for key, profile in store["characters"].items():
        validate_profile(profile)
        if profile["id"] != key:
            fail("schema", "Character ID must equal map key", key)
        if store["revision_high_water"].get(key) != profile["revision"]:
            fail("schema", "Active revision must equal durable high-water mark", key)
    for key, snapshot in store["previous"].items():
        if key not in store["characters"]:
            fail("dangling_ref", "Snapshot must belong to current character", key)
        if snapshot is not None:
            validate_profile(snapshot)
            if snapshot["id"] != key:
                fail("schema", "Snapshot cannot cross character boundary", key)
    if not isinstance(store["journal"], list) or len(store["journal"]) > 100:
        fail("schema", "Journal must contain at most 100 entries")
    for entry in store["journal"]:
        _keys(entry, ("command", "character_id", "from_revision", "to_revision"), "journal")
        if entry["command"] not in JOURNAL_COMMANDS:
            fail("schema", "Unknown journal command")
        _uuid(entry["character_id"], "journal.character_id")
        for field in ("from_revision", "to_revision"):
            if entry[field] is not None:
                _revision(entry[field], "journal." + field)
    return True


def read_store(text):
    store = empty_store() if text == "" else loads(text, MAX_STORE_BYTES)
    validate_store(store)
    return store


def _profile(store, character_id):
    _uuid(character_id, "character_id")
    if character_id not in store["characters"]:
        fail("not_found", "Character does not exist", "character_id")
    return store["characters"][character_id]


def _expected(command, profile):
    value = command.get("expected_revision")
    _revision(value, "expected_revision")
    if value != profile["revision"]:
        fail("stale_revision", "Profile revision has changed", "expected_revision")
    if value == 2**53 - 1:
        fail("revision_limit", "Revision limit reached")


def apply(store, command, *, landmark_action=None):
    """Return (new_store, response); failure/read always returns original store.

    Never mutate input. Existing-character writes require expected_revision.
    One previous profile snapshot per character survives save/reopen.
    """
    try:
        validate_store(store)
        _bounded(command)
        _object(command, "command")
        op = command.get("command")
        fields = {
            "capabilities": {"command"}, "profile.create": {"command", "name", "frame", "export_target"},
            "profile.read": {"command", "character_id"},
            "profile.update": {"command", "character_id", "expected_revision", "patch"},
            "profile.import": {"command", "character_id", "expected_revision", "profile_json"},
            "profile.export": {"command", "character_id"},
            "profile.validate": {"command", "character_id", "profile_json"},
            "profile.restore": {"command", "character_id", "expected_revision"},
        }
        if not isinstance(op, str) or op not in fields:
            fail("unknown_command", "Unsupported core command", "command")
        if set(command) - fields[op]:
            fail("schema", "Unknown command fields", "command")
        if op == "capabilities":
            return store, success({"schema_version": 1, "commands": list(COMMANDS),
                                   "limits": {"profile_bytes": MAX_JSON_BYTES,
                                              "store_bytes": MAX_STORE_BYTES,
                                              "characters": MAX_CHARACTERS, "journal": 100},
                                   "known_identity_limit": MAX_KNOWN_IDS,
                                   "stage": "RS1+model-workspace", "region_masks_implemented": False,
                                   "model_registration_implemented": True,
                                   "workspace_implemented": True,
                                   "landmarks_implemented": True,
                                   "export_targets": list(EXPORT_TARGETS), "exporters_implemented": False})
        if op == "profile.validate":
            if "profile_json" in command and "character_id" in command:
                fail("schema", "Choose profile_json or character_id")
            profile = loads(command["profile_json"]) if "profile_json" in command else _profile(
                store, command.get("character_id"))
            return store, success(validate_profile(profile))
        if op == "profile.read":
            if "character_id" not in command:
                return store, success({"characters": [
                    {"id": p["id"], "name": p["name"], "revision": p["revision"]}
                    for p in store["characters"].values()], "journal": copy.deepcopy(store["journal"])})
            profile = _profile(store, command["character_id"])
            return store, success({"profile": copy.deepcopy(profile),
                                   "can_restore": profile["id"] in store["previous"]})
        if op == "profile.export":
            return store, success({"profile_json": dumps(_profile(store, command.get("character_id")))})
        previous, character_id = None, command.get("character_id")
        if op == "profile.create":
            if len(store["characters"]) >= MAX_CHARACTERS:
                fail("payload_limit", "Character limit reached")
            if len(store["revision_high_water"]) >= MAX_KNOWN_IDS:
                fail("payload_limit", "Known identity limit reached; tombstones cannot be discarded safely")
            character_id = str(uuid.uuid4())
            while character_id in store["revision_high_water"]:
                character_id = str(uuid.uuid4())
            profile = {"schema_version": 1, "id": character_id, "name": command.get("name"),
                       "revision": 0, "frame": command.get("frame", {
                           "units": "meters", "up_axis": "Z", "forward_axis": "-Y", "symmetry_axis": "X"}),
                       "export_target": command.get("export_target", "unity"),
                       "modules": {}, "landmarks": {}, "regions": {}, "settings": {}}
        elif op == "profile.import":
            profile = loads(command.get("profile_json"))
            validate_profile(profile)
            if character_id is not None and character_id != profile["id"]:
                fail("schema", "Import cannot replace another character ID", "character_id")
            character_id = profile["id"]
            if character_id in store["characters"]:
                previous = _profile(store, character_id)
                _expected(command, previous)
                profile["revision"] = previous["revision"] + 1
            else:
                if command.get("expected_revision") is not None:
                    fail("stale_revision", "New import requires no expected_revision")
                if len(store["characters"]) >= MAX_CHARACTERS:
                    fail("payload_limit", "Character limit reached")
                high_water = store["revision_high_water"].get(character_id)
                if high_water is None and len(store["revision_high_water"]) >= MAX_KNOWN_IDS:
                    fail("payload_limit", "Known identity limit reached; tombstones cannot be discarded safely")
                if high_water == 2**53 - 1:
                    fail("revision_limit", "Identity revision limit reached")
                profile["revision"] = high_water + 1 if high_water is not None else 0
        else:
            previous = _profile(store, character_id)
            _expected(command, previous)
            if op == "profile.restore":
                if character_id not in store["previous"]:
                    fail("no_snapshot", "No previous operation to restore")
                profile = copy.deepcopy(store["previous"][character_id])
                if profile is not None:
                    profile["revision"] = previous["revision"] + 1
            else:
                patch = command.get("patch")
                _object(patch, "patch")
                if not patch or set(patch) - {"name", "frame", "export_target", "modules", "landmarks", "regions", "settings"}:
                    fail("schema", "Patch must contain editable profile fields", "patch")
                profile = copy.deepcopy(previous)
                profile.update(copy.deepcopy(patch))
                profile["revision"] += 1
        if profile is not None:
            validate_profile(profile)
            if op == "profile.update":
                from . import landmarks
                landmarks.guard_update(previous, profile, landmark_action)
        candidate = copy.deepcopy(store)
        if profile is None:
            del candidate["characters"][character_id]
            candidate["revision_high_water"][character_id] = previous["revision"] + 1
        else:
            candidate["characters"][character_id] = copy.deepcopy(profile)
            candidate["revision_high_water"][character_id] = profile["revision"]
        if op == "profile.restore":
            candidate["previous"].pop(character_id, None)
        else:
            candidate["previous"][character_id] = copy.deepcopy(previous)
        candidate["journal"].append({"command": op, "character_id": character_id,
                                     "from_revision": previous["revision"] if previous else None,
                                     "to_revision": profile["revision"] if profile else None})
        candidate["journal"] = candidate["journal"][-100:]
        validate_store(candidate)
        return candidate, success({"character_id": character_id, "profile": copy.deepcopy(profile),
                                   "restored": op == "profile.restore"})
    except StudioError as exc:
        return store, error(exc)

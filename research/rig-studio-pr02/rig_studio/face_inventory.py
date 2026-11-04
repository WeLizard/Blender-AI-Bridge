"""Read-only RS5 facial source evidence, separate from ``model.source``.

No evaluated geometry, operators, dependency-graph updates or ID allocation are
used. Call on Blender's main thread. An ``unsupported`` entry means the evidence
is incomplete and must not authorize a future mutating facial operation.
"""
import hashlib
import json
import math
import threading

from . import core, model

SCHEMA_VERSION = 1

# Ownership/backreferences are not animation content. Traversing these would
# recurse into the scene, or into the same FCurve through its action group.
_SKIP = frozenset({"rna_type", "id_data", "original", "library", "override_library",
                   "asset_data", "preview", "users", "use_fake_user", "use_extra_user",
                   "is_embedded_data", "is_evaluated", "is_library_indirect",
                   "is_missing", "is_runtime_data", "tag", "session_uid", "is_valid", "is_empty"})


def _animation_paths(animation):
    if animation is None:
        return []
    paths = [curve.data_path for curve in getattr(animation, "drivers", ())]
    action = getattr(animation, "action", None)
    if action is None:
        return paths
    curves = [curve for layer in getattr(action, "layers", ()) for strip in getattr(layer, "strips", ())
              for bag in getattr(strip, "channelbags", ()) for curve in bag.fcurves]
    curves += list(getattr(action, "fcurves", ()))
    return paths + [curve.data_path for curve in curves]


def _key_dynamic_metadata(keys):
    animation = getattr(keys, "animation_data", None)
    if animation is None:
        return False
    if getattr(animation, "drivers", ()) or getattr(animation, "nla_tracks", ()):
        return True
    # Value/eval_time animation affects evaluation, while mapping refers to authored forms.
    return any(path != "eval_time" and not (
        path.startswith("key_blocks[") and path.endswith("].value")) for path in _animation_paths(animation))


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False, separators=(",", ":")).encode("utf8")).hexdigest()


class _Evidence:
    def __init__(self):
        self.unsupported = []
        self.actions = {}

    def unsupported_at(self, path, reason):
        self.unsupported.append({"path": path, "reason": reason})
        return None

    def identity(self, value):
        library = getattr(value, "library", None)
        return {"type": value.bl_rna.identifier,
                "name": getattr(value, "name_full", getattr(value, "name", "")),
                "library": getattr(library, "filepath", None)}

    def custom(self, value, path):
        if not hasattr(value, "keys"):
            return {}
        return {str(key): self.value(value[key], path + "." + str(key))
                for key in sorted(value.keys())}

    def value(self, value, path, stack=()):
        if value is None or isinstance(value, (str, bool, int)):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else self.unsupported_at(path, "Non-finite number")
        if isinstance(value, set):
            return sorted(self.value(item, path, stack) for item in value)
        if hasattr(value, "bl_rna"):
            return self.rna(value, path, stack)
        if isinstance(value, dict) or hasattr(value, "to_dict"):
            mapping = value if isinstance(value, dict) else value.to_dict()
            return {str(key): self.value(item, path + "." + str(key), stack)
                    for key, item in sorted(mapping.items())}
        try:
            return [self.value(item, path + "." + str(i), stack)
                    for i, item in enumerate(value)]
        except TypeError:
            return self.unsupported_at(path, "Unsupported value type: " + type(value).__name__)

    def rna(self, value, path, stack=(), *, expand_id=False):
        identifier = value.bl_rna.identifier
        # Blender IDs expose a persistent name/library. References are captured
        # without following the whole scene; Action content is captured once.
        is_id = hasattr(value, "name_full") and hasattr(value, "library")
        if is_id and not expand_id:
            identity = self.identity(value)
            if identifier == "Action":
                token = json.dumps(identity, sort_keys=True)
                if token not in self.actions:
                    self.actions[token] = None
                    self.actions[token] = self.rna(value, "actions." + token, expand_id=True)
            return {"id": identity}
        pointer = value.as_pointer() if hasattr(value, "as_pointer") else id(value)
        if pointer in stack or len(stack) >= 24:
            return self.unsupported_at(path, "RNA cycle or depth limit: " + identifier)
        stack = (*stack, pointer)
        result = {"rna_type": identifier}
        if is_id:
            result["id"] = self.identity(value)
        for prop in value.bl_rna.properties:
            name = prop.identifier
            if name in _SKIP:
                continue
            # ActionGroup.channels and FCurve.group point back to each other.
            # Group data itself is available under Action.groups or channelbags.
            if identifier == "ActionGroup" and name == "channels":
                continue
            try:
                item = getattr(value, name)
                if prop.type == "COLLECTION":
                    result[name] = {"items": [self.value(child, path + "." + name + "." + str(i), stack)
                                              for i, child in enumerate(item)],
                                    "settings": self.rna(item, path + "." + name, stack)
                                    if hasattr(item, "bl_rna") else None}
                elif name == "group" and identifier == "FCurve":
                    result[name] = getattr(item, "name", None)
                elif name == "active" and prop.type == "POINTER":
                    result[name] = getattr(item, "name", None)
                else:
                    result[name] = self.value(item, path + "." + name, stack)
            except Exception as exc:
                self.unsupported_at(path + "." + name, "Unreadable RNA: " + type(exc).__name__)
        if is_id:
            try:
                result["custom_properties"] = self.custom(value, path + ".custom_properties")
            except Exception as exc:
                self.unsupported_at(path + ".custom_properties", "Unreadable properties: " + type(exc).__name__)
        return result

    def animation(self, owner, path):
        animation = getattr(owner, "animation_data", None)
        return None if animation is None else self.rna(animation, path)

    def points(self, points, path):
        return [self.value(point.co, path + "." + str(i)) for i, point in enumerate(points)]

    def source(self, obj, source_uuid):
        path = "sources." + source_uuid
        mesh = obj.data
        keys = mesh.shape_keys
        animation = getattr(obj, "animation_data", None)
        transform_paths = {"location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale",
                           "delta_location", "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale",
                           "matrix_world", "matrix_basis", "matrix_local"}
        dynamic_transform = (any(path in transform_paths for path in _animation_paths(animation))
            or bool(getattr(animation, "nla_tracks", ())) or getattr(obj, "parent", None) is not None
            or bool(getattr(obj, "constraints", ())))
        if dynamic_transform:
            self.unsupported_at(path + ".transform", "Animated, parented or constrained transforms are unsupported for mapping apply")
        dynamic_metadata = keys is not None and _key_dynamic_metadata(keys)
        if dynamic_metadata:
            self.unsupported_at(path + ".keys.metadata", "Key drivers, NLA or metadata animation are unsupported for mapping apply")
        key_rows = []
        if keys is not None:
            for i, key in enumerate(keys.key_blocks):
                relative = key.relative_key
                row = {"name": key.name, "coordinates": self.points(key.data, path + ".keys." + str(i)),
                       "relative_key": relative.name if relative is not None else None}
                for name in ("slider_min", "slider_max", "mute", "vertex_group",
                             "interpolation", "frame"):
                    row[name] = (None if dynamic_metadata else
                                 self.value(getattr(key, name), path + ".keys." + str(i) + "." + name))
                key_rows.append(row)
        mask_names = sorted({key.vertex_group for key in keys.key_blocks if key.vertex_group}) if keys is not None else []
        group_indices = {group.name: group.index for group in getattr(obj, "vertex_groups", ())}
        masks = []
        for name in mask_names:
            index = group_indices.get(name)
            weights = []
            for vertex in mesh.vertices:
                entry = next((entry for entry in getattr(vertex, "groups", ()) if entry.group == index), None)
                weights.append(None if entry is None else self.value(entry.weight, path + ".masks." + name))
            masks.append({"name": name, "exists": index is not None, "weights": weights})
        return {"uuid": source_uuid, "object": self.identity(obj), "mesh": self.identity(mesh),
                "coordinates": self.points(mesh.vertices, path + ".coordinates"),
                "edges": [list(edge.vertices) for edge in mesh.edges],
                "polygons": [list(poly.vertices) for poly in mesh.polygons],
                "matrix_world": None if dynamic_transform else self.value(obj.matrix_world, path + ".matrix_world"),
                "referenced_masks": masks,
                "keys": None if keys is None else {
                    "id": self.identity(keys), "use_relative": None if dynamic_metadata else keys.use_relative,
                    "reference_key": keys.reference_key.name if keys.reference_key is not None else None,
                    "key_blocks": key_rows,
                    "custom_properties": None if dynamic_metadata else self.custom(keys, path + ".keys.custom_properties")},
                "object_animation": self.animation(obj, path + ".object_animation"),
                "mesh_animation": self.animation(mesh, path + ".mesh_animation"),
                "key_animation": None if keys is None else self.animation(keys, path + ".key_animation")}


def collect(source, *, objects=None):
    """Inspect registered ``model.source`` objects without changing host state.

    ``objects`` optionally supplies the host object iterable for tests/adapters;
    otherwise all bpy.data.objects are searched to reject duplicate UUID tags.
    The inventory is directly consumable by :mod:`face_mapping`. Evidence is
    deterministic JSON-compatible data; its SHA-256 includes unsupported notices.
    """
    if threading.current_thread() is not threading.main_thread():
        core.fail("context", "Facial inventory must run on Blender's main thread")
    rows = source.get("objects", []) if isinstance(source, dict) else []
    if not rows:
        core.fail("source_missing", "Register source meshes before inspecting facial keys")
    required = {row["uuid"] for row in rows}
    if len(required) != len(rows):
        core.fail("duplicate_id", "Registered source contains duplicate UUIDs")
    for value in required:
        core._uuid(value, "source.uuid")
    if objects is None:
        found = model._uuid_map(required)
    else:
        found = {}
        for obj in objects:
            value = obj.get(model.WORKING_SOURCE_TAG) or obj.get(model.UUID_TAG)
            if value in required:
                if value in found:
                    core.fail("duplicate_id", "Two objects share a registered source UUID", value)
                found[value] = obj
    evidence = _Evidence()
    inventory, expanded, evaluation = {}, [], []
    for source_uuid in sorted(required):
        obj = found.get(source_uuid)
        if obj is None:
            core.fail("source_missing", "Registered facial source is missing", source_uuid)
        if not model._eligible(obj) and not obj.get(model.WORKING_SOURCE_TAG):
            core.fail("source_invalid", "Facial source must be a local registered mesh", source_uuid)
        if obj.mode == "EDIT":
            core.fail("context", "Leave Edit Mode before inspecting facial source", source_uuid)
        keys = obj.data.shape_keys
        inventory[source_uuid] = {"shape_keys": [key.name for key in keys.key_blocks] if keys is not None else []}
        expanded.append(evidence.source(obj, source_uuid))
        evaluation.append({"uuid": source_uuid,
                           "matrix_world": evidence.value(obj.matrix_world, "evaluation.matrix_world"),
                           "eval_time": None if keys is None else evidence.value(keys.eval_time, "evaluation.eval_time"),
                           "key_values": [] if keys is None else [
                               {"name": key.name, "value": evidence.value(key.value, "evaluation.key_values"),
                                "slider_min": evidence.value(key.slider_min, "evaluation.slider_min"),
                                "slider_max": evidence.value(key.slider_max, "evaluation.slider_max"),
                                "mute": key.mute}
                               for key in keys.key_blocks]})
    unsupported = sorted(evidence.unsupported, key=lambda item: (item["path"], item["reason"]))
    result = {"schema_version": SCHEMA_VERSION, "sources": expanded,
              "actions": [evidence.actions[token] for token in sorted(evidence.actions)],
              "unsupported": unsupported}
    result["fingerprint"] = _hash(result)
    evaluated = {"sources": evaluation}
    evaluated["fingerprint"] = _hash(evaluated)
    return {"inventory": inventory, "source_evidence": result, "evaluation": evaluated,
            "unsupported": unsupported}

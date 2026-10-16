"""Read-only mesh inspection and explicit, reversible source registration."""
import copy
import hashlib
import json
import math
import struct
import uuid

from . import core

UUID_TAG = "rig_studio_source_uuid"


def _eligible(obj):
    return obj.type == "MESH" and not obj.library and not obj.data.library and not obj.get(
        "rig_studio_probe") and not obj.get("rig_studio_candidate_id") and not obj.get(
            "rig_studio_weights_id") and not obj.name.startswith("WGT-")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _bytes_for_numbers(values):
    return b"".join(struct.pack("<d", float(value)) for value in values)


def _uuid_map(required):
    """Reject duplicate UUIDs only for identities used by this operation."""
    import bpy
    found = {}
    for obj in bpy.data.objects:
        value = obj.get(UUID_TAG)
        if not isinstance(value, str) or value not in required:
            continue
        core._uuid(value, "object." + obj.name + "." + UUID_TAG)
        if value in found:
            core.fail("duplicate_id", "Two scene objects share source UUID: " +
                      found[value].name + " / " + obj.name, UUID_TAG)
        found[value] = obj
    return found


def _mesh_hashes(obj):
    mesh = obj.data
    if obj.mode == "EDIT":
        core.fail("context", "Leave Edit Mode before inspecting a source mesh", obj.name)
    if not mesh.vertices:
        core.fail("source_invalid", "Body mesh has no vertices", obj.name)
    topology = bytearray(struct.pack("<III", len(mesh.vertices), len(mesh.edges), len(mesh.polygons)))
    for edge in mesh.edges:
        topology.extend(struct.pack("<II", *edge.vertices))
    for polygon in mesh.polygons:
        topology.extend(struct.pack("<I", len(polygon.vertices)))
        for vertex in polygon.vertices:
            topology.extend(struct.pack("<I", vertex))
    positions = bytearray()
    for vertex in mesh.vertices:
        positions.extend(_bytes_for_numbers(vertex.co))
    matrix = _bytes_for_numbers(value for row in obj.matrix_world for value in row)
    return _digest(topology), _digest(positions), _digest(matrix)


def _unit_scale(scene):
    scale = float(scene.unit_settings.scale_length)
    if not math.isfinite(scale) or scale <= 0:
        core.fail("source_invalid", "Scene unit scale must be positive")
    return scale


def _source(objects, roles, uuids, context, up_axis):
    from mathutils import Vector
    scene = context.scene
    scale = _unit_scale(scene)
    body = [obj for obj in objects if roles[obj] == "body"]
    if not body:
        core.fail("source_invalid", "Choose at least one body mesh")
    if up_axis not in ("X", "-X", "Y", "-Y", "Z", "-Z"):
        core.fail("schema", "Invalid up axis", "up_axis")
    anchor = body[0]
    basis = [anchor.matrix_world.to_3x3().col[index].copy() for index in range(3)]
    if any(vector.length <= 1e-12 for vector in basis):
        core.fail("source_invalid", "Body transform is singular", anchor.name)
    if anchor.matrix_world.determinant() < 0:
        core.fail("source_invalid", "Mirrored body transform needs an explicit frame", anchor.name)
    unit_basis = [vector.normalized() for vector in basis]
    if any(abs(unit_basis[i].dot(unit_basis[j])) > 1e-5 for i, j in ((0, 1), (0, 2), (1, 2))):
        core.fail("source_invalid", "Sheared body transform cannot define a character frame", anchor.name)
    inverse_rotation = anchor.matrix_world.to_quaternion().inverted()
    origin = anchor.matrix_world.translation.copy()
    axis_index = "XYZ".index(up_axis[-1])
    sign = -1 if up_axis.startswith("-") else 1
    minimum, maximum = math.inf, -math.inf
    rows = []
    for obj in objects:
        if not _eligible(obj):
            core.fail("source_invalid", "Source must be a local artist mesh, not a Rigify widget/probe", obj.name)
        topology, positions, matrix = _mesh_hashes(obj)
        rows.append({"uuid": uuids[obj], "role": roles[obj], "topology_hash": topology,
                     "positions_hash": positions, "matrix_hash": matrix})
        if roles[obj] == "body":
            for vertex in obj.data.vertices:
                local = inverse_rotation @ ((obj.matrix_world @ vertex.co) - origin)
                coordinate = sign * local[axis_index] * scale
                minimum = min(minimum, coordinate)
                maximum = max(maximum, coordinate)
    if not math.isfinite(minimum) or maximum - minimum <= 1e-9:
        core.fail("source_invalid", "Body has no measurable extent on the up axis")
    source = {"objects": rows, "unit_scale_m": scale, "up_axis": up_axis}
    source["fingerprint"] = _digest(json.dumps(source, sort_keys=True,
                                               separators=(",", ":")).encode("utf-8"))
    return source, {"minimum_m": minimum, "maximum_m": maximum,
                    "measured_m": maximum - minimum}


def inspect(context):
    """Selection report only: no ID allocation, geometry or scene changes."""
    import bpy
    selected = list(context.selected_objects)
    uuids = {obj.get(UUID_TAG) for obj in selected if isinstance(obj.get(UUID_TAG), str)}
    conflicts = {}
    for value in uuids:
        try:
            _uuid_map({value})
        except core.StudioError as exc:
            conflicts[value] = "Duplicate source UUID" if exc.code == "duplicate_id" else str(exc)
    rows = []
    for obj in selected:
        if obj.type != "MESH":
            rows.append({"name": obj.name, "type": obj.type, "eligible": False,
                         "reason": "Only mesh objects can be a model source"})
            continue
        try:
            topology, positions, matrix = _mesh_hashes(obj)
            value = obj.get(UUID_TAG)
            invalid_tag = value is not None and not isinstance(value, str)
            eligible = _eligible(obj) and not invalid_tag and value not in conflicts
            rows.append({"name": obj.name, "type": obj.type, "eligible": eligible,
                         "reason": "Invalid source UUID" if invalid_tag else conflicts[value] if value in conflicts else (
                             None if _eligible(obj) else "Linked mesh or Rigify diagnostic/widget"),
                         "uuid": obj.get(UUID_TAG), "vertex_count": len(obj.data.vertices),
                         "topology_hash": topology, "positions_hash": positions,
                         "matrix_hash": matrix})
        except core.StudioError as exc:
            rows.append({"name": obj.name, "type": obj.type, "eligible": False, "reason": str(exc)})
    return {"selected": rows, "unit_scale_m": _unit_scale(context.scene),
            "registered_object_count": sum(obj.get(UUID_TAG) is not None for obj in bpy.data.objects),
            "note": "Assign body/other roles explicitly; non-body meshes do not affect height"}


def register(command, context, profile):
    """Attach UUIDs only after validation; restore tags if profile write fails."""
    import bpy
    allowed = {"command", "character_id", "expected_revision", "roles", "target_height_m",
               "expected_scene_token"}
    if set(command) - allowed:
        core.fail("schema", "Unknown model.register fields")
    roles_input = command.get("roles")
    if not isinstance(roles_input, list) or not roles_input or len(roles_input) > 256:
        core.fail("schema", "roles must list selected source objects")
    selected = list(context.selected_objects)
    if len(selected) != len(roles_input):
        core.fail("source_invalid", "Select exactly the listed source objects")
    by_name = {obj.name: obj for obj in selected}
    if len(by_name) != len(selected):
        core.fail("source_invalid", "Selection names are ambiguous")
    objects, roles = [], {}
    for item in roles_input:
        core._keys(item, ("name", "role"), "roles")
        obj = by_name.get(item["name"])
        if obj is None or obj in roles:
            core.fail("source_invalid", "Role list must match selected objects exactly")
        if item["role"] not in ("body", "other"):
            core.fail("schema", "Role must be body or other")
        objects.append(obj)
        roles[obj] = item["role"]
    if set(objects) != set(selected):
        core.fail("source_invalid", "Role list must match selected objects exactly")
    uuids = {obj: obj.get(UUID_TAG) or str(uuid.uuid4()) for obj in objects}
    for obj, value in uuids.items():
        core._uuid(value, obj.name + "." + UUID_TAG)
    if len(set(uuids.values())) != len(uuids):
        core.fail("duplicate_id", "Selected source objects share a UUID")
    _uuid_map(set(uuids.values()))
    up_axis = profile["frame"]["up_axis"]
    context.view_layer.update()
    source, height = _source(objects, roles, uuids, context, up_axis)
    target = command.get("target_height_m")
    model = {"version": 1, "source": source, "height": height, "target_height_m": target}
    core._model(model)
    old_tags = {obj: obj.get(UUID_TAG) for obj in objects}
    try:
        for obj in objects:
            if old_tags[obj] is None:
                obj[UUID_TAG] = uuids[obj]
        return model, old_tags
    except Exception:
        rollback_tags(old_tags)
        raise


def rollback_tags(old_tags):
    for obj, value in old_tags.items():
        if value is None:
            if UUID_TAG in obj:
                del obj[UUID_TAG]
        else:
            obj[UUID_TAG] = value


def current_model(profile, context):
    """Rehash actual scene data; fail closed on missing/duplicate/changed source."""
    model = profile["settings"].get("model")
    if model is None:
        core.fail("source_missing", "Register a body model first")
    source = model["source"]
    uuid_map = _uuid_map({item["uuid"] for item in source["objects"]})
    objects, roles, uuids = [], {}, {}
    for item in source["objects"]:
        obj = uuid_map.get(item["uuid"])
        if obj is None or obj.name not in context.scene.objects:
            core.fail("source_missing", "Registered source object is missing from this scene", item["uuid"])
        objects.append(obj)
        roles[obj], uuids[obj] = item["role"], item["uuid"]
    context.view_layer.update()
    fresh_source, height = _source(objects, roles, uuids, context, source["up_axis"])
    if fresh_source["fingerprint"] != source["fingerprint"]:
        core.fail("stale_source", "Source geometry, transform or scene units changed; refresh model explicitly")
    return copy.deepcopy(model)


def refreshed_model(profile, context):
    model = profile["settings"].get("model")
    if model is None:
        core.fail("source_missing", "Register a body model first")
    uuid_map = _uuid_map({item["uuid"] for item in model["source"]["objects"]})
    objects, roles, uuids = [], {}, {}
    for item in model["source"]["objects"]:
        obj = uuid_map.get(item["uuid"])
        if obj is None or obj.name not in context.scene.objects:
            core.fail("source_missing", "Registered source object is missing from this scene", item["uuid"])
        objects.append(obj)
        roles[obj], uuids[obj] = item["role"], item["uuid"]
    context.view_layer.update()
    source, height = _source(objects, roles, uuids, context, model["source"]["up_axis"])
    fresh = {"version": 1, "source": source, "height": height,
             "target_height_m": model["target_height_m"]}
    core._model(fresh)
    return fresh

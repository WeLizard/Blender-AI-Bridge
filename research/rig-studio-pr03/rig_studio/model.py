"""Read-only mesh inspection and explicit, reversible source registration."""
import copy
import hashlib
import json
import math
import struct
import uuid

from . import core

UUID_TAG = "rig_studio_source_uuid"
WORKING_SOURCE_TAG = "rig_studio_working_source_uuid"
WORKING_OWNER_TAG = "rig_studio_working_character_id"


def _eligible(obj):
    return obj.type == "MESH" and not obj.library and not obj.data.library and not obj.get(
        "rig_studio_probe") and not obj.get(WORKING_SOURCE_TAG) and not obj.get("rig_studio_candidate_id") and not obj.get(
            "rig_studio_weights_id") and not obj.name.startswith("WGT-")


def _source_eligible(obj):
    if obj.get(WORKING_SOURCE_TAG):
        return (obj.type == "MESH" and not obj.library and not obj.data.library
                and obj.get(WORKING_OWNER_TAG) is not None)
    return _eligible(obj)


def _dependencies(obj):
    """Reject graphs that cannot be copied without changing evaluated meaning."""
    key = obj.data.shape_keys
    unsupported = (obj.parent is not None or bool(obj.modifiers) or bool(obj.constraints)
                   or obj.animation_data is not None or obj.data.animation_data is not None
                   or obj.rigid_body is not None or obj.rigid_body_constraint is not None)
    if key is not None and key.animation_data is not None:
        unsupported = True
    if unsupported:
        core.fail("working_unsupported", "Working copy currently supports static meshes without "
                  "parents, modifiers, constraints, drivers or animation", obj.name)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _stable_matrix_component(value):
    rounded = round(float(value), 7)
    return 0.0 if rounded == 0.0 else rounded


# Exact RNA fields and built-in attributes which represent presentation state.
# Do not broaden these by prefix: custom attributes and UV state remain evidence.
_OBJECT_TRANSIENT = frozenset({"hide_viewport", "hide_render", "hide_select"})
_MESH_TRANSIENT = frozenset({"total_vert_sel", "total_edge_sel", "total_face_sel"})
_SELECTION_ATTRIBUTES = {".select_vert": ("BOOLEAN", "POINT"),
                         ".select_edge": ("BOOLEAN", "EDGE"),
                         ".select_poly": ("BOOLEAN", "FACE"),
                         ".hide_vert": ("BOOLEAN", "POINT"),
                         ".hide_edge": ("BOOLEAN", "EDGE"),
                         ".hide_poly": ("BOOLEAN", "FACE")}


def _transient_attribute(row):
    return _SELECTION_ATTRIBUTES.get(row.get("name")) == (row.get("type"), row.get("domain"))


def _working_payload(obj, version):
    from . import weights_candidate
    # _object_payload builds a fresh nested payload from the scene on each call.
    payload = weights_candidate._object_payload(obj)
    payload["matrix"] = [_stable_matrix_component(value) for value in payload["matrix"]]
    if version == 1:
        # The historical v2 model / v1 manifest algorithm is immutable.
        for key in tuple(payload["settings"]):
            if key.startswith("hide_"):
                payload["settings"].pop(key, None)
    else:
        for key in _OBJECT_TRANSIENT:
            payload["settings"].pop(key, None)
        mesh = payload["mesh"]
        for key in _MESH_TRANSIENT:
            mesh["settings"].pop(key, None)
        for polygon in mesh["geometry"]["polygons"]:
            for key in ("select", "hide"):
                polygon.pop(key, None)
        mesh["attributes"] = [row for row in mesh["attributes"] if not _transient_attribute(row)]
    return payload


def _working_content_fingerprint(objects, uuids, version=2):
    """Working integrity, independent of explicitly allowed presentation state."""
    from . import weights_candidate
    return weights_candidate._digest({uuids[obj]: _working_payload(obj, version) for obj in objects})


def _restore_transient_fields(target, source, keys):
    for key in keys:
        if key in source:
            target[key] = copy.deepcopy(source[key])
        else:
            target.pop(key, None)


def _legacy_selection_fingerprint(working, originals, uuids):
    """Reconstruct only old selection fields in a Python payload, never scene data.

    The caller must prove canonical source identity/fingerprint first. An exact
    historical SHA match is the only evidence accepted by the migration path.
    """
    from . import weights_candidate
    content = {}
    for obj, original in zip(working, originals):
        if _mesh_hashes(obj, use_basis=True)[0] != _mesh_hashes(original, use_basis=True)[0]:
            return None
        payload, source = _working_payload(obj, 1), _working_payload(original, 1)
        mesh, canonical = payload["mesh"], source["mesh"]
        _restore_transient_fields(mesh["settings"], canonical["settings"], _MESH_TRANSIENT)
        for polygon, saved in zip(mesh["geometry"]["polygons"], canonical["geometry"]["polygons"]):
            _restore_transient_fields(polygon, saved, ("select", "hide"))
        # Preserve every nonselection row and its order. Replace known built-in
        # rows in place; insert a missing source row at its canonical position.
        rows = mesh["attributes"]
        canonical_rows = canonical["attributes"]
        selections = {row["name"]: row for row in canonical_rows if _transient_attribute(row)}
        rows[:] = [copy.deepcopy(selections[row["name"]]) if _transient_attribute(row) and row["name"] in selections else row
                   for row in rows if not _transient_attribute(row) or row["name"] in selections]
        present = {row["name"] for row in rows}
        for index, row in enumerate(canonical_rows):
            if _transient_attribute(row) and row["name"] not in present:
                rows.insert(index, copy.deepcopy(row))
        content[uuids[obj]] = payload
    return weights_candidate._digest(content)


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


def working_uuid_map(required, character_id=None):
    """Resolve owned working copies using the stable original source UUID."""
    import bpy
    found = {}
    for obj in bpy.data.objects:
        value = obj.get(WORKING_SOURCE_TAG)
        if value not in required or (character_id is not None and
                                     obj.get(WORKING_OWNER_TAG) != character_id):
            continue
        if value in found:
            core.fail("duplicate_id", "Two working meshes map to source UUID " + value,
                      WORKING_SOURCE_TAG)
        found[value] = obj
    return found


def authoring_uuid_map(profile, context=None):
    """Return source UUID -> visible working object for authoring operations."""
    registered = current_model(profile, context)
    return _authoring_uuid_map_for_validated_model(profile, registered)


def _authoring_uuid_map_for_validated_model(profile, registered):
    """Resolve objects after current_model validated this synchronous action."""
    if registered.get("version") == 1:
        return _uuid_map({row["uuid"] for row in registered["source"]["objects"]})
    required = {row["uuid"] for row in registered["source"]["objects"]}
    found = working_uuid_map(required, profile["id"])
    if set(found) != required:
        core.fail("working_missing", "A registered working mesh is missing")
    return found


def _mesh_hashes(obj, *, use_basis=False):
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
    # Version 1 stored the evaluated world matrix byte-for-byte. Keep that
    # legacy contract intact; version 2 hashes the authored basis transform,
    # which remains stable when a hidden source is reopened.
    matrix_source = obj.matrix_basis if use_basis else obj.matrix_world
    matrix_values = ((_stable_matrix_component(value) if use_basis else value)
                     for row in matrix_source for value in row)
    matrix = _bytes_for_numbers(matrix_values)
    return _digest(topology), _digest(positions), _digest(matrix)


def _unit_scale(scene):
    scale = float(scene.unit_settings.scale_length)
    if not math.isfinite(scale) or scale <= 0:
        core.fail("source_invalid", "Scene unit scale must be positive")
    return scale


def _source(objects, roles, uuids, context, up_axis, *, use_basis=False, unit_scale=None):
    from mathutils import Vector
    scene = context.scene
    scale = _unit_scale(scene) if unit_scale is None else unit_scale
    body = [obj for obj in objects if roles[obj] == "body"]
    if not body:
        core.fail("source_invalid", "Choose at least one body mesh")
    if up_axis not in ("X", "-X", "Y", "-Y", "Z", "-Z"):
        core.fail("schema", "Invalid up axis", "up_axis")
    anchor = body[0]
    basis_matrix = anchor.matrix_basis if use_basis else anchor.matrix_world
    basis = [basis_matrix.to_3x3().col[index].copy() for index in range(3)]
    if any(vector.length <= 1e-12 for vector in basis):
        core.fail("source_invalid", "Body transform is singular", anchor.name)
    if basis_matrix.determinant() < 0:
        core.fail("source_invalid", "Mirrored body transform needs an explicit frame", anchor.name)
    unit_basis = [vector.normalized() for vector in basis]
    if any(abs(unit_basis[i].dot(unit_basis[j])) > 1e-5 for i, j in ((0, 1), (0, 2), (1, 2))):
        core.fail("source_invalid", "Sheared body transform cannot define a character frame", anchor.name)
    inverse_rotation = basis_matrix.to_quaternion().inverted()
    origin = basis_matrix.translation.copy()
    axis_index = "XYZ".index(up_axis[-1])
    sign = -1 if up_axis.startswith("-") else 1
    minimum, maximum = math.inf, -math.inf
    rows = []
    for obj in objects:
        if not _source_eligible(obj):
            core.fail("source_invalid", "Source must be a local artist mesh, not a Rigify widget/probe", obj.name)
        topology, positions, matrix = _mesh_hashes(obj, use_basis=use_basis)
        rows.append({"uuid": uuids[obj], "role": roles[obj], "topology_hash": topology,
                     "positions_hash": positions, "matrix_hash": matrix})
        if roles[obj] == "body":
            for vertex in obj.data.vertices:
                object_matrix = obj.matrix_basis if use_basis else obj.matrix_world
                local = inverse_rotation @ ((object_matrix @ vertex.co) - origin)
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


def _visibility_snapshot(objects, context):
    return {obj: (bool(obj.hide_viewport), bool(obj.hide_render), bool(obj.hide_get()),
                  bool(obj.hide_select)) for obj in objects}


def _selection_snapshot(context):
    return {"selected": {obj: bool(obj.select_get()) for obj in context.view_layer.objects},
            "active": context.view_layer.objects.active, "view_layer": context.view_layer}


def _restore_visibility(snapshot):
    for obj, (viewport, render, hidden, selectable) in snapshot.items():
        obj.hide_viewport = viewport
        obj.hide_render = render
        obj.hide_set(hidden)
        obj.hide_select = selectable


def _working_pivot(anchor, height, up_axis, unit_m):
    from mathutils import Vector
    axis = "XYZ".index(up_axis[-1])
    sign = -1 if up_axis.startswith("-") else 1
    column = anchor.matrix_basis.to_3x3().col[axis].copy()
    if column.length <= 1e-12:
        core.fail("source_invalid", "Body transform is singular", anchor.name)
    return anchor.matrix_basis.translation.copy() + column.normalized() * (
        sign * height["minimum_m"] / unit_m)


def _remove_working(objects):
    import bpy
    for obj in objects:
        try:
            if bpy.data.objects.get(obj.name) is obj:
                mesh = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                if mesh.users == 0:
                    bpy.data.meshes.remove(mesh)
        except ReferenceError:
            # A transaction can be rolled back again by an outer owner.
            continue


def _build_working(objects, roles, uuids, context, profile, source, source_height, target):
    """Build independent static copies from originals; source objects are untouched."""
    import bpy
    from mathutils import Vector
    for obj in objects:
        _dependencies(obj)
    ratio = target / source_height["measured_m"] if target is not None else 1.0
    if not math.isfinite(ratio) or ratio <= 0:
        core.fail("schema", "Target height must produce a positive finite scale")
    anchor = next(obj for obj in objects if roles[obj] == "body")
    pivot = _working_pivot(anchor, source_height, source["up_axis"], source["unit_scale_m"])
    created = []
    try:
        for original in objects:
            duplicate = original.copy()
            created.append(duplicate)
            duplicate.data = original.data.copy()
            duplicate.name = original.name + " · Working"
            duplicate.data.name = original.data.name + " · Working"
            duplicate[WORKING_SOURCE_TAG] = uuids[original]
            duplicate[WORKING_OWNER_TAG] = profile["id"]
            if UUID_TAG in duplicate:
                del duplicate[UUID_TAG]
            duplicate.hide_viewport = False
            duplicate.hide_render = False
            duplicate.hide_set(False)
            duplicate.hide_select = False
            for collection in original.users_collection:
                collection.objects.link(duplicate)
            if not duplicate.users_collection:
                context.scene.collection.objects.link(duplicate)
            inverse = duplicate.matrix_basis.inverted()

            def transform(point):
                world = duplicate.matrix_basis @ Vector(point)
                return inverse @ (pivot + (world - pivot) * ratio)

            for vertex in duplicate.data.vertices:
                vertex.co = transform(vertex.co)
            keys = duplicate.data.shape_keys
            if keys:
                for block in keys.key_blocks:
                    for point in block.data:
                        point.co = transform(point.co)
            duplicate.data.update()
        context.view_layer.update()
        copy_roles = {obj: roles[next(source_obj for source_obj in objects
                                      if uuids[source_obj] == obj[WORKING_SOURCE_TAG])]
                      for obj in created}
        copy_uuids = {obj: obj[WORKING_SOURCE_TAG] for obj in created}
        working_source, working_height = _source(created, copy_roles, copy_uuids, context,
                                                  source["up_axis"], use_basis=True)
        content_fingerprint = _working_content_fingerprint(created, copy_uuids)
        working_manifest = {"version": 2, "source_fingerprint": source["fingerprint"],
            "working_fingerprint": content_fingerprint, "target_height_m": target,
            "scale_ratio": ratio, "pivot_world": [float(value) for value in pivot],
            "objects": [{"uuid": copy_uuids[obj], "role": copy_roles[obj],
                         "name": obj.name} for obj in created]}
        manifest_digest = _digest(json.dumps(working_manifest, sort_keys=True,
            separators=(",", ":")).encode("utf-8"))
        working_manifest["fingerprint"] = manifest_digest
        result = {"version": 2, "source": source, "source_height": source_height,
                  "height": working_height, "target_height_m": target,
                  "working": working_manifest}
        core._model(result)
        return result, created
    except Exception:
        _remove_working(created)
        raise


def register(command, context, profile):
    """Prepare an isolated working set; caller commits profile before hiding source."""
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
    source, height = _source(objects, roles, uuids, context, up_axis, use_basis=True)
    target = command.get("target_height_m")
    new_model, created = _build_working(objects, roles, uuids, context, profile, source,
                                        height, target)
    old_tags = {obj: obj.get(UUID_TAG) for obj in objects}
    try:
        for obj in objects:
            if old_tags[obj] is None:
                obj[UUID_TAG] = uuids[obj]
        return new_model, {"tags": old_tags, "sources": objects, "working": created,
                           "visibility": _visibility_snapshot(objects, context),
                           "selection": _selection_snapshot(context),
                           "old_working": []}
    except Exception:
        rollback_registration({"tags": old_tags, "working": created})
        raise


def rollback_tags(old_tags):
    for obj, value in old_tags.items():
        if value is None:
            if UUID_TAG in obj:
                del obj[UUID_TAG]
        else:
            obj[UUID_TAG] = value


def commit_registration(transaction):
    """Hide canonical originals only after profile persistence has succeeded."""
    if transaction.get("reused"):
        return
    for obj in transaction["sources"]:
        obj.hide_set(True)
        obj.hide_viewport = True
        obj.hide_render = True
    if any(not obj.hide_get() or not obj.hide_viewport or not obj.hide_render for obj in transaction["sources"]):
        core.fail("working_commit", "Could not hide every canonical source mesh")
    for obj in transaction.get("old_working", []):
        obj.hide_set(True)
        obj.hide_viewport = True
        obj.hide_render = True
        transaction.setdefault("retired_owners", {})[obj] = obj.get(WORKING_OWNER_TAG)
        if WORKING_OWNER_TAG in obj:
            del obj[WORKING_OWNER_TAG]


def finalize_registration(transaction):
    if transaction and not transaction.get("reused"):
        _remove_working(transaction.get("old_working", []))


def rollback_registration(transaction):
    if not transaction or transaction.get("rolled_back"):
        return
    _restore_visibility(transaction.get("visibility", {}))
    for obj, owner in transaction.get("retired_owners", {}).items():
        obj[WORKING_OWNER_TAG] = owner
    rollback_tags(transaction.get("tags", {}))
    _remove_working(transaction.get("working", []))
    selection = transaction.get("selection")
    if selection:
        for obj, selected in selection["selected"].items():
            try:
                obj.select_set(selected)
            except (ReferenceError, RuntimeError):
                pass
        try:
            selection["view_layer"].objects.active = selection["active"]
        except (ReferenceError, RuntimeError):
            pass

    transaction["rolled_back"] = True


def _validated_working_objects(model, profile, context, objects, roles, uuids,
                               *, canonical_verified=False):
    """Verify the stored working-copy fingerprint before replacing or scaling it."""
    import bpy
    required = set(uuids.values())
    working = working_uuid_map(required, profile["id"])
    if set(working) != required:
        core.fail("working_missing", "A registered working mesh is missing")
    managed = [obj for obj in bpy.data.objects if obj.get(WORKING_OWNER_TAG) == profile["id"]]
    if len(managed) != len(required) or set(managed) != set(working.values()):
        core.fail("working_duplicate", "Unexpected working meshes are bound to this character; inspect before refresh")
    working_objects = [working[row["uuid"]] for row in model["source"]["objects"]]
    working_roles = {obj: roles[objects[index]] for index, obj in enumerate(working_objects)}
    working_uuids = {obj: row["uuid"] for obj, row in zip(working_objects, model["source"]["objects"])}
    _, working_height = _source(working_objects, working_roles, working_uuids,
                                context, model["source"]["up_axis"], use_basis=True,
                                unit_scale=model["source"].get("unit_scale_m"))
    version = model["working"].get("version", 1)
    content_fingerprint = _working_content_fingerprint(working_objects, working_uuids, version)
    expected = model["working"]["working_fingerprint"]
    if content_fingerprint != expected and version == 1 and canonical_verified:
        content_fingerprint = _legacy_selection_fingerprint(working_objects, objects, working_uuids)
    if (content_fingerprint != expected or
            model["working"]["source_fingerprint"] != model["source"]["fingerprint"] or
            not math.isclose(model["height"]["measured_m"], working_height["measured_m"],
                             rel_tol=1e-8, abs_tol=1e-8)):
        core.fail("stale_working", "Working mesh changed; its edits are preserved. Restore its saved state before retrying.")
    return working_objects, working_height


def _guard_legacy_guides(profile, model):
    if model.get("version") == 1 and _has_guides(profile):
        core.fail("legacy_guides", "Legacy landmarks or regions require migration before replacing the model")


def _has_guides(profile):
    return bool(profile.get("landmarks") or profile.get("regions") or
                "landmark_space" in profile["settings"])


def set_height(command, context, profile):
    """Prepare replacement copies at a new target height, always from originals."""
    allowed = {"command", "character_id", "expected_revision", "expected_scene_token",
               "target_height_m"}
    if set(command) - allowed:
        core.fail("schema", "Unknown model.set_height fields")
    _guard_legacy_guides(profile, profile["settings"].get("model", {}))
    old = current_model(profile, context)
    target = command.get("target_height_m")
    if target is not None and (type(target) not in (int, float) or not math.isfinite(target) or target <= 0):
        core.fail("schema", "Target height must be positive meters or null")
    target = float(target) if target is not None else None
    if old.get("version") == 1:
        # Legacy points use the source's world transform; a v2 working copy uses
        # its authored basis. Do not silently reinterpret existing guides.
        migrated = copy.deepcopy(profile)
        migrated["settings"]["model"]["target_height_m"] = target
        return refreshed_model(migrated, context)
    sources = _uuid_map({row["uuid"] for row in old["source"]["objects"]})
    objects, roles, uuids = [], {}, {}
    for row in old["source"]["objects"]:
        obj = sources.get(row["uuid"])
        if obj is None:
            core.fail("source_missing", "Registered original source is missing", row["uuid"])
        objects.append(obj)
        roles[obj], uuids[obj] = row["role"], row["uuid"]
    context.view_layer.update()
    source, source_height = _source(objects, roles, uuids, context,
                                    old["source"]["up_axis"], use_basis=True)
    if source["fingerprint"] != old["source"]["fingerprint"]:
        core.fail("stale_source", "Canonical source changed; refresh model explicitly")
    working, old_working = working_uuid_map(set(uuids.values()), profile["id"]), []
    if set(working) != set(uuids.values()):
        core.fail("working_missing", "Registered working mesh is missing")
    old_working = list(working.values())
    visibility = _visibility_snapshot(objects + old_working, context)
    if target == old["target_height_m"]:
        measured = current_model(profile, context)
        return measured, {"tags": {}, "sources": objects, "working": [],
                          "visibility": visibility,
                          "selection": _selection_snapshot(context),
                          "old_working": old_working, "reused": True}
    old_ratio = old["working"]["scale_ratio"]
    new_ratio = target / source_height["measured_m"] if target is not None else 1.0
    relative = new_ratio / old_ratio
    if not math.isclose(relative, 1.0, rel_tol=1e-12, abs_tol=1e-12):
        from mathutils import Vector
        from . import landmarks
        anchor = next(obj for obj in objects if roles[obj] == "body")
        pivot = _working_pivot(anchor, source_height, source["up_axis"], source["unit_scale_m"])
        inverse = anchor.matrix_basis.inverted()

        def scaled_local(point):
            world = anchor.matrix_basis @ Vector(point)
            return list(inverse @ (pivot + (world - pivot) * relative))

        def scaled_world(point):
            world = Vector(point)
            return list(pivot + (world - pivot) * relative)

        landmarks_patch = copy.deepcopy(profile["landmarks"])
        for key, row in landmarks.points(profile).items():
            updated = copy.deepcopy(row)
            updated["position"] = scaled_local(row["position"])
            landmarks_patch[key] = updated
        regions_patch = copy.deepcopy(profile["regions"])
        for row in regions_patch.values():
            if row.get("type") == "ring_guide":
                if isinstance(row.get("axis_origin"), list):
                    row["axis_origin"] = scaled_world(row["axis_origin"])
                if isinstance(row.get("boundaries"), list):
                    row["boundaries"] = [scaled_world(point) for point in row["boundaries"]]
        extra_patch = {"landmarks": landmarks_patch, "regions": regions_patch}
    else:
        extra_patch = {}
    new_model, created = _build_working(objects, roles, uuids, context, profile, source,
                                        source_height, target)
    return new_model, {"tags": {}, "sources": objects, "working": created,
                       "visibility": visibility,
                       "selection": _selection_snapshot(context),
                       "old_working": old_working, "profile_patch": extra_patch}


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
        if model.get("version") == 2:
            _dependencies(obj)
        objects.append(obj)
        roles[obj], uuids[obj] = item["role"], item["uuid"]
    context.view_layer.update()
    use_basis = model.get("version") == 2
    fresh_source, height = _source(objects, roles, uuids, context, source["up_axis"],
                                   use_basis=use_basis)
    if fresh_source["fingerprint"] != source["fingerprint"]:
        core.fail("stale_source", "Source geometry, transform or scene units changed; refresh model explicitly")
    if model.get("version") == 1:
        return copy.deepcopy(model)
    if model.get("version") != 2:
        core.fail("schema", "Unsupported model working contract")
    working_objects, working_height = _validated_working_objects(
        model, profile, context, objects, roles, uuids, canonical_verified=True)
    fresh = copy.deepcopy(model)
    fresh["source_height"] = height
    fresh["height"] = working_height
    return fresh


def refreshed_model(profile, context):
    model = profile["settings"].get("model")
    if model is None:
        core.fail("source_missing", "Register a body model first")
    _guard_legacy_guides(profile, model)
    if (model.get("version") == 2 and _has_guides(profile) and
            _unit_scale(context.scene) != model["source"]["unit_scale_m"]):
        core.fail("landmark_space", "Scene units changed; migrate guides explicitly before refreshing the model")
    uuid_map = _uuid_map({item["uuid"] for item in model["source"]["objects"]})
    objects, roles, uuids = [], {}, {}
    for item in model["source"]["objects"]:
        obj = uuid_map.get(item["uuid"])
        if obj is None or obj.name not in context.scene.objects:
            core.fail("source_missing", "Registered source object is missing from this scene", item["uuid"])
        _dependencies(obj)
        objects.append(obj)
        roles[obj], uuids[obj] = item["role"], item["uuid"]
    context.view_layer.update()
    # Refresh replaces the existing registration with a new version 2 working
    # model, so compute the replacement using its stable authored transform.
    source, height = _source(objects, roles, uuids, context,
                             model["source"]["up_axis"], use_basis=True)
    if model.get("version") == 1:
        import bpy
        if any(obj.get(WORKING_OWNER_TAG) == profile["id"] for obj in bpy.data.objects):
            core.fail("working_duplicate", "Legacy model already has working meshes; inspect before migration")
        target = model["target_height_m"]
        fresh, created = _build_working(objects, roles, uuids, context, profile, source,
                                        height, target)
        return fresh, {"tags": {}, "sources": objects, "working": created,
                       "visibility": _visibility_snapshot(objects, context),
                       "selection": _selection_snapshot(context), "old_working": []}
    target = model.get("target_height_m")
    old_working = list(working_uuid_map(set(uuids.values()), profile["id"]).values())
    saved_source, _ = _source(objects, roles, uuids, context,
                              model["source"]["up_axis"], use_basis=True,
                              unit_scale=model["source"].get("unit_scale_m"))
    _validated_working_objects(model, profile, context, objects, roles, uuids,
        canonical_verified=saved_source["fingerprint"] == model["source"]["fingerprint"])
    visibility = _visibility_snapshot(objects + old_working, context)
    fresh, created = _build_working(objects, roles, uuids, context, profile, source,
                                    height, target)
    return fresh, {"tags": {}, "sources": objects, "working": created,
                   "visibility": visibility,
                   "selection": _selection_snapshot(context),
                   "old_working": old_working}

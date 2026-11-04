"""Read explicit registered body regions without evaluating or editing the scene."""
import copy
import math
import uuid

from . import core, landmarks, model

MAX_SELECTED_POLYGONS = 4096
MAX_SELECTED_TRIANGLES = 200_000
MAX_SELECTED_VERTICES = 200_000


def validate_command(command):
    if command.get("command") == "region.preview_ring":
        fields = {"command", "character_id", "expected_revision", "expected_scene_token",
                  "expected_source_fingerprint", "selection"}
        core._keys(command, fields, "command")
        fingerprint = command["expected_source_fingerprint"]
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
            core.fail("schema", "Expected SHA-256 source fingerprint", "expected_source_fingerprint")
        selection = command["selection"]
        core._keys(selection, {"object_uuid", "polygon_indices"}, "selection")
        core._uuid(selection["object_uuid"], "selection.object_uuid")
        indices = selection["polygon_indices"]
        if not isinstance(indices, list) or not 1 <= len(indices) <= MAX_SELECTED_POLYGONS or any(type(i) is not int or i < 0 for i in indices) or len(set(indices)) != len(indices):
            core.fail("schema", "List 1–4096 unique polygon indices", "selection.polygon_indices")
        return
    if command.get("command") == "region.accept_ring":
        fields = {"command", "character_id", "expected_revision", "expected_scene_token",
                  "expected_source_fingerprint", "selection", "expected_preview"}
        core._keys(command, fields, "command")
        preview = {key: value for key, value in command.items() if key != "expected_preview"}
        preview["command"] = "region.preview_ring"
        validate_command(preview)
        core._object(command["expected_preview"], "expected_preview")
        core._keys(command["expected_preview"], {"axis_origin", "axis_direction", "boundary_centers"}, "expected_preview")
        core._vector(command["expected_preview"]["axis_origin"], "expected_preview.axis_origin")
        core._vector(command["expected_preview"]["axis_direction"], "expected_preview.axis_direction")
        centers = command["expected_preview"]["boundary_centers"]
        if not isinstance(centers, list) or len(centers) != 2:
            core.fail("schema", "Expected two boundary centers", "expected_preview.boundary_centers")
        for center in centers:
            core._vector(center, "expected_preview.boundary_centers")
        return
    fields = {"command", "character_id", "expected_revision", "expected_scene_token",
        "expected_source_fingerprint", "role", "selection", "method", "query"}
    if command.get("command") == "landmark.accept_geometry":
        fields.add("expected_world_position")
        if "name" in command:
            fields.add("name")
            core._name(command["name"], "name")
        core._vector(command.get("expected_world_position"), "expected_world_position")
    core._keys(command, fields, "command")
    role = command["role"]
    if not isinstance(role, str) or role not in landmarks.ROLES:
        core.fail("schema", "Unsupported humanoid landmark role", "role")
    fingerprint = command["expected_source_fingerprint"]
    if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(
            char not in "0123456789abcdef" for char in fingerprint):
        core.fail("schema", "Expected SHA-256 source fingerprint", "expected_source_fingerprint")
    selection = command["selection"]
    core._keys(selection, {"object_uuid", "polygon_indices"}, "selection")
    core._uuid(selection["object_uuid"], "selection.object_uuid")
    indices = selection["polygon_indices"]
    if not isinstance(indices, list) or not 1 <= len(indices) <= MAX_SELECTED_POLYGONS or any(
            type(index) is not int or index < 0 for index in indices):
        core.fail("schema", "List 1–4096 explicit non-negative polygon indices", "selection.polygon_indices")
    if len(set(indices)) != len(indices):
        core.fail("schema", "Selected polygon indices must be unique", "selection.polygon_indices")
    method = command["method"]
    if not isinstance(method, str) or method not in {"ray_midpoint", "section_centroid"}:
        core.fail("schema", "Unsupported geometry suggestion method", "method")
    query_fields = ("start_world", "end_world") if method == "ray_midpoint" else (
        "origin_world", "normal_world")
    core._keys(command["query"], query_fields, "query")
    for field in query_fields:
        core._vector(command["query"][field], "query." + field)


def _unsupported(result, reason, **diagnostics):
    result.update(status="unsupported", reason=reason, diagnostics=diagnostics)
    return result, None


def suggest(profile, command, context):
    validate_command(command)
    result, _tolerance = _sample(profile, command, context)
    if result["status"] == "suggested":
        accept = copy.deepcopy(command)
        accept.update(command="landmark.accept_geometry",
                      expected_world_position=list(result["world_position"]))
        result["accept_command"] = accept
    return result


def preview_ring(profile, command, context):
    """Read-only annular face-patch inspection using registered-source guards."""
    validate_command(command)
    # Rehash the live registered scene here as well as at adapter preflight so
    # direct callers cannot preview against an outdated profile snapshot.
    model.current_model(profile, context)
    source = profile["settings"]["model"]["source"]
    if command["expected_source_fingerprint"] != source["fingerprint"]:
        core.fail("stale_source", "Read the current model source fingerprint before previewing")
    oid = command["selection"]["object_uuid"]
    registered = next((r for r in source["objects"] if r["uuid"] == oid and r["role"] == "body"), None)
    obj = model.authoring_uuid_map(profile, context).get(oid)
    if registered is None or obj is None or obj.name not in context.scene.objects:
        core.fail("source_invalid", "Select one registered body source")
    if obj.type != "MESH" or obj.mode != "OBJECT":
        core.fail("context", "Ring preview requires a body mesh in Object Mode")
    if any(m.show_viewport for m in obj.modifiers) or getattr(obj.data, "shape_keys", None) is not None:
        return {"status": "unsupported", "reason": "modified_or_shape_key_mesh", "saved": False}
    ids = command["selection"]["polygon_indices"]
    if any(i >= len(obj.data.polygons) for i in ids): core.fail("schema", "Polygon index outside base mesh")
    polygons = [list(obj.data.polygons[i].vertices) for i in ids]
    used = sorted({v for p in polygons for v in p})
    compact = {v: i for i, v in enumerate(used)}
    vertices = [list(obj.matrix_world @ obj.data.vertices[i].co) for i in used]
    from . import geometry_suggestion
    result = geometry_suggestion.ring_guide(vertices, [[compact[v] for v in p] for p in polygons])
    result.update(saved=False, source_fingerprint=source["fingerprint"], object_uuid=oid,
                  selected_polygon_indices=list(ids))
    if result.get("status") == "suggested":
        result["accept_command"] = {"command": "region.accept_ring", "character_id": profile["id"],
            "expected_revision": command["expected_revision"], "expected_scene_token": command["expected_scene_token"],
            "expected_source_fingerprint": source["fingerprint"], "selection": copy.deepcopy(command["selection"]),
            "expected_preview": {k: result[k] for k in ("axis_origin", "axis_direction", "boundary_centers")}}
    return result


def accept_ring(profile, command, context):
    preview_command = {key: value for key, value in command.items() if key != "expected_preview"}
    preview_command["command"] = "region.preview_ring"
    result = preview_ring(profile, preview_command, context)
    actual = {k: result.get(k) for k in ("axis_origin", "axis_direction", "boundary_centers")}
    if result.get("status") != "suggested" or actual != command["expected_preview"]:
        core.fail("stale_geometry_suggestion", "Ring geometry changed; preview it again")
    record_id = str(uuid.uuid4())
    regions = copy.deepcopy(profile["regions"])
    regions[record_id] = {"id": record_id, "type": "ring_guide", "version": 1,
        "source": {"object_uuid": command["selection"]["object_uuid"],
                   "fingerprint": profile["settings"]["model"]["source"]["fingerprint"]},
        "polygon_indices": list(command["selection"]["polygon_indices"]),
        "boundaries": result["boundary_centers"], "axis_origin": result["axis_origin"],
        "axis_direction": result["axis_direction"], "provenance": "selected_annular_patch_centroid_axis",
        "anatomical_validity": "unverified"}
    return {"command": "profile.update", "character_id": profile["id"],
        "expected_revision": profile["revision"],
        "patch": {"regions": regions}}


def accept(profile, command, context):
    """Recompute visible source evidence before preparing a single normal write."""
    validate_command(command)
    result, tolerance = _sample(profile, command, context)
    if result["status"] != "suggested":
        core.fail("geometry_unsupported", "Geometry suggestion is no longer supported: " + result["reason"])
    if math.dist(command["expected_world_position"], result["world_position"]) > tolerance:
        core.fail("stale_geometry_suggestion", "Geometry suggestion changed; preview it again")
    mutation = landmarks.suggestion_accept_command(profile, command, result["world_position"])
    if mutation["command"] == "landmark.add" and "name" in command:
        mutation["name"] = command["name"]
    return mutation


def _sample(profile, command, context):
    """Preflight is performed by adapter; this collector never calls evaluated_get."""
    source = profile["settings"]["model"]["source"]
    if command["expected_source_fingerprint"] != source["fingerprint"]:
        core.fail("stale_source", "Read the current model source fingerprint before suggesting")
    landmarks.suggestion_target(profile, command["role"])
    selection = command["selection"]
    object_uuid = selection["object_uuid"]
    registered = next((row for row in source["objects"] if row["uuid"] == object_uuid), None)
    if registered is None or registered["role"] != "body":
        core.fail("source_invalid", "Select one registered body source", "selection.object_uuid")
    obj = model.authoring_uuid_map(profile, context).get(object_uuid)
    if obj is None or obj.name not in context.scene.objects:
        core.fail("source_missing", "Selected source is missing from this scene", object_uuid)
    if obj.type != "MESH" or obj.mode != "OBJECT":
        core.fail("context", "Geometry suggestions require a body mesh in Object Mode")
    mesh = obj.data
    indices = selection["polygon_indices"]
    if any(index >= len(mesh.polygons) for index in indices):
        core.fail("schema", "Selected polygon index is outside the base mesh", "selection.polygon_indices")
    result = {"saved": False, "anatomical_validity": "unverified", "role": command["role"],
        "source_fingerprint": source["fingerprint"], "source": {
            "kind": "base_mesh_geometry", "object_uuid": object_uuid,
            "polygon_indices": list(indices), "method": command["method"],
            "query": copy.deepcopy(command["query"])}}
    # A point computed from invisible base geometry would mislead the author.
    if any(modifier.show_viewport for modifier in obj.modifiers):
        return _unsupported(result, "enabled_modifiers", geometry="base_mesh_only")
    keys = mesh.shape_keys
    if getattr(obj, "show_only_shape_key", False):
        return _unsupported(result, "show_only_shape_key", geometry="base_mesh_only")
    if keys is not None:
        if not keys.use_relative:
            return _unsupported(result, "absolute_shape_keys", geometry="base_mesh_only")
        if any(key != keys.reference_key and key.value != 0 for key in keys.key_blocks):
            return _unsupported(result, "active_shape_keys", geometry="base_mesh_only")
    # This is the same coordinate array hashed by model.current_model. Reading
    # reference_key.data independently could silently disagree with that contract.
    coordinates = mesh.vertices
    selected = set(indices)
    estimated_triangles = sum(max(0, len(mesh.polygons[index].vertices) - 2) for index in indices)
    if estimated_triangles > MAX_SELECTED_TRIANGLES:
        return _unsupported(result, "selected_triangle_limit", limit=MAX_SELECTED_TRIANGLES)
    mesh.calc_loop_triangles()
    triangles = []
    for triangle in mesh.loop_triangles:
        if triangle.polygon_index in selected:
            if len(triangles) == MAX_SELECTED_TRIANGLES:
                return _unsupported(result, "selected_triangle_limit", limit=MAX_SELECTED_TRIANGLES)
            triangles.append(list(triangle.vertices))
    vertex_indices = sorted({index for triangle in triangles for index in triangle})
    if len(vertex_indices) > MAX_SELECTED_VERTICES:
        return _unsupported(result, "selected_vertex_limit", limit=MAX_SELECTED_VERTICES)
    compact = {index: position for position, index in enumerate(vertex_indices)}
    vertices = [list(obj.matrix_world @ coordinates[index].co) for index in vertex_indices]
    triangles = [[compact[index] for index in triangle] for triangle in triangles]
    from . import geometry_suggestion
    try:
        sampled = geometry_suggestion.suggest(vertices, triangles, command["method"], command["query"])
    except ValueError as exc:
        core.fail("schema", str(exc), "query")
    result.update(status=sampled["status"], diagnostics=copy.deepcopy(sampled["diagnostics"]))
    if sampled["status"] == "suggested":
        world = sampled["world_position"]
        core._vector(world, "world_position")
        result["world_position"] = list(world)
    elif sampled["status"] == "unsupported":
        result["reason"] = sampled["reason"]
    else:
        core.fail("source_invalid", "Geometry suggestion returned an invalid status")
    extent = max(max(vertex[axis] for vertex in vertices) -
                 min(vertex[axis] for vertex in vertices) for axis in range(3)) if vertices else 0
    # Match in source-sized world units. World-coordinate relative tolerances
    # would accept visibly different points far away from the scene origin.
    return result, extent * 1e-7

"""RS4 body-only skin candidates. Copies are disposable; artist inputs are read-only."""
import hashlib
import json
import math
import uuid

from . import core, model, rigify_candidate

VERSION = "body_auto_v1"
OWNER = "rig_studio_weights_id"
RESOURCE = "rig_studio_weights_resource_uuid"
MANIFEST = "rig_studio_weights_manifest"
GROUPS = ("objects", "meshes", "shape_keys", "collections")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                    separators=(",", ":")).encode()).hexdigest()


def _fingerprints(dependencies, profile_revision):
    dependency = _digest({"dependency_schema": 2, "dependencies": dependencies})
    request = _digest({"dependency_fingerprint": dependency, "profile_revision": profile_revision})
    return dependency, request


def validate_domains(sources, domains):
    if not isinstance(domains, list) or not domains or len(domains) > 256:
        core.fail("weights_domain", "Explicit whole-object body domains are required")
    expected = {row["uuid"] for row in sources if row["role"] == "body"}
    found = set()
    for row in domains:
        core._keys(row, {"source_uuid", "domain", "scope"}, "domains")
        if (row["domain"] != "body" or row["scope"] != "OBJECT"
                or not isinstance(row["source_uuid"], str)
                or row["source_uuid"] not in expected or row["source_uuid"] in found):
            core.fail("weights_domain", "Domains must assign each registered body source once")
        found.add(row["source_uuid"])
    if found != expected:
        core.fail("weights_domain", "Assign every registered body source explicitly")
    return sorted((dict(row) for row in domains), key=lambda row: row["source_uuid"])


def _top_k(value):
    if type(value) is not int or not 1 <= value <= 8:
        core.fail("schema", "top_k must be an integer from 1 to 8", "top_k")


def analyze_rows(rows, bone_count, *, normalized=False, top_k=None):
    if not rows or bone_count < 1:
        core.fail("weights_numeric", "No vertices or deform bones")
    sums, maximum = [], 0
    for index, row in enumerate(rows):
        seen, total, influences = set(), 0.0, 0
        for bone, value in row:
            if (type(bone) is not int or not 0 <= bone < bone_count or bone in seen
                    or type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                core.fail("weights_numeric", "Invalid or duplicate deform influence", str(index))
            seen.add(bone)
            total += value
            influences += value > 0
        if not math.isfinite(total) or total <= 0:
            core.fail("weights_numeric", "Vertex has no positive finite deform weights", str(index))
        if normalized and (abs(total - 1) > 1e-5 or influences > top_k):
            core.fail("weights_numeric", "Final deform weights fail normalization/top-K", str(index))
        sums.append(total)
        maximum = max(maximum, influences)
    return {"passed": True, "vertices": len(rows), "weighted_vertices": len(rows),
            "unweighted_vertices": 0, "invalid_values": 0, "max_influences": maximum,
            "min_sum": min(sums), "max_sum": max(sums),
            "normalized": normalized}


def normalize_rows(rows, bone_count, top_k):
    """Stable ties follow deform-bone order; nondeform groups are outside this function."""
    _top_k(top_k)
    raw = analyze_rows(rows, bone_count)
    result = []
    removed_mass, removed_fractions, max_delta = [], [], 0.0
    pruned, changed = 0, 0
    for row in rows:
        retained = sorted(((bone, value) for bone, value in row if value > 0),
                          key=lambda pair: (-pair[1], pair[0]))[:top_k]
        total = sum(value for _, value in retained)
        cleaned = sorted((bone, value / total) for bone, value in retained)
        result.append(cleaned)
        original = dict(row)
        final = dict(cleaned)
        removed = sum(value for bone, value in row if bone not in final)
        removed_mass.append(removed)
        removed_fractions.append(removed / sum(original.values()))
        pruned += removed > 0
        delta = max(abs(original.get(bone, 0) - final.get(bone, 0))
                    for bone in set(original) | set(final))
        changed += delta > 1e-7
        max_delta = max(max_delta, delta)
    qa = analyze_rows(result, bone_count, normalized=True, top_k=top_k)
    qa["cleanup"] = {"changed_vertices": changed, "pruned_vertices": pruned,
                     "removed_weight_mass": sum(removed_mass),
                     "max_removed_mass_per_vertex": max(removed_mass),
                     "max_removed_fraction": max(removed_fractions),
                     "max_influence_delta": max_delta}
    return result, raw, qa


def _ref(value):
    if value is None:
        return None
    return {"name": value.name_full, "library": value.library.filepath if value.library else None}


def _plain(value):
    if hasattr(value, "to_dict"):
        return {key: _plain(child) for key, child in value.to_dict().items()}
    if hasattr(value, "to_list"):
        return [_plain(child) for child in value.to_list()]
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "name_full"):
        return _ref(value)
    return str(value)


def _props(item):
    return {key: _plain(item[key]) for key in item.keys()
            if key not in {OWNER, RESOURCE, MANIFEST}}


def _rna(item):
    """Scalar/array RNA state and identity of pointers, without recursive ID graphs."""
    result = {}
    for prop in item.bl_rna.properties:
        key = prop.identifier
        if key in {"rna_type", "users", "use_fake_user", "is_updated", "is_updated_data",
                   "is_updated_transform", "is_evaluated", "original", "session_uid",
                   "is_runtime_data"} or prop.type == "COLLECTION":
            continue
        value = getattr(item, key)
        if prop.type == "POINTER":
            if value is not None and hasattr(value, "name_full"):
                result[key] = _ref(value)
            elif value is not None and hasattr(value, "name"):
                result[key] = {"name": value.name, "type": value.bl_rna.identifier}
        elif getattr(prop, "is_array", False):
            def array(current):
                return [v if isinstance(v, (str, int, float, bool)) else array(v)
                        for v in current]
            result[key] = array(value)
        elif prop.type == "ENUM" and isinstance(value, set):
            result[key] = sorted(value)
        elif isinstance(value, (str, int, float, bool)):
            result[key] = value
    return result


def _curve(curve):
    return {"settings": _rna(curve),
            "points": [_rna(point) for point in curve.keyframe_points],
            "samples": [_rna(point) for point in curve.sampled_points],
            "modifiers": [{"settings": _rna(modifier),
                           "control_points": [_rna(point) for point in getattr(modifier, "control_points", [])]}
                          for modifier in curve.modifiers]}


def _action(action):
    if action is None:
        return None
    return {"id": _ref(action), "props": _props(action),
            "slots": [_rna(slot) for slot in action.slots],
            "layers": [{"settings": _rna(layer), "strips": [
                {"settings": _rna(strip), "bags": [
                    {"settings": _rna(bag), "curves": [_curve(fc) for fc in bag.fcurves]}
                    for bag in getattr(strip, "channelbags", [])]}
                for strip in layer.strips]} for layer in action.layers]}


def _animation(item):
    data = item.animation_data
    if data is None:
        return None
    return {"settings": _rna(data), "action": _action(data.action),
            "tracks": [{"settings": _rna(track), "strips": [
                {"settings": _rna(strip), "action": _action(strip.action)}
                for strip in track.strips]} for track in data.nla_tracks]}


def _key_payload(key):
    if key is None:
        return None
    return {"settings": _rna(key), "props": _props(key), "animation": _animation(key),
            "blocks": [{"settings": _rna(block), "coordinates": [list(p.co) for p in block.data]}
                       for block in key.key_blocks]}


def _mesh_payload(mesh):
    return {"settings": _rna(mesh), "geometry": {"vertices": [list(v.co) for v in mesh.vertices],
                         "edges": [list(e.vertices) for e in mesh.edges],
                         "polygons": [_rna(p) for p in mesh.polygons]},
            "props": _props(mesh), "animation": _animation(mesh),
            "attributes": [{"name": attr.name, "type": attr.data_type, "domain": attr.domain,
                            "data": [_rna(row) for row in attr.data]}
                           for attr in mesh.attributes],
            "uv": [{"settings": _rna(uv), "data": [_rna(row) for row in uv.uv]}
                   for uv in mesh.uv_layers],
            "keys": _key_payload(mesh.shape_keys),
            "materials": [_ref(mat) for mat in mesh.materials]}


def _object_payload(obj):
    return {"settings": _rna(obj), "props": _props(obj),
            "matrix": [float(value) for row in obj.matrix_world for value in row],
            "parent_inverse": [float(v) for row in obj.matrix_parent_inverse for v in row],
            "groups": [{"name": group.name, "lock": group.lock_weight} for group in obj.vertex_groups],
            "weights": [[(g.group, g.weight) for g in v.groups] for v in obj.data.vertices],
            "modifiers": [_rna(mod) for mod in obj.modifiers],
            "constraints": [_rna(c) for c in obj.constraints],
            "materials": [{"link": slot.link, "material": _ref(slot.material)}
                          for slot in obj.material_slots], "animation": _animation(obj),
            "mesh": _mesh_payload(obj.data)}


def _source_guard(obj, rig):
    registered_working = bool(obj.get(model.WORKING_SOURCE_TAG))
    if ((not registered_working and not model._eligible(obj)) or obj.mode != "OBJECT" or obj.parent or obj.constraints
            or obj.modifiers or obj.animation_data or obj.data.animation_data
            or obj.rigid_body or obj.rigid_body_constraint):
        core.fail("weights_unsupported", "Body v1 requires a local unparented Object Mode mesh "
                  "without modifiers, constraints or Object/Mesh animation", obj.name)
    key = obj.data.shape_keys
    if key and (key.library or (key.animation_data and (
            key.animation_data.drivers or key.animation_data.nla_tracks))):
        core.fail("weights_unsupported", "Shape-key drivers, NLA or linked Key data are unsupported", obj.name)
    deform = {bone.name for bone in rig.data.bones if bone.use_deform}
    if deform & set(obj.vertex_groups.keys()):
        core.fail("weights_unsupported", "Existing deform-bone groups need an explicit rebind policy", obj.name)
    if obj.hide_get() or obj.hide_viewport or obj.hide_select:
        core.fail("weights_unsupported", "Body sources must be visible and selectable", obj.name)


def preview(context, profile, fit, domains, top_k=4):
    import bpy
    _top_k(top_k)
    model.current_model(profile, context)
    domains = validate_domains(profile["settings"]["model"]["source"]["objects"], domains)
    existing = rigify_candidate._existing(context, fit)
    if existing is None:
        core.fail("weights_rig", "Create an unweighted Rigify candidate first")
    rig = bpy.data.objects.get(existing["rig"])
    if rig is None or rig.name not in context.view_layer.objects or rig.hide_get() or rig.hide_select:
        core.fail("weights_rig", "Generated rig must be visible/selectable in this scene view layer")
    sources = model.authoring_uuid_map(profile, context)
    sources = {key: sources[key] for key in {row["source_uuid"] for row in domains}}
    for row in domains:
        obj = sources[row["source_uuid"]]
        _source_guard(obj, rig)
        if obj.name not in context.view_layer.objects:
            core.fail("weights_unsupported", "Body is not in this view layer", obj.name)
    bone_names = [bone.name for bone in rig.data.bones if bone.use_deform]
    if not bone_names:
        core.fail("weights_rig", "Generated rig has no deform bones")
    source_hashes = {identity: _digest(_object_payload(obj)) for identity, obj in sources.items()}
    root = bpy.data.collections[existing["collection"]]
    evidence = {"version": VERSION, "character_id": profile["id"],
                "height_scale_ratio": fit["height_scale_ratio"],
                "height_pivot_world": fit["height_pivot_world"],
                "fit_dependency_fingerprint": fit["dependency_fingerprint"],
                "source_fingerprint": fit["source_fingerprint"], "source_hashes": source_hashes,
                "rig_candidate_id": existing["candidate_id"],
                "rig_manifest_hash": _digest(core.loads(root[rigify_candidate.MANIFEST], core.MAX_STORE_BYTES)),
                "deform_bones": bone_names, "domains": domains, "strategy": "AUTO", "top_k": top_k,
                "scene": context.scene.name, "view_layer": context.view_layer.name,
                "host": {"version": list(bpy.app.version),
                         "build_hash": bpy.app.build_hash.decode("ascii", "replace")}}
    dependency, fingerprint = _fingerprints(evidence, profile["revision"])
    return {**evidence, "source_revision": profile["revision"], "plan_fingerprint": fingerprint,
            "dependency_fingerprint": dependency,
            "rig": rig.name, "ready_for_candidate": True,
            "candidate_policy": "separate_per_plan_verified_reuse",
            "skin_bound": False, "weights_verified": False, "deformation_verified": False,
            "supported": "Whole-object body only; no source binding, modifiers or Object/Mesh animation"}


def _inventory():
    import bpy
    return {kind: set(getattr(bpy.data, kind)) for kind in GROUPS}


def _owned(owner):
    import bpy
    return {kind: {item for item in getattr(bpy.data, kind) if item.get(OWNER) == owner}
            for kind in GROUPS}


def _signature(kind, item):
    if kind == "objects":
        payload = _object_payload(item)
        payload["collections"] = sorted(collection.get(RESOURCE, collection.name)
                                        for collection in item.users_collection)
    elif kind == "meshes":
        payload = _mesh_payload(item)
    elif kind == "shape_keys":
        payload = _key_payload(item)
    else:
        payload = {"name": item.name, "objects": sorted(obj.get(RESOURCE, obj.name) for obj in item.objects),
                   "children": sorted(child.get(RESOURCE, child.name) for child in item.children)}
    return _digest({"payload": payload, "owner": item.get(OWNER), "resource": item.get(RESOURCE)})


def _manifest(created):
    return {kind: {item[RESOURCE]: _signature(kind, item) for item in rows}
            for kind, rows in created.items()}


def inspect(context, profile, plan):
    import bpy
    all_roots = [c for c in bpy.data.collections if c.get(MANIFEST)
             and c.get("rig_studio_character_id") == profile["id"]]
    owners = {root.get(OWNER) for root in all_roots}
    if None in owners or any(item.get("rig_studio_character_id") == profile["id"]
                            and item.get(OWNER) and item[OWNER] not in owners
                            for kind in GROUPS for item in getattr(bpy.data, kind)):
        core.fail("weights_integrity", "Incomplete weight-candidate ownership")
    records = [(root, rigify_candidate._read_manifest(root[MANIFEST], "weights")) for root in all_roots]
    roots = [(root, record) for root, record in records
             if record["dependency_fingerprint"] == plan["dependency_fingerprint"]]
    if not roots:
        return {"exists": False, "deformation_verified": False}
    if len(roots) != 1:
        core.fail("weights_integrity", "Multiple weight candidates require explicit inspection")
    root, record = roots[0]
    if root not in set(context.scene.collection.children):
        core.fail("weights_integrity", "Weight candidate belongs to another scene or input plan")
    created = _owned(root[OWNER])
    if any(len({item.get(RESOURCE) for item in rows}) != len(rows) for rows in created.values()):
        core.fail("weights_integrity", "Duplicate weight resource identity")
    if _manifest(created) != record["resources"]:
        core.fail("weights_integrity", "Weight candidate was edited or has missing resources")
    # Sharing new data with unrelated objects must also invalidate reuse.
    owned_objects = created["objects"]
    if any(obj.type == "MESH" and obj.data in created["meshes"] and obj not in owned_objects
           for obj in bpy.data.objects):
        core.fail("weights_integrity", "Weight candidate mesh is shared with an unowned object")
    return {**record["result"], "exists": True, "reused": True,
            "current_plan_fingerprint": plan["plan_fingerprint"],
            "current_profile_revision": plan["source_revision"]}


def _rows(obj, bone_names):
    names = {group.index: bone_names.index(group.name) for group in obj.vertex_groups
             if group.name in bone_names}
    return [[(names[entry.group], float(entry.weight)) for entry in vertex.groups
             if entry.group in names] for vertex in obj.data.vertices]


def _auto_bind(context, copies, rig):
    import bpy
    for obj in context.selected_objects:
        obj.select_set(False)
    for obj in copies + [rig]:
        obj.select_set(True)
    context.view_layer.objects.active = rig
    with context.temp_override(active_object=rig, object=rig, selected_objects=copies + [rig],
                               selected_editable_objects=copies + [rig]):
        if "FINISHED" not in bpy.ops.object.parent_set(type="ARMATURE_AUTO", keep_transform=True):
            core.fail("weights_bind", "Automatic weights did not finish")


def _scale_copy(obj, source, ratio, pivot):
    """Bake world height and source object scale into isolated mesh/key data."""
    from mathutils import Matrix, Vector
    world = (Matrix.Translation(Vector(pivot)) @ Matrix.Scale(ratio, 4) @
             Matrix.Translation(-Vector(pivot)))
    location, rotation, _scale = source.matrix_world.decompose()
    applied_world = Matrix.Translation(location) @ rotation.to_matrix().to_4x4()
    local = applied_world.inverted() @ world @ source.matrix_world
    try:
        obj.data.transform(local, shape_keys=True)
    except TypeError:
        if obj.data.shape_keys:
            core.fail("weights_scale", "Host cannot bake height scale into shape keys")
        obj.data.transform(local)
    obj.matrix_world = applied_world


def _cleanup(before):
    import bpy
    for kind in GROUPS:
        for item in set(getattr(bpy.data, kind)) - before[kind]:
            getattr(bpy.data, kind).remove(item, do_unlink=True)


def build(context, profile, plan, expected, commit):
    import bpy
    if not isinstance(expected, str) or expected != plan["plan_fingerprint"]:
        core.fail("stale_plan", "Read weights.preview and pass its fingerprint")
    if context.mode != "OBJECT":
        core.fail("context", "Weight candidates require Object Mode")
    prior = inspect(context, profile, plan)
    if prior["exists"]:
        return prior
    before = _inventory()
    selected, active = set(context.selected_objects), context.view_layer.objects.active
    owner = str(uuid.uuid4())
    sources = model.authoring_uuid_map(profile, context)
    sources = {key: sources[key] for key in set(plan["source_hashes"])}
    rig = bpy.data.objects[plan["rig"]]
    try:
        collection = bpy.data.collections.new("RS Weights " + owner)
        context.scene.collection.children.link(collection)
        copies, mapping = [], []
        for identity in sorted(sources):
            source = sources[identity]
            obj = source.copy()
            obj.data = source.data.copy()
            if obj.data is source.data or (source.data.shape_keys and
                                          obj.data.shape_keys is source.data.shape_keys):
                core.fail("weights_copy", "Object/Mesh/Key copy isolation failed", source.name)
            collection.objects.link(obj)
            _scale_copy(obj, source, plan["height_scale_ratio"], plan["height_pivot_world"])
            obj.name = "RS Body " + source.name
            for item in (obj, obj.data, obj.data.shape_keys):
                if item is not None:
                    for key in (model.UUID_TAG, rigify_candidate.OWNER, rigify_candidate.RESOURCE,
                                rigify_candidate.MANIFEST, OWNER, RESOURCE, MANIFEST):
                        if key in item:
                            del item[key]
            copies.append(obj)
            mapping.append({"source_uuid": identity, "object": obj.name})
        context.view_layer.update()
        _auto_bind(context, copies, rig)
        reports = []
        bones = plan["deform_bones"]
        for obj in copies:
            modifiers = [mod for mod in obj.modifiers if mod.type == "ARMATURE"]
            if len(modifiers) != 1 or modifiers[0].object != rig or obj.parent != rig:
                core.fail("weights_bind", "Copy was not bound to the generated rig", obj.name)
            final, raw, normalized = normalize_rows(_rows(obj, bones), len(bones), plan["top_k"])
            for name in bones:
                group = obj.vertex_groups.get(name)
                if group:
                    group.remove(list(range(len(obj.data.vertices))))
            for vertex, row in enumerate(final):
                for index, value in row:
                    group = obj.vertex_groups.get(bones[index]) or obj.vertex_groups.new(name=bones[index])
                    group.add([vertex], value, "REPLACE")
            qa = analyze_rows(_rows(obj, bones), len(bones), normalized=True, top_k=plan["top_k"])
            qa["cleanup"] = normalized["cleanup"]
            reports.append({"object": obj.name, "raw": raw, "final": qa})
        context.view_layer.update()
        if any(_digest(_object_payload(obj)) != plan["source_hashes"][identity]
               for identity, obj in sources.items()):
            core.fail("weights_source_changed", "Source changed during weight generation")
        created = {kind: set(getattr(bpy.data, kind)) - before[kind] for kind in GROUPS}
        for rows in created.values():
            for item in rows:
                item[OWNER], item[RESOURCE] = owner, str(uuid.uuid4())
                item["rig_studio_character_id"] = profile["id"]
        result = {"weights_id": owner, "character_id": profile["id"],
                  "height_scale_ratio": plan["height_scale_ratio"],
                  "height_pivot_world": plan["height_pivot_world"],
                  "source_revision": profile["revision"], "version": VERSION,
                  "plan_fingerprint": plan["plan_fingerprint"],
                  "dependency_fingerprint": plan["dependency_fingerprint"],
                  "rig_candidate_id": plan["rig_candidate_id"], "collection": collection.name,
                  "sources": mapping, "qa": reports, "top_k": plan["top_k"],
                  "status": "numeric_weights_candidate", "skin_bound": True,
                  "weights_verified": True, "deformation_verified": False,
                  "anatomy_verified": False, "reused": False}
        collection[MANIFEST] = core.dumps({"schema_version": rigify_candidate.MANIFEST_SCHEMA,
            "plan": plan["plan_fingerprint"], "dependency_fingerprint": plan["dependency_fingerprint"],
            "resources": _manifest(created), "result": result}, core.MAX_STORE_BYTES)
        core._bounded(result)
        commit(result)
        return result
    except Exception:
        _cleanup(before)
        raise
    finally:
        for obj in context.view_layer.objects:
            obj.select_set(obj in selected)
        context.view_layer.objects.active = active


def pose_check(context, profile, plan):
    """Read-only numeric prerequisite diagnostic, explicitly not a deformation test."""
    import bpy
    result = inspect(context, profile, plan)
    if not result["exists"]:
        core.fail("weights_missing", "Create a weight candidate first")
    reports = []
    for row in result["sources"]:
        obj = bpy.data.objects[row["object"]]
        reports.append({"object": obj.name, "numeric": analyze_rows(_rows(obj, plan["deform_bones"]),
            len(plan["deform_bones"]), normalized=True, top_k=plan["top_k"])})
    return {"weights_id": result["weights_id"], "diagnostic": "numeric_prerequisites_only",
            "poses_run": [], "reports": reports, "deformation_verified": False,
            "reason": "Pose/deformation suite and export acceptance have not been implemented"}

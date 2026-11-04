"""Isolated, unweighted basic-human Rigify candidates. No source binding."""
import hashlib
import json
import math
import uuid

from . import core

OWNER = "rig_studio_candidate_id"
RESOURCE = "rig_studio_resource_uuid"
MANIFEST = "rig_studio_candidate_manifest"
GROUPS = ("objects", "collections", "armatures", "meshes", "curves",
          "materials", "actions", "texts", "node_groups")
VERSION = "rigify_basic_human_v1"
MANIFEST_SCHEMA = 3
_BACKEND_HASHES = {
    "rig_ui_template.py": "47f17cfd45fe6cf2210fa06beb08161b9ffa754ea0fa6347731d5d9d9208deb7",
    "__init__.py": "293d7ef4568b7ea80b423c6f170cf5f71dd02f98acc4b7a41b4a4e99fb477a60",
    "utils/animation.py": "995ab2e058206c11bfe246e3060e0d107aa78a556c8907c52e84ad332f3f1a43",
    "metarigs/Basic/basic_human.py": "72abfc5baf5ef577ba3a95bc0fc6c4d53f1b83b4fdf9741cce39c57aee92d007",
    "generate.py": "8cf571ce6bc526516369ea67283ff4e2447c4de5b2221e36e7845cb4527a419d",
}


def _validate_backend(caps):
    """Rollback contract audited against bundled Blender/Mixar 5.2 Rigify."""
    import addon_utils
    import importlib
    from pathlib import Path
    package = next(name for name in caps["modules"] if addon_utils.check(name)[1])
    root = Path(importlib.import_module(package).__file__).resolve().parent
    if root.name != "rigify" or root.parent.name != "addons_core":
        core.fail("capability", "Candidate v1 requires the audited bundled Rigify backend")
    for relative, expected in _BACKEND_HASHES.items():
        if hashlib.sha256((root / relative).read_bytes()).hexdigest() != expected:
            core.fail("capability", "Rigify backend differs from audited rollback contract", relative)


_SHARED_PROPS = (("BoneCollection", "rigify_ui_row"),
                 ("BoneCollection", "rigify_ui_title")) + tuple(
    ("WindowManager", "rigify_transfer_" + suffix) for suffix in
    ("use_all_keys", "use_frame_range", "start_frame", "end_frame"))


def _registered_classes():
    import bpy
    found, pending = set(), [bpy.types.Struct]
    while pending:
        cls = pending.pop()
        for child in cls.__subclasses__():
            if child not in found:
                found.add(child)
                pending.append(child)
    return {cls for cls in found if cls.__dict__.get("is_registered", False)
            or "bl_rna" in cls.__dict__}


def _property_schema(prop):
    if prop is None:
        return None
    return tuple((name, getattr(prop, name)) for name in
                 ("type", "subtype", "name", "description", "default", "hard_min", "hard_max")
                 if hasattr(prop, name))


def _runtime_snapshot():
    import bpy
    properties = {}
    for classname, name in _SHARED_PROPS:
        cls = getattr(bpy.types, classname)
        prop = cls.bl_rna.properties.get(name)
        instances = (list(bpy.data.window_managers) if classname == "WindowManager" else
                     [c for arm in bpy.data.armatures for c in arm.collections_all])
        properties[(classname, name)] = (_property_schema(prop),
            [(item, getattr(item, name)) for item in instances] if prop else [])
    return {"classes": _registered_classes(), "drivers": dict(bpy.app.driver_namespace),
            "properties": properties}


def _restore_shared(snapshot, *, rollback):
    import bpy
    for (classname, name), (schema, values) in snapshot["properties"].items():
        cls = getattr(bpy.types, classname)
        current = cls.bl_rna.properties.get(name)
        if schema is None:
            if rollback and current is not None:
                delattr(cls, name)
            continue
        if _property_schema(current) != schema:
            core.fail("rollback_error", "Rigify changed a shared RNA property definition", name)
        for item, value in values:
            if getattr(item, name) != value:
                setattr(item, name, value)
            if getattr(item, name) != value:
                core.fail("rollback_error", "Could not restore shared Rigify UI value", name)


def _rollback_runtime(snapshot, before):
    """Remove exact new classes in the order emitted by the owned UI script."""
    import ast
    import bpy
    created = _new(before)
    candidate_ids = {a.get("rig_id") for a in created["armatures"] if a.get("rig_id")}
    order = []
    driver_keys = set()
    for text in created["texts"]:
        tree = ast.parse(text.as_string())
        script_id = next((node.value.value for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            and any(isinstance(t, ast.Name) and t.id == "rig_id" for t in node.targets)), None)
        if script_id not in candidate_ids:
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "register":
                for call in ast.walk(node):
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                            and call.func.attr == "register_class" and call.args
                            and isinstance(call.args[0], ast.Name)):
                        order.append((script_id, call.args[0].id))
                    if isinstance(call, ast.Subscript) and isinstance(call.slice, ast.Constant):
                        if ast.unparse(call.value) == "bpy.app.driver_namespace":
                            driver_keys.add(call.slice.value)
    new_classes = _registered_classes() - snapshot["classes"]

    def owner(cls):
        for value in vars(cls).values():
            function = getattr(value, "__func__", value)
            namespace = getattr(function, "__globals__", {})
            if namespace.get("rig_id") in candidate_ids:
                return namespace["rig_id"]
        return None

    owned = {(owner(cls), cls.__name__): cls for cls in new_classes}
    if None in {key[0] for key in owned} or set(owned) - set(order):
        core.fail("rollback_error", "Cannot prove ownership/order of new Rigify UI classes")
    for key in reversed(order):
        cls = owned.pop(key, None)
        if cls is not None:
            bpy.utils.unregister_class(cls)
    namespace = bpy.app.driver_namespace
    for key in driver_keys:
        old = snapshot["drivers"].get(key)
        if key not in snapshot["drivers"]:
            namespace.pop(key, None)
        elif namespace.get(key) is not old:
            namespace[key] = old
    _restore_shared(snapshot, rollback=True)
    if _registered_classes() != snapshot["classes"] or dict(namespace) != snapshot["drivers"]:
        core.fail("rollback_error", "Rigify runtime registration rollback could not be verified")



def guard(profile, plan, expected):
    if not isinstance(expected, str) or expected != plan["plan_fingerprint"]:
        core.fail("stale_plan", "Read rig.fit.preview again and pass its fingerprint")
    if not plan["ready_for_candidate"]:
        core.fail("fit_incomplete", "Complete the managed human joints and bindings first")
    model = profile["settings"]["model"]
    expected_ratio = (1.0 if model.get("version") == 2 else
                      model["target_height_m"] / model["height"]["measured_m"]
                      if model["target_height_m"] is not None else 1.0)
    if not math.isclose(plan.get("height_scale_ratio", 0), expected_ratio, rel_tol=1e-9):
        core.fail("stale_plan", "Fit plan height transform does not match the profile")


def bone_layout(points):
    """All points and offsets use the same orthonormal character frame."""
    def add(a, b):
        return [x + y for x, y in zip(a, b)]

    def lerp(a, b, factor):
        return [x + (y - x) * factor for x, y in zip(a, b)]

    pelvis, neck, head = (points[key] for key in ("pelvis", "neck", "head"))
    nodes = [pelvis] + [lerp(pelvis, neck, f) for f in (.25, .5, .75)]
    nodes += [neck, lerp(neck, head, .5), head, points["head_tip"]]
    result = {("spine" if i == 0 else "spine.%03d" % i): (nodes[i], nodes[i + 1])
              for i in range(7)}
    height = max(math.dist(head, points["ankle." + side]) for side in ("L", "R"))
    for side, sign in (("L", 1), ("R", -1)):
        def p(key):
            return points[key + "." + side]
        for name, first, second in (("shoulder", "clavicle_base", "shoulder"),
                                    ("upper_arm", "shoulder", "elbow"),
                                    ("forearm", "elbow", "wrist"),
                                    ("hand", "wrist", "hand_tip"),
                                    ("thigh", "hip", "knee"),
                                    ("shin", "knee", "ankle")):
            result[name + "." + side] = (p(first), p(second))
        ball = lerp(p("ankle"), p("toe"), .58)
        result["foot." + side] = (p("ankle"), ball)
        result["toe." + side] = (ball, p("toe"))
        heel = add(p("ankle"), [0, .035 * height, -.04 * height])
        result["heel.02." + side] = (add(heel, [-sign * .045 * height, 0, 0]),
                                              add(heel, [sign * .045 * height, 0, 0]))
        result["pelvis." + side] = (pelvis, add(p("hip"), [0, 0, .07 * height]))
        chest = add(lerp(pelvis, neck, .78), [sign * .09 * height, 0, 0])
        result["breast." + side] = (chest, add(chest, [0, -.045 * height, 0]))
    for name, (head, tail) in result.items():
        if math.dist(head, tail) <= 1e-8:
            core.fail("rigify_geometry", "Candidate bone is too short", name)
    return result


def _snapshot():
    import bpy
    return {kind: set(getattr(bpy.data, kind)) for kind in GROUPS}


def _new(before):
    import bpy
    return {kind: set(getattr(bpy.data, kind)) - rows for kind, rows in before.items()}


def _cleanup(before):
    import bpy
    for kind, rows in _new(before).items():
        for item in rows:
            getattr(bpy.data, kind).remove(item, do_unlink=True)


def _signature_payload(kind, item):
    """Conservative integrity evidence: edited candidates require explicit inspection."""
    def ref(value):
        return value.get(RESOURCE) if value else None

    def settings(value):
        """Writable RNA values, including constraint targets and axis/space settings."""
        if value is None:
            return None
        result = {}
        for prop in value.bl_rna.properties:
            key = prop.identifier
            if key == "rna_type" or prop.is_readonly or prop.type == "COLLECTION":
                continue
            current = getattr(value, key)
            if prop.type == "POINTER":
                result[key] = (ref(current) or current.name
                               if current is not None and hasattr(current, "name") else None)
            elif getattr(prop, "is_array", False):
                def array(row):
                    return [v if isinstance(v, (int, float, str, bool)) else array(v)
                            for v in row]
                result[key] = array(current)
            elif prop.type == "ENUM" and isinstance(current, set):
                result[key] = sorted(current)
            elif isinstance(current, (str, int, float, bool)):
                result[key] = current
        return result

    def animation(value):
        data = getattr(value, "animation_data", None)
        if data is None:
            return None
        return {"settings": settings(data), "action": ref(data.action),
                "drivers": [{"curve": settings(fc), "driver": settings(fc.driver),
                    "variables": [{"settings": settings(v),
                                   "targets": [settings(t) for t in v.targets]}
                                  for v in fc.driver.variables],
                    "modifiers": [settings(m) for m in fc.modifiers]}
                            for fc in data.drivers],
                "nla": [{"settings": settings(track),
                         "strips": [settings(strip) for strip in track.strips]}
                        for track in data.nla_tracks]}

    row = {"name": item.name, "owner": item.get(OWNER)}
    row["animation"] = animation(item)
    if kind == "objects":
        row.update(type=item.type, data=ref(item.data), parent=ref(item.parent),
                   matrix=[float(v) for r in item.matrix_world for v in r],
                   collections=sorted(ref(c) or c.name for c in item.users_collection),
                   modifiers=[settings(m) for m in item.modifiers],
                   constraints=[settings(c) for c in item.constraints])
        if item.type == "ARMATURE":
            row["widgets"] = [(b.name, ref(b.custom_shape)) for b in item.pose.bones]
            row["pose"] = [(b.name, [float(v) for r in b.matrix_basis for v in r])
                           for b in item.pose.bones]
            row["pose_constraints"] = [(b.name, [settings(c) for c in b.constraints])
                                       for b in item.pose.bones]
            row["pose_settings"] = [(b.name, settings(b),
                                     {k: b[k] for k in b.keys() if isinstance(
                                         b[k], (str, int, float, bool))})
                                    for b in item.pose.bones]
    elif kind == "collections":
        row.update(objects=sorted(ref(o) or o.name for o in item.objects),
                   children=sorted(ref(c) or c.name for c in item.children))
    elif kind == "armatures":
        row["bones"] = [(b.name, list(b.head_local), list(b.tail_local),
                          [float(v) for r in b.matrix_local for v in r],
                          b.parent.name if b.parent else None, b.use_deform)
                         for b in item.bones]
        row["target"] = ref(getattr(item, "rigify_target_rig", None))
        row["widgets"] = ref(getattr(item, "rigify_widgets_collection", None))
    elif kind == "meshes":
        row.update(vertices=[list(v.co) for v in item.vertices],
                   edges=[list(e.vertices) for e in item.edges],
                   polygons=[list(p.vertices) for p in item.polygons])
    elif kind == "texts":
        row["text"] = item.as_string()
    return row


def _signature(kind, item):
    row = _signature_payload(kind, item)
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def _manifest(created):
    return {kind: {item[RESOURCE]: _signature(kind, item) for item in rows}
            for kind, rows in created.items()}


def _read_manifest(serialized, prefix="candidate"):
    """Never infer semantic compatibility from the incomplete legacy request hash."""
    record = core.loads(serialized, core.MAX_STORE_BYTES)
    if not isinstance(record, dict):
        core.fail(prefix + "_integrity", "Candidate manifest must be an object")
    if type(record.get("schema_version")) is not int or record["schema_version"] != MANIFEST_SCHEMA:
        core.fail(prefix + "_incompatible", "Legacy or unsupported candidate manifest cannot prove "
                  "full model/height/target dependencies; existing assets are preserved. "
                  "Explicit inspection or migration is required")
    if set(record) != {"schema_version", "plan", "dependency_fingerprint", "resources", "result"}:
        core.fail(prefix + "_integrity", "Incomplete candidate manifest")
    for field in ("plan", "dependency_fingerprint"):
        digest = record[field]
        if (not isinstance(digest, str) or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)):
            core.fail(prefix + "_integrity", "Invalid candidate fingerprint", field)
    result = record["result"]
    if (not isinstance(record["resources"], dict) or not isinstance(result, dict)
            or result.get("dependency_fingerprint") != record["dependency_fingerprint"]
            or result.get("plan_fingerprint") != record["plan"]):
        core.fail(prefix + "_integrity", "Candidate provenance is inconsistent")
    return record


def _existing(context, plan):
    import bpy
    roots = [c for c in bpy.data.collections if c.get(MANIFEST) and
             c.get("rig_studio_character_id") == plan["character_id"]]
    if not roots:
        # Partial/tagged builds must never silently accumulate replacements.
        if any(item.get("rig_studio_character_id") == plan["character_id"] and item.get(OWNER)
               for kind in GROUPS for item in getattr(bpy.data, kind)):
            core.fail("candidate_integrity", "Incomplete candidate ownership; inspect it first")
        return None
    if len(roots) != 1:
        core.fail("candidate_integrity", "Multiple candidates require explicit inspection")
    root = roots[0]
    record = _read_manifest(root[MANIFEST])
    if (root not in set(context.scene.collection.children)
            or record["dependency_fingerprint"] != plan["dependency_fingerprint"]):
        core.fail("candidate_integrity", "Existing candidate belongs to another scene or plan")
    created = {kind: {item for item in getattr(bpy.data, kind) if item.get(OWNER) == root[OWNER]}
               for kind in GROUPS}
    if any(len({item.get(RESOURCE) for item in rows}) != len(rows) for rows in created.values()):
        core.fail("candidate_integrity", "Duplicate candidate resource identity")
    if _manifest(created) != record["resources"]:
        core.fail("candidate_integrity", "Candidate was edited or has missing resources")
    result = dict(record["result"])
    result["reused"] = True
    result["current_plan_fingerprint"] = plan["plan_fingerprint"]
    result["current_profile_revision"] = plan["profile_revision"]
    return result


def build(context, profile, plan, anchor, commit):
    """Commit callback is inside rollback scope, including final scene-store write."""
    import bpy
    from mathutils import Vector
    from . import adapter
    if context.mode != "OBJECT":
        core.fail("context", "Candidate generation requires Object Mode")
    prior = _existing(context, plan)
    if prior:
        return prior
    caps = adapter.capabilities()["rigify"]
    if not caps["usable"]:
        core.fail("capability", "Enable Rigify with basic-human and generate operators first")
    _validate_backend(caps)
    before = _snapshot()
    runtime = _runtime_snapshot()
    selected = set(context.selected_objects)
    active = context.view_layer.objects.active
    layer = context.view_layer.active_layer_collection
    cursor = context.scene.cursor.location.copy()
    candidate_id = str(uuid.uuid4())
    try:
        collection = bpy.data.collections.new("RS Candidate " + candidate_id)
        collection["rig_studio_character_id"] = profile["id"]
        context.scene.collection.children.link(collection)
        context.view_layer.update()
        context.view_layer.active_layer_collection = next(
            c for c in context.view_layer.layer_collection.children if c.collection == collection)
        for obj in selected:
            obj.select_set(False)
        context.scene.cursor.location = (0, 0, 0)
        with context.temp_override(collection=collection):
            if "FINISHED" not in bpy.ops.object.armature_basic_human_metarig_add():
                core.fail("build_failed", "Rigify metarig creation failed")
            meta = context.view_layer.objects.active
            if meta is None or meta.type != "ARMATURE" or meta in before["objects"]:
                core.fail("build_failed", "Rigify did not create a new metarig")
            # Rigid character frame preserves world lengths under nonuniform source scale.
            matrix = anchor.matrix_world.to_quaternion().to_matrix().to_4x4()
            matrix.translation = anchor.matrix_world.translation
            meta.matrix_world = matrix
            inverse = matrix.inverted()
            world = dict(plan["joint_world"], **plan["explicit_auxiliary"])
            world.update({r["name"]: r["world_position"] for r in plan["estimates"]})
            points = {name: list(inverse @ Vector(p)) for name, p in world.items()}
            layout = bone_layout(points)
            bpy.ops.object.mode_set(mode="EDIT")
            if set(meta.data.edit_bones.keys()) != set(layout):
                core.fail("rigify_mapping", "Unsupported basic-human bone contract")
            # Disable inherited connectivity while setting all joint endpoints.
            connections = {b.name: b.use_connect for b in meta.data.edit_bones}
            for bone in meta.data.edit_bones:
                bone.use_connect = False
            for name, (head, tail) in layout.items():
                bone = meta.data.edit_bones[name]
                bone.head, bone.tail = head, tail
                bone.align_roll(Vector((0, -1, 0)))
            for bone in meta.data.edit_bones:
                if connections[bone.name] and bone.parent and (bone.head - bone.parent.tail).length < 1e-6:
                    bone.use_connect = True
            bpy.ops.object.mode_set(mode="OBJECT")
            widgets = bpy.data.collections.new("RS Widgets " + candidate_id)
            collection.children.link(widgets)
            meta.data.rigify_widgets_collection = widgets
            basename = "RS-" + candidate_id
            if any(o.name == basename or o.name.startswith("WGT-" + basename) for o in bpy.data.objects):
                core.fail("candidate_integrity", "Candidate widget namespace collision")
            meta.data.rigify_rig_basename = basename
            if "FINISHED" not in adapter._generate_rig():
                core.fail("build_failed", "Rigify generation failed")
            rig = meta.data.rigify_target_rig
            if rig is None or rig in before["objects"] or rig.type != "ARMATURE":
                core.fail("build_failed", "Rigify did not create a new candidate rig")
            # Rigify copies metarig coordinates into an identity-world new object.
            delta = meta.matrix_world @ rig.matrix_world.inverted()
            rig.matrix_world = meta.matrix_world.copy()
            for obj in set(bpy.data.objects) - before["objects"] - {meta, rig}:
                if not obj.parent:
                    obj.matrix_world = delta @ obj.matrix_world
            _restore_shared(runtime, rollback=False)
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        # Rigify leaves a temporary zero-user armature after copying the metarig.
        # Such IDs are omitted by Blender when saving; do not put them in manifest.
        # Never purge existing orphans or use Blender's global orphan purge.
        while True:
            removed = False
            for kind, rows in _new(before).items():
                if kind in {"objects", "collections"}:
                    continue
                for item in rows:
                    if item.users == 0:
                        getattr(bpy.data, kind).remove(item)
                        removed = True
            if not removed:
                break
        created = _new(before)
        for kind, rows in created.items():
            for item in rows:
                item[OWNER], item[RESOURCE] = candidate_id, str(uuid.uuid4())
                item["rig_studio_character_id"] = profile["id"]
        # Contain only new objects; reject any upstream attempt to reuse artist widgets.
        if any(b.custom_shape and b.custom_shape not in created["objects"] for b in rig.pose.bones):
            core.fail("candidate_integrity", "Rigify reused a preexisting widget")
        for child in created["collections"] - {collection}:
            if child not in set(collection.children):
                collection.children.link(child)
            for parent in list(bpy.data.collections) + [context.scene.collection]:
                if parent not in created["collections"] and child in set(parent.children):
                    parent.children.unlink(child)
        for obj in created["objects"]:
            if not any(c in created["collections"] for c in obj.users_collection):
                collection.objects.link(obj)
            for parent in list(obj.users_collection):
                if parent not in created["collections"]:
                    parent.objects.unlink(obj)
        context.view_layer.update()
        result = {"candidate_id": candidate_id, "adapter": VERSION,
                  "character_id": profile["id"], "source_revision": profile["revision"],
                  "plan_fingerprint": plan["plan_fingerprint"],
                  "dependency_fingerprint": plan["dependency_fingerprint"],
                  "height_scale_ratio": plan["height_scale_ratio"],
                  "height_pivot_world": plan["height_pivot_world"],
                  "source_fingerprint": plan["source_fingerprint"],
                  "collection": collection.name, "metarig": meta.name, "rig": rig.name,
                  "bones": len(rig.data.bones), "status": "unweighted_candidate",
                  "candidate_generated": True, "skin_bound": False,
                  "ui_script_active": True,
                  "weights_verified": False, "anatomy_verified": False, "reused": False,
                  "estimates": plan["estimates"]}
        collection[MANIFEST] = core.dumps({"schema_version": MANIFEST_SCHEMA,
            "plan": plan["plan_fingerprint"], "dependency_fingerprint": plan["dependency_fingerprint"],
            "resources": _manifest(created), "result": result}, core.MAX_STORE_BYTES)
        core._bounded(result)
        commit(result)
        return result
    except Exception as original_error:
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        context.view_layer.active_layer_collection = layer
        runtime_error = None
        try:
            _rollback_runtime(runtime, before)
        except Exception as exc:
            runtime_error = exc
        _cleanup(before)
        if runtime_error is not None:
            core.fail("rollback_error", "Rigify runtime rollback failed: " + str(runtime_error)[:300])
        raise original_error
    finally:
        context.view_layer.active_layer_collection = layer
        context.scene.cursor.location = cursor
        for obj in context.view_layer.objects:
            obj.select_set(obj in selected)
        context.view_layer.objects.active = active

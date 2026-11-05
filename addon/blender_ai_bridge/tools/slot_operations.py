# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded typed edits and evaluated world-space measurements in child slots only."""
import math
import statistics
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from . import schema
from .contract import _error, _request, _result
from .vision_contract import envelope

MAX_SAMPLES = 4096
MAX_VERTICES = 1000000
MAX_TRIANGLES = 1000000
NUM = {"type": "number", "minimum": -1000000, "maximum": 1000000}
NAME = {"type": "string", "minLength": 1, "maxLength": 128}
VEC = {"type": "array", "items": NUM, "minItems": 3, "maxItems": 3}
QUAT = {**VEC, "minItems": 4, "maxItems": 4}
COUNT = {"type": "integer", "minimum": 1, "maximum": MAX_SAMPLES}


def obj_schema(properties, required):
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


BONE = obj_schema(
    {"name": NAME, "location": VEC, "rotation_quaternion": QUAT, "scale": VEC}, ["name"]
)
VIS = obj_schema(
    {
        "name": NAME,
        "hide_viewport": {"type": "boolean"},
        "hide_render": {"type": "boolean"},
        "hide_in_view_layer": {"type": "boolean"},
    },
    ["name"],
)
GRID = obj_schema(
    {"origin": VEC, "u": VEC, "v": VEC, "steps_u": COUNT, "steps_v": COUNT},
    ["origin", "u", "v", "steps_u", "steps_v"],
)
SCHEMAS = {
    "set_pose": obj_schema(
        {
            "object_name": NAME,
            "space": {"enum": ["LOCAL"]},
            "mode": {"enum": ["ABSOLUTE"]},
            "bones": {"type": "array", "items": BONE, "minItems": 1, "maxItems": 512},
        },
        ["object_name", "space", "mode", "bones"],
    ),
    "set_shape_keys": obj_schema(
        {
            "object_name": NAME,
            "values": {
                "type": "object",
                "additionalProperties": NUM,
                "minProperties": 1,
                "maxProperties": 512,
            },
        },
        ["object_name", "values"],
    ),
    "set_visibility": obj_schema(
        {"objects": {"type": "array", "items": VIS, "minItems": 1, "maxItems": 512}},
        ["objects"],
    ),
    "measure": obj_schema(
        {
            "mode": {"enum": ["bbox", "ray_profile", "vertex_surface"]},
            "object_name": NAME,
            "source": NAME,
            "target": NAME,
            "points": {
                "type": "array",
                "items": VEC,
                "minItems": 1,
                "maxItems": MAX_SAMPLES,
            },
            "grid": GRID,
            "direction": VEC,
            "max_distance": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": 1000000,
            },
            "sample_count": COUNT,
            "threshold": {"type": "number", "minimum": 0, "maximum": 1000000},
        },
        ["mode"],
    ),
}


def _finite(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("INVALID_INPUT: Non-finite number")
    if isinstance(value, dict):
        for item in value.values():
            _finite(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _finite(item)


def _object(name, kind=None):
    obj = bpy.context.scene.objects.get(name)
    if obj is None or (kind and obj.type != kind):
        raise ValueError("INVALID_INPUT: Unknown object or wrong type: " + name)
    if obj.mode == "EDIT":
        raise ValueError("INVALID_INPUT: Edit-mode objects are unsupported")
    return obj


def _child():
    from . import slots

    if not slots.CHILD:
        raise ValueError("SLOT_REQUIRED: Typed operations require a managed child slot")


def _validate_bounds(value, rule):
    # The shared schema subset does not implement these keywords.
    if isinstance(value, str) and len(value) > rule.get("maxLength", 1000000):
        raise ValueError("INVALID_INPUT: String length budget exceeded")
    if isinstance(value, dict):
        if (
            not rule.get("minProperties", 0)
            <= len(value)
            <= rule.get("maxProperties", 1000000)
        ):
            raise ValueError("INVALID_INPUT: Object property budget exceeded")
        for key, item in value.items():
            child = rule.get("properties", {}).get(
                key, rule.get("additionalProperties", {})
            )
            if isinstance(child, dict):
                _validate_bounds(item, child)
    elif isinstance(value, list):
        for item in value:
            _validate_bounds(item, rule.get("items", {}))


def _animation_conflict(block, channels):
    """Prove the complete typed write set is free of animation ownership.

    Muting, influence and frame ranges do not remove ownership. Unknown action
    layouts or slot assignments fail closed; no animation state is modified.
    Each requested property currently writes its complete scalar/vector value.
    """
    def conflict():
        raise ValueError(
            "ANIMATED_CHANNEL_CONFLICT: Requested channels are animated or ambiguous"
        )

    def check(curves):
        for curve in curves:
            path = curve.data_path
            if not isinstance(path, str):
                conflict()
            if path in channels:
                index = curve.array_index
                # An out-of-domain index on the same RNA path is malformed,
                # rather than evidence that a complete-property write is safe.
                if type(index) is not int or index not in channels[path]:
                    conflict()
                conflict()

    def action_curves(action, owner):
        if action is None:
            return
        if action.is_action_layered:
            layers, slots = action.layers, action.slots
            if not layers and not slots and action.is_empty:
                return
            slot = owner.action_slot
            handle = owner.action_slot_handle
            if (
                slot is None or type(handle) is not int or handle <= 0
                or slot.handle != handle
                or not any(candidate.handle == handle for candidate in slots)
            ):
                conflict()
            for layer in layers:
                for strip in layer.strips:
                    if strip.type != "KEYFRAME":
                        conflict()
                    for bag in strip.channelbags:
                        if type(bag.slot_handle) is not int or not any(
                            candidate.handle == bag.slot_handle for candidate in slots
                        ):
                            conflict()
                        if bag.slot_handle == handle:
                            check(bag.fcurves)
        elif action.is_action_legacy:
            check(action.fcurves)
        else:
            conflict()

    try:
        animation = block.animation_data
        if animation is None or not channels:
            return
        if animation.use_tweak_mode:
            conflict()
        check(animation.drivers)
        action_curves(animation.action, animation)
        pending = [strip for track in animation.nla_tracks for strip in track.strips]
        visited = 0
        while pending:
            strip = pending.pop()
            visited += 1
            if visited > 16384:
                conflict()
            if strip.type == "CLIP":
                if strip.action is None:
                    conflict()
                action_curves(strip.action, strip)
            elif strip.type == "META":
                pending.extend(strip.strips)
            elif strip.type != "TRANSITION":
                conflict()
    except Exception as exc:
        raise ValueError(
            "ANIMATED_CHANNEL_CONFLICT: Requested channels are animated or ambiguous"
        ) from exc


def _visibility_conflict(obj, paths):
    """Refuse only requested visibility channels controlled by animation.

    Inspect assigned action slots and NLA strips as well as drivers. Muted
    channels also refuse: queued work must not depend on later mute changes.
    """
    animation = obj.animation_data
    if animation is None or not paths:
        return

    def action_curves(action, slot_handle):
        if action is None:
            return
        if hasattr(action, "fcurves"):
            yield from action.fcurves
            return
        for layer in action.layers:
            for strip in layer.strips:
                for bag in getattr(strip, "channelbags", ()):
                    if slot_handle is None or bag.slot_handle == slot_handle:
                        yield from bag.fcurves

    def slot_handle(owner):
        slot = getattr(owner, "action_slot", None)
        return (
            slot.handle
            if slot is not None
            else getattr(owner, "action_slot_handle", None)
        )

    curves = list(animation.drivers)
    curves.extend(action_curves(animation.action, slot_handle(animation)))
    pending = [strip for track in animation.nla_tracks for strip in track.strips]
    while pending:
        strip = pending.pop()
        curves.extend(action_curves(getattr(strip, "action", None), slot_handle(strip)))
        pending.extend(getattr(strip, "strips", ()))
    if any(curve.data_path in paths for curve in curves):
        raise ValueError(
            "ANIMATED_CHANNEL_CONFLICT: Animated visibility on " + obj.name
        )


def _editable(obj):
    if not obj.is_editable:
        raise ValueError("INVALID_INPUT: Object is not editable")


def _pose(p):
    obj = _object(p["object_name"], "ARMATURE")
    _editable(obj)
    plan = []
    channels = {}
    seen = set()
    for item in p["bones"]:
        name = item["name"]
        bone = obj.pose.bones.get(name)
        if bone is None or name in seen or len(item) == 1:
            raise ValueError("INVALID_INPUT: Unknown, duplicate or empty bone: " + name)
        seen.add(name)
        if any(not c.mute and c.influence > 0 for c in bone.constraints):
            raise ValueError("ANIMATED_CHANNEL_CONFLICT: Active pose constraint")
        if (
            "rotation_quaternion" in item
            and Vector(item["rotation_quaternion"]).length < 1e-12
        ):
            raise ValueError("INVALID_INPUT: Zero quaternion")
        properties = {key: 3 for key in ("location", "scale") if key in item}
        convert = "rotation_quaternion" in item and bone.rotation_mode != "QUATERNION"
        if "rotation_quaternion" in item:
            properties.update(rotation_quaternion=4, rotation_mode=1)
            if convert:
                properties.update(rotation_euler=3, rotation_axis_angle=4)
        for key, size in properties.items():
            channels[bone.path_from_id(key)] = set(range(size))
        plan.append((bone, item, convert))
    _animation_conflict(obj, channels)
    old = []
    for bone, item, convert in plan:
        properties = set(item) - {"name"}
        if convert:
            properties.update(("rotation_mode", "rotation_euler", "rotation_axis_angle"))
        previous = {}
        for key in properties:
            value = getattr(bone, key)
            previous[key] = value if key == "rotation_mode" else tuple(value)
        old.append(previous)
    touched = []
    try:
        for (bone, item, convert), previous in zip(plan, old):
            written = {}
            touched.append((bone, written))
            for key in ("location", "scale"):
                if key in item:
                    written[key] = previous[key]
                    setattr(bone, key, item[key])
            if "rotation_quaternion" in item:
                if convert:
                    for key in ("rotation_mode", "rotation_quaternion", "rotation_euler", "rotation_axis_angle"):
                        written[key] = previous[key]
                    bone.rotation_mode = "QUATERNION"
                written["rotation_quaternion"] = previous["rotation_quaternion"]
                bone.rotation_quaternion = item["rotation_quaternion"]
        bpy.context.view_layer.update()
    except Exception:
        for bone, written in reversed(touched):
            # Restoring a changed mode converts channels again. Restore mode
            # first, then all saved representations; unrelated channels stay put.
            if "rotation_mode" in written:
                bone.rotation_mode = written["rotation_mode"]
            for key, value in written.items():
                if key != "rotation_mode":
                    setattr(bone, key, value)
        bpy.context.view_layer.update()
        raise
    return {
        "object_name": obj.name,
        "bones": sorted(seen),
        "space": "LOCAL",
        "mode": "ABSOLUTE",
        "keyframes_inserted": False,
        "semantics": "pose-bone local channels; existing constraints and drivers remain active",
    }


def _shape(p):
    obj = _object(p["object_name"], "MESH")
    _editable(obj)
    keys = obj.data.shape_keys
    if keys is None or not keys.use_relative or not keys.is_editable:
        raise ValueError("INVALID_INPUT: Editable relative shape keys required")
    values = p["values"]
    if not 1 <= len(values) <= 512:
        raise ValueError("INVALID_INPUT: Expected 1..512 values")
    plan = []
    for name, value in values.items():
        key = keys.key_blocks.get(name)
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= 128
            or key is None
            or key == keys.reference_key
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not key.slider_min <= value <= key.slider_max
        ):
            raise ValueError(
                "INVALID_INPUT: Unknown key or value outside slider range: " + str(name)
            )
        plan.append((key, value, key.value))
    _animation_conflict(keys, {key.path_from_id("value"): {0} for key, _, _ in plan})
    try:
        for key, value, _ in plan:
            key.value = value
        bpy.context.view_layer.update()
    except Exception:
        for key, _, previous in plan:
            key.value = previous
        bpy.context.view_layer.update()
        raise
    return {
        "object_name": obj.name,
        "values": {k.name: k.value for k, _, _ in plan},
        "keyframes_inserted": False,
    }


def _visibility(p):
    bpy.context.view_layer.update()
    plan, seen = [], set()
    for item in p["objects"]:
        obj = _object(item["name"])
        _editable(obj)
        _visibility_conflict(obj, set(item) & {"hide_render", "hide_viewport"})
        if obj.name in seen or len(item) == 1:
            raise ValueError("INVALID_INPUT: Duplicate or empty visibility item")
        seen.add(obj.name)
        member = bpy.context.view_layer.objects.get(obj.name) is not None
        if "hide_in_view_layer" in item and not member:
            raise ValueError("INVALID_INPUT: Object is absent from current view layer")
        plan.append(
            (
                obj,
                item,
                member,
                obj.hide_viewport,
                obj.hide_render,
                obj.hide_get() if member else None,
            )
        )
    try:
        for obj, item, member, _, _, _ in plan:
            for key in ("hide_viewport", "hide_render"):
                if key in item:
                    setattr(obj, key, item[key])
            if "hide_in_view_layer" in item:
                obj.hide_set(item["hide_in_view_layer"])
        bpy.context.view_layer.update()
    except Exception:
        for obj, _, member, viewport, render, layer in plan:
            obj.hide_viewport, obj.hide_render = viewport, render
            if member:
                obj.hide_set(layer)
        bpy.context.view_layer.update()
        raise
    return {
        "view_layer": bpy.context.view_layer.name,
        "objects": [
            {
                "name": o.name,
                "hide_viewport": o.hide_viewport,
                "hide_render": o.hide_render,
                "in_view_layer": member,
                "hide_in_view_layer": o.hide_get() if member else None,
            }
            for o, _, member, _, _, _ in plan
        ],
    }


def _geometry(obj, triangles=False):
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    try:
        if len(mesh.vertices) > MAX_VERTICES or not mesh.vertices:
            raise ValueError(
                "INVALID_INPUT: Evaluated vertex budget exceeded or empty mesh"
            )
        verts = [evaluated.matrix_world @ v.co for v in mesh.vertices]
        if not all(math.isfinite(x) for v in verts for x in v):
            raise ValueError("INVALID_INPUT: Non-finite evaluated coordinates")
        faces = []
        if triangles:
            mesh.calc_loop_triangles()
            if len(mesh.loop_triangles) > MAX_TRIANGLES or not mesh.loop_triangles:
                raise ValueError(
                    "INVALID_INPUT: Evaluated triangle budget exceeded or empty surface"
                )
            faces = [
                tuple(t.vertices)
                for t in mesh.loop_triangles
                if (verts[t.vertices[1]] - verts[t.vertices[0]])
                .cross(verts[t.vertices[2]] - verts[t.vertices[0]])
                .length_squared
                > 0
            ]
            if not faces:
                raise ValueError("INVALID_INPUT: Target has no nondegenerate surface")
        return verts, faces
    finally:
        evaluated.to_mesh_clear()


def _measure(p):
    mode = p["mode"]
    allowed = {
        "bbox": {"mode", "object_name"},
        "ray_profile": {
            "mode",
            "object_name",
            "points",
            "grid",
            "direction",
            "max_distance",
        },
        "vertex_surface": {"mode", "source", "target", "sample_count", "threshold"},
    }[mode]
    required = {
        "bbox": {"object_name"},
        "ray_profile": {"object_name", "direction", "max_distance"},
        "vertex_surface": {"source", "target", "sample_count", "threshold"},
    }[mode]
    if set(p) - allowed or required - set(p):
        raise ValueError("INVALID_INPUT: Wrong fields for measurement mode")
    points = None
    if mode == "ray_profile":
        if ("points" in p) == ("grid" in p):
            raise ValueError("INVALID_INPUT: Exactly one of points or grid required")
        direction = Vector(p["direction"])
        if direction.length < 1e-12 or p["max_distance"] <= 0:
            raise ValueError(
                "INVALID_INPUT: Positive ray length and nonzero direction required"
            )
        direction.normalize()
        if "grid" in p:
            g = p["grid"]
            if g["steps_u"] * g["steps_v"] > MAX_SAMPLES:
                raise ValueError("INVALID_INPUT: Grid sample budget exceeded")
            points = [
                Vector(g["origin"])
                + Vector(g["u"]) * (i / max(1, g["steps_u"] - 1))
                + Vector(g["v"]) * (j / max(1, g["steps_v"] - 1))
                for i in range(g["steps_u"])
                for j in range(g["steps_v"])
            ]
        else:
            points = [Vector(v) for v in p["points"]]
    bpy.context.view_layer.update()
    if mode == "bbox":
        verts, _ = _geometry(_object(p["object_name"], "MESH"))
        low = [min(v[i] for v in verts) for i in range(3)]
        high = [max(v[i] for v in verts) for i in range(3)]
        return {
            "mode": mode,
            "space": "WORLD",
            "units": "blender_world_units",
            "min": low,
            "max": high,
            "size": [high[i] - low[i] for i in range(3)],
            "evaluated_vertices": len(verts),
        }
    target = _object(p["object_name"] if mode == "ray_profile" else p["target"], "MESH")
    verts, faces = _geometry(target, True)
    tree = BVHTree.FromPolygons(verts, faces, all_triangles=True)
    base = {
        "mode": mode,
        "space": "WORLD",
        "units": "blender_world_units",
        "evaluated": True,
    }
    if mode == "ray_profile":
        hits = []
        for point in points:
            loc, normal, index, distance = tree.ray_cast(
                point, direction, p["max_distance"]
            )
            hits.append(
                {
                    "origin": list(point),
                    "hit": loc is not None,
                    "position": list(loc) if loc is not None else None,
                    "normal": list(normal) if normal is not None else None,
                    "distance": distance if loc is not None else None,
                }
            )
        return {
            **base,
            "sample_count": len(hits),
            "direction": list(direction),
            "samples": hits,
        }
    source, _ = _geometry(_object(p["source"], "MESH"))
    count = min(p["sample_count"], len(source))
    indices = [i * (len(source) - 1) // max(1, count - 1) for i in range(count)]
    nearest = [tree.find_nearest(source[i]) for i in indices]
    if any(hit[0] is None or hit[3] is None for hit in nearest):
        raise ValueError("INVALID_INPUT: Target has no valid nearest surface")
    distances = [hit[3] for hit in nearest]
    return {
        **base,
        "sample_count": count,
        "source_evaluated_vertices": len(source),
        "sampling": "deterministic_even_vertex_indices_not_area_weighted",
        "distance_semantics": "unsigned_one_way_source_vertices_to_target_surface",
        "vertex_indices": indices,
        "min": min(distances),
        "median": statistics.median(distances),
        "threshold": p["threshold"],
        "fraction_below_threshold": sum(d < p["threshold"] for d in distances) / count,
    }


OPERATIONS = {
    "set_pose": _pose,
    "set_shape_keys": _shape,
    "set_visibility": _visibility,
    "measure": _measure,
}


def execute(operation, payload):
    _child()
    if operation not in OPERATIONS:
        raise ValueError("INVALID_INPUT: Unknown typed operation")
    _finite(payload)
    violations = schema.validate(payload, SCHEMAS[operation])
    if violations:
        raise ValueError("INVALID_INPUT: " + str(violations[:20]))
    _validate_bounds(payload, SCHEMAS[operation])
    result = OPERATIONS[operation](payload)
    _finite(result)
    return result


def _call(operation, payload):
    request_id = _request()
    try:
        return _result(
            envelope(request_id, "complete", execute(operation, payload), [])
        )
    except ValueError as exc:
        return _error(str(exc).split(":", 1)[0], str(exc), request_id=request_id)


def slot_set_pose(**payload):
    return _call("set_pose", payload)


def slot_set_shape_keys(**payload):
    return _call("set_shape_keys", payload)


def slot_set_visibility(**payload):
    return _call("set_visibility", payload)


def slot_measure(**payload):
    return _call("measure", payload)


TOOLS = {
    "slot_"
    + name: {
        "fn": globals()["slot_" + name],
        "description": "Child-only typed operation: "
        + name
        + ". Evaluated measurements use world units. No keyframes are inserted.",
        "inputSchema": SCHEMAS[name],
        "annotations": {
            "readOnlyHint": name == "measure",
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    }
    for name in OPERATIONS
}

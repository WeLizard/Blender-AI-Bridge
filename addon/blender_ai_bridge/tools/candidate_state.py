# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit bounded native-mesh state and independent translation comparison.

No bpy import: the same pure verifier is used by the child and host. This is an
allowlist for one operation, not a universal Blender/RNA fingerprint.
"""
import copy
import hashlib
import json
import math
import struct

VERSION = "SUPPORTED_STATE_V1"
MAX_OBJECTS = 16
MAX_VERTICES = 20000
MAX_ELEMENTS = 80000
MAX_BYTES = 16 * 1024 * 1024
BUILTIN_ATTRIBUTES = {"position", ".edge_verts", ".corner_vert", ".corner_edge",
                      ".select_vert", ".select_edge", ".select_poly",
                      ".uv_select_vert", ".uv_select_edge", ".uv_select_face",
                      "sharp_face", "sharp_edge", "material_index", "normal", ".corner_normal"}
ATTRIBUTE_LAYOUT = {
    "position": ("FLOAT_VECTOR", {"POINT"}), ".edge_verts": ("INT32_2D", {"EDGE"}),
    ".corner_vert": ("INT", {"CORNER"}), ".corner_edge": ("INT", {"CORNER"}),
    ".select_vert": ("BOOLEAN", {"POINT"}), ".select_edge": ("BOOLEAN", {"EDGE"}),
    ".select_poly": ("BOOLEAN", {"FACE"}), ".uv_select_vert": ("BOOLEAN", {"CORNER"}),
    ".uv_select_edge": ("BOOLEAN", {"CORNER"}), ".uv_select_face": ("BOOLEAN", {"FACE"}),
    "sharp_face": ("BOOLEAN", {"FACE"}), "sharp_edge": ("BOOLEAN", {"EDGE"}),
    "material_index": ("INT", {"FACE"}), "normal": ("FLOAT_VECTOR", {"POINT", "CORNER"}),
    ".corner_normal": ("FLOAT_VECTOR", {"CORNER"}),
}


class Unsupported(ValueError):
    pass


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise Unsupported("Non-finite state is unsupported")
    return value


def delta(value):
    if (not isinstance(value, list) or len(value) != 3
            or any(type(v) not in (float, int) or abs(v) > 1000000 or not math.isfinite(v) for v in value)):
        raise ValueError("delta_xyz must contain three finite numbers within +/-1000000")
    return [float(v) for v in value]


def _f32(value):
    # Blender location properties store IEEE float32. No rounding is applied to
    # observed state; only the expected result of assigning the requested sum.
    return struct.unpack("f", struct.pack("f", value))[0]


def expected_translation(before, target, delta_xyz):
    change = delta(delta_xyz)
    result = copy.deepcopy(before)
    matches = [o for o in result["objects"] if o["name"] == target]
    if len(matches) != 1:
        raise ValueError("Target must identify exactly one supported mesh")
    obj = matches[0]
    obj["location"] = [_f32(a + b) for a, b in zip(obj["location"], change)]
    for i in range(3):
        obj["matrix_world"][i][3] = obj["location"][i]
    return result


def metrics(state, target):
    obj = next(o for o in state["objects"] if o["name"] == target)
    matrix = obj["matrix_world"]
    points = [[sum(matrix[i][j] * co[j] for j in range(3)) + matrix[i][3]
               for i in range(3)] for co in obj["vertices"]]
    return {"location": obj["location"], "vertex_count": len(points),
            "edge_count": len(obj["edges"]), "polygon_count": len(obj["polygons"]),
            "aabb_min": [min(p[i] for p in points) for i in range(3)] if points else None,
            "aabb_max": [max(p[i] for p in points) for i in range(3)] if points else None,
            "world_vertices_sha256": digest(points)}


def verify_translation(before, after, target, delta_xyz):
    expected = expected_translation(before, target, delta_xyz)
    same = encoded(expected) == encoded(after)
    protected = copy.deepcopy(after)
    original_target = next(o for o in before["objects"] if o["name"] == target)
    actual_target = next(o for o in protected["objects"] if o["name"] == target)
    actual_target["location"] = original_target["location"]
    for i in range(3):
        actual_target["matrix_world"][i][3] = original_target["matrix_world"][i][3]
    protected_same = encoded(before) == encoded(protected)
    return {"verified": same, "criteria": {"exact_expected_state": same,
            "protected_fields_unchanged": protected_same}, "supported_state_version": VERSION,
            "before_state_sha256": digest(before), "after_state_sha256": digest(after),
            "expected_state_sha256": digest(expected), "requested_delta_xyz": delta(delta_xyz),
            "actual_delta_xyz": [b - a for a, b in zip(metrics(before, target)["location"], metrics(after, target)["location"])],
            "before": metrics(before, target), "after": metrics(after, target)}


def _props(owner):
    return list(owner.keys())


def _native(owner, label):
    if owner.library or owner.override_library or owner.asset_data or _props(owner):
        raise Unsupported(label + ": linked/override/asset/custom properties unsupported")
    if getattr(owner, "animation_data", None):
        raise Unsupported(label + ": animation/drivers unsupported")


def _vector(value):
    return [finite(v) for v in value]


def sequencer(editor):
    """None and proven empty 5.2 native allocation have identical semantics."""
    if editor is None:
        return "empty"
    try:
        if list(editor.keys()):
            raise Unsupported("Sequencer custom properties unsupported")
    except TypeError:
        pass  # SequenceEditor RNA in 5.2 does not support IDProperties.
    if (editor.strips or editor.strips_all or editor.active_strip or editor.meta_stack):
        raise Unsupported("Sequencer strips/active strip/meta editing unsupported")
    channels = [[c.number, c.name, c.lock, c.mute] for c in editor.channels]
    if channels and channels != [[i, "Channel " + str(i), False, False] for i in range(129)]:
        raise Unsupported("Non-default empty sequencer channel state unsupported")
    return "empty"


def runtime_images(images):
    """Allow only empty native runtime viewer buffers; never access pixels."""
    allowed = {("Render Result", "RENDER_RESULT"), ("Viewer Node", "COMPOSITING")}
    for image in images:
        _native(image, image.name)
        if ((image.name, image.type) not in allowed or image.source != "VIEWER"
                or image.has_data or image.filepath or image.packed_file or image.packed_files):
            raise Unsupported("Image assets/nonempty runtime buffers unsupported")
    return "empty"


def collect(bpy):
    """Read all supported values on Blender's main thread; never repair state."""
    if len(bpy.data.scenes) != 1 or bpy.context.mode != "OBJECT":
        raise Unsupported("Exactly one scene in Object mode is required")
    scene = bpy.context.scene
    _native(scene, "scene")
    if (scene.world or scene.camera or getattr(scene, "compositing_node_group", None)
            or scene.rigidbody_world or len(scene.view_layers) != 1):
        raise Unsupported("World/camera/compositor/rigidbody/extra view layers unsupported")
    empty_sequencer = sequencer(scene.sequence_editor)
    empty_buffers = runtime_images(bpy.data.images)
    # Unmeasured influencing native IDs, including orphan external assets, are
    # refused rather than lost silently during a save/reopen roundtrip.
    for name in ("materials", "worlds", "node_groups", "textures", "libraries",
                 "actions", "armatures", "cameras", "lights", "curves", "hair_curves",
                 "metaballs", "lattices", "volumes", "speakers", "sounds", "movieclips", "texts"):
        if len(getattr(bpy.data, name, ())):
            raise Unsupported(name + " datablocks unsupported")
    objects = sorted(bpy.data.objects, key=lambda o: o.name)
    if not 1 <= len(objects) <= MAX_OBJECTS or len(scene.objects) != len(objects):
        raise Unsupported("Require 1..16 scene meshes without orphan objects")
    if len(bpy.data.meshes) != len(objects):
        raise Unsupported("Orphan/shared mesh datablocks unsupported")
    bpy.context.view_layer.update()
    measured = []
    total = 0
    for obj in objects:
        _native(obj, obj.name)
        if (obj.type != "MESH" or obj.parent or obj.children or obj.modifiers or obj.constraints
                or obj.vertex_groups or obj.instance_type != "NONE" or obj.rigid_body
                or obj.rigid_body_constraint or obj.particle_systems):
            raise Unsupported(obj.name + ": only independent plain meshes are supported")
        mesh = obj.data
        _native(mesh, mesh.name)
        if mesh.users != 1 or mesh.shape_keys or mesh.materials or mesh.uv_layers or mesh.color_attributes:
            raise Unsupported(obj.name + ": shared mesh/shape keys/materials/UV/colors unsupported")
        if mesh.has_custom_normals:
            raise Unsupported("Custom normals unsupported")
        if (tuple(obj.delta_location) != (0., 0., 0.) or tuple(obj.delta_scale) != (1., 1., 1.)
                or tuple(obj.delta_rotation_euler) != (0., 0., 0.)
                or tuple(obj.delta_rotation_quaternion) != (1., 0., 0., 0.)):
            raise Unsupported("Delta transforms unsupported")
        if not mesh.vertices or len(mesh.vertices) > MAX_VERTICES:
            raise Unsupported("Mesh vertex budget exceeded or empty mesh")
        total += len(mesh.vertices) + len(mesh.edges) + len(mesh.loops) + len(mesh.polygons)
        if total > MAX_ELEMENTS:
            raise Unsupported("Total measured geometry budget exceeded")
        attributes = []
        for attribute in sorted(mesh.attributes, key=lambda a: a.name):
            if attribute.name not in BUILTIN_ATTRIBUTES:
                raise Unsupported("Unsupported mesh attribute: " + attribute.name)
            kind, domains = ATTRIBUTE_LAYOUT[attribute.name]
            if attribute.data_type != kind or attribute.domain not in domains:
                raise Unsupported("Unsupported native attribute layout: " + attribute.name)
            values = []
            for item in attribute.data:
                if hasattr(item, "vector"):
                    values.append(_vector(item.vector))
                elif hasattr(item, "value"):
                    value = item.value
                    if type(value) in (int, bool):
                        values.append(value)
                    elif type(value) is float:
                        values.append(finite(value))
                    else:
                        values.append(list(value))
                else:
                    raise Unsupported("Unsupported native attribute storage")
            attributes.append([attribute.name, attribute.domain, attribute.data_type, values])
        measured.append({"name": obj.name, "location": _vector(obj.location),
            "matrix_world": [_vector(row) for row in obj.matrix_world],
            "vertices": [_vector(v.co) for v in mesh.vertices],
            "edges": [list(e.vertices) for e in mesh.edges],
            "polygons": [list(p.vertices) for p in mesh.polygons],
            "protected": {"mesh": mesh.name, "rotation_mode": obj.rotation_mode,
                "rotation_euler": _vector(obj.rotation_euler),
                "rotation_quaternion": _vector(obj.rotation_quaternion),
                "rotation_axis_angle": _vector(obj.rotation_axis_angle), "scale": _vector(obj.scale),
                "matrix_parent_inverse": [_vector(row) for row in obj.matrix_parent_inverse],
                "collections": sorted(c.name for c in obj.users_collection),
                "hide_viewport": obj.hide_viewport, "hide_render": obj.hide_render,
                "hide_select": obj.hide_select, "hidden": obj.hide_get(),
                "selected": obj.select_get(), "display_type": obj.display_type,
                "color": _vector(obj.color), "show_in_front": obj.show_in_front,
                "lock_location": list(obj.lock_location), "lock_rotation": list(obj.lock_rotation),
                "lock_scale": list(obj.lock_scale), "attributes": attributes,
                "vertex_flags": [[v.select, v.hide] for v in mesh.vertices],
                "edge_flags": [[e.select, e.hide, e.use_seam, e.use_edge_sharp] for e in mesh.edges],
                "polygon_flags": [[p.select, p.hide, p.use_smooth, p.material_index] for p in mesh.polygons],
                "loops": [[l.vertex_index, l.edge_index] for l in mesh.loops]}})
    collections = []
    for coll in [scene.collection, *sorted(bpy.data.collections, key=lambda c: c.name)]:
        _native(coll, coll.name)
        if coll.instance_offset.length != 0:
            raise Unsupported("Collection instance offsets unsupported")
        collections.append({"name": coll.name, "children": sorted(c.name for c in coll.children),
            "objects": sorted(o.name for o in coll.objects), "hide_viewport": coll.hide_viewport,
            "hide_render": coll.hide_render, "hide_select": coll.hide_select})
    def layers(layer):
        return [layer.name, layer.exclude, layer.hide_viewport, layer.holdout,
                layer.indirect_only, [layers(c) for c in layer.children]]
    unit = scene.unit_settings
    result = {"version": VERSION, "objects": measured, "collections": collections,
        "scene": {"name": scene.name, "frame": scene.frame_current,
            "sequencer": empty_sequencer,
            "runtime_image_buffers": empty_buffers,
            "subframe": finite(scene.frame_subframe), "frame_start": scene.frame_start,
            "frame_end": scene.frame_end, "frame_step": scene.frame_step,
            "units": {key: getattr(unit, key) for key in ("system", "system_rotation", "scale_length",
                "length_unit", "mass_unit", "time_unit", "temperature_unit", "use_separate")},
            "active": bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None,
            "layer": layers(bpy.context.view_layer.layer_collection)}}
    if len(encoded(result)) > MAX_BYTES:
        raise Unsupported("Measured-state byte budget exceeded")
    return result

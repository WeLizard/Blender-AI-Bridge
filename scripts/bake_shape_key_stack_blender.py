"""Bake the audited WIP_head stack into an independent skinned morph mesh.

Run in a disposable background Blender process (5.2), one process at a time::

  blender --background --factory-startup --disable-autoexec input.blend \
    --python-exit-code 1 --python bake_shape_key_stack_blender.py -- \
    --object WIP_head --output-blend F:/Projects/BlenderWork/new-face.blend \
    --report F:/Projects/BlenderWork/new-face.json

Without --output-blend this validates the full bake, then discards the clone.
No file is written without an explicit output argument; existing files and the
input file are never overwritten. Outputs must be under F:/Projects/BlenderWork.
The source object and its mesh, keys, modifier flags and rig are never edited.

This deliberately supports only the audited relative-key WIP_head stack:
Armature, Capture Rest Geometry (Geometry Nodes), Subsurf, Smooth. Evaluation
uses current viewport settings and current frame, with Armature removed from an
isolated evaluation copy. The dense result retains one original Armature after
the baked geometry. Actions/drivers are not transferred to the new shape keys.
Nonlinear combinations of morphs and posed equivalence across reordered skinning
and subdivision require separate motion validation. Topology/UV/material/weight
and interpolated random provenance signatures must agree for EVERY key.
"""

import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import uuid

import bpy


WORK_ROOT = Path("F:/Projects/BlenderWork")
EXPECTED_STACK = ("ARMATURE", "NODES", "SUBSURF", "SMOOTH")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def output_path(value, suffix):
    if not value:
        return None
    path = Path(value).resolve()
    root = WORK_ROOT.resolve()
    require(path.is_relative_to(root), f"Output must be under {root}: {path}")
    require(path.suffix.lower() == suffix, f"Output must end in {suffix}: {path}")
    require(not path.exists(), f"Refusing to overwrite existing output: {path}")
    if bpy.data.filepath:
        require(path != Path(bpy.data.filepath).resolve(), "Refusing to overwrite input")
    require(path.parent.is_dir(), f"Output parent does not exist: {path.parent}")
    return path


def bulk(items, prop, width, kind="f"):
    data = array(kind, [0]) * (len(items) * width)
    items.foreach_get(prop, data)
    return data


def digest_parts(*parts):
    result = hashlib.sha256()
    for part in parts:
        result.update(struct.pack("<Q", len(part)))
        result.update(part)
    return result.hexdigest()


def finite(data, label):
    require(all(math.isfinite(float(x)) for x in data), f"Nonfinite {label}")


def mesh_signature(mesh, provenance, group_count, bone_groups):
    coords = bulk(mesh.vertices, "co", 3)
    finite(coords, "vertex coordinates")
    topology = digest_parts(
        struct.pack("<4Q", len(mesh.vertices), len(mesh.edges), len(mesh.loops),
                    len(mesh.polygons)),
        bulk(mesh.edges, "vertices", 2, "i").tobytes(),
        bulk(mesh.loops, "vertex_index", 1, "i").tobytes(),
        bulk(mesh.polygons, "loop_start", 1, "i").tobytes(),
        bulk(mesh.polygons, "loop_total", 1, "i").tobytes(),
    )
    uv_layers = {}
    require(len(mesh.uv_layers) > 0, "Missing evaluated UV layers")
    for layer in mesh.uv_layers:
        require(len(layer.data) == len(mesh.loops), f"Incomplete UV layer {layer.name}")
        uv = bulk(layer.data, "uv", 2)
        finite(uv, f"UV coordinates in {layer.name}")
        uv_layers[layer.name] = hashlib.sha256(uv.tobytes()).hexdigest()
    attr = mesh.attributes.get(provenance)
    require(attr is not None and attr.domain == "POINT" and
            attr.data_type == "FLOAT_VECTOR", "Lost vertex-order provenance attribute")
    prov = bulk(attr.data, "vector", 3)
    finite(prov, "vertex-order provenance")
    weights = hashlib.sha256()
    for vertex in mesh.vertices:
        assignments = sorted((item.group, item.weight) for item in vertex.groups)
        require(all(0 <= group < group_count and math.isfinite(weight) and weight >= 0
                    for group, weight in assignments), "Invalid evaluated vertex weights")
        require(any(group in bone_groups and weight > 0 for group, weight in assignments),
                f"Vertex {vertex.index} has no positive deform-bone weight")
        weights.update(struct.pack("<I", len(assignments)))
        for group, weight in assignments:
            weights.update(struct.pack("<If", group, weight))
    materials = [material.name_full if material else None for material in mesh.materials]
    material_ids = bulk(mesh.polygons, "material_index", 1, "i")
    require(all(0 <= index < len(materials) for index in material_ids),
            "Evaluated polygon has invalid material slot")
    return coords, {
        "vertices": len(mesh.vertices), "edges": len(mesh.edges),
        "polygons": len(mesh.polygons), "loops": len(mesh.loops),
        "topology_sha256": topology,
        "provenance_sha256": hashlib.sha256(prov.tobytes()).hexdigest(),
        "uv_layers": uv_layers, "materials": materials,
        "material_indices_sha256": hashlib.sha256(material_ids.tobytes()).hexdigest(),
        "weights_sha256": weights.hexdigest(),
        "weighted_vertices": len(mesh.vertices),
    }


def check_source(source, expected_count, clone_name):
    require(source is not None and source.type == "MESH", "Source must be a mesh")
    require(source.name == "WIP_head", "Only the audited WIP_head is supported")
    require(source.mode == "OBJECT", "Source must be in Object Mode")
    require(source.name in bpy.context.view_layer.objects, "Source is outside active view layer")
    require(bpy.data.objects.get(clone_name) is None, f"Object already exists: {clone_name}")
    require(tuple(mod.type for mod in source.modifiers) == EXPECTED_STACK,
            "Unsupported modifier stack; expected Armature, Nodes, Subsurf, Smooth")
    armature, nodes, subdivision, smooth = source.modifiers
    require(nodes.name == "Capture Rest Geometry" and nodes.node_group is not None,
            "Only Capture Rest Geometry node modifier is supported")
    require(subdivision.levels == subdivision.render_levels == 2,
            "Expected audited subdivision level 2 in viewport and render")
    require(all(mod.show_viewport and mod.show_render for mod in source.modifiers),
            "Viewport and render modifier visibility must both be enabled")
    require(armature.object is not None and armature.object.type == "ARMATURE",
            "Missing Armature modifier target")
    require(armature.use_vertex_groups and not armature.use_bone_envelopes,
            "Only vertex-group skinning without bone envelopes is supported")
    keys = source.data.shape_keys
    require(keys is not None and keys.use_relative, "Relative shape keys are required")
    require(len(keys.key_blocks) == expected_count,
            f"Expected {expected_count} shape keys, got {len(keys.key_blocks)}")
    blocks = list(keys.key_blocks)
    require(blocks[0].name == "Basis", "First shape key must be Basis")
    require(len({block.name for block in blocks}) == len(blocks), "Duplicate key names")
    require(all(not block.vertex_group for block in blocks),
            "Masked shape keys need separate baking of mask weights; refusing double masking")
    require(all(block.relative_key == blocks[0] for block in blocks),
            "Only shape keys relative to Basis are supported")
    require(len(source.data.uv_layers) > 0, "Source has no UV layers")
    require(len(source.vertex_groups) > 0, "Source has no vertex groups")
    require(len(source.material_slots) > 0, "Source has no material slots")
    # Modifier/transform drivers may depend on object identity. A copied object
    # without those drivers cannot safely stand in for their evaluated result.
    animation = source.animation_data
    require(animation is None or (animation.action is None and not animation.drivers and
                                   not any(not track.mute for track in animation.nla_tracks)),
            "Source object animation/drivers require an explicit evaluated-state policy")
    bone_names = {bone.name for bone in armature.object.data.bones if bone.use_deform}
    bone_groups = {group.index for group in source.vertex_groups if group.name in bone_names}
    require(bool(bone_groups), "No vertex groups match deforming rig bones")
    return blocks, bone_groups


def max_matrix_error(a, b):
    return max(abs(a[row][col] - b[row][col]) for row in range(4) for col in range(4))


def bake(source, clone_name="WIP_head_EXPORT", expected_count=54):
    """Return (clone, report). On failure remove all created objects and meshes."""
    blocks, bone_groups = check_source(source, expected_count, clone_name)
    bpy.context.view_layer.update()
    original_world = source.matrix_world.copy()
    original_basis = source.matrix_basis.copy()
    original_parent_inverse = source.matrix_parent_inverse.copy()
    original_key_names = [block.name for block in blocks]
    source_mesh = source.data
    temp = None
    temp_mesh = None
    dense = None
    clone = None
    success = False
    provenance = "_bake_order_" + uuid.uuid4().hex
    try:
        temp = source.copy()
        temp.name = "_shape_bake_evaluation_" + uuid.uuid4().hex
        temp_mesh = source_mesh.copy()
        temp.data = temp_mesh
        bpy.context.scene.collection.objects.link(temp)
        temp.animation_data_clear()
        temp.shape_key_clear()
        temp.modifiers.remove(temp.modifiers[0])
        temp.hide_set(False)
        temp.hide_viewport = False
        temp.hide_render = True
        temp.matrix_parent_inverse = original_parent_inverse
        temp.matrix_basis = original_basis
        attr = temp_mesh.attributes.new(provenance, "FLOAT_VECTOR", "POINT")
        # Three independent, reproducible values per input vertex are carried
        # through Geometry Nodes/Subsurf. Checking their entire ordered output
        # rejects permutations even if connectivity alone cannot distinguish them.
        values = array("f")
        for index in range(len(temp_mesh.vertices)):
            raw = hashlib.sha256(struct.pack("<Q", index)).digest()
            values.extend(word / 4294967295 for word in struct.unpack("<III", raw[:12]))
        attr.data.foreach_set("vector", values)
        reference = None
        key_results = []
        for index, block in enumerate(blocks):
            coords = bulk(block.data, "co", 3)
            finite(coords, f"source shape {block.name}")
            temp_mesh.vertices.foreach_set("co", coords)
            temp_mesh.update()
            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()
            evaluated = temp.evaluated_get(depsgraph)
            mesh = evaluated.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
            try:
                result_coords, signature = mesh_signature(
                    mesh, provenance, len(source.vertex_groups), bone_groups)
                require(signature["uv_layers"].keys() ==
                        {layer.name for layer in source_mesh.uv_layers},
                        f"Lost/added UV layers in {block.name}")
                require(signature["materials"] ==
                        [slot.material.name_full if slot.material else None
                         for slot in source.material_slots],
                        f"Material mapping differs from source in {block.name}")
                if index == 0:
                    reference = signature
                    dense = bpy.data.meshes.new_from_object(
                        evaluated, preserve_all_data_layers=True, depsgraph=depsgraph)
                    dense.name = clone_name + "_Mesh"
                    require(dense.shape_keys is None, "Evaluated mesh unexpectedly retains keys")
                    dense.attributes.remove(dense.attributes[provenance])
                    clone = source.copy()
                    clone.name = clone_name
                    clone.data = dense
                    clone.animation_data_clear()
                    bpy.context.scene.collection.objects.link(clone)
                    for modifier in list(clone.modifiers)[1:]:
                        clone.modifiers.remove(modifier)
                    clone.matrix_parent_inverse = original_parent_inverse
                    clone.matrix_basis = original_basis
                    clone.show_only_shape_key = False
                    clone.active_shape_key_index = 0
                    clone["shape_key_bake_source"] = source.name
                    clone["shape_key_bake_frame"] = bpy.context.scene.frame_current
                else:
                    require(signature == reference,
                            f"Variable topology/order/UV/materials/weights at key {block.name}")
                key = clone.shape_key_add(name=block.name, from_mix=False)
                require(key.name == block.name, f"Shape key name mismatch: {block.name}")
                key.data.foreach_set("co", result_coords)
                key.slider_min = block.slider_min
                key.slider_max = block.slider_max
                key.interpolation = block.interpolation
                key.mute = block.mute
                key.value = 0.0
                key_results.append({"name": block.name,
                                    "coordinates_sha256": hashlib.sha256(
                                        result_coords.tobytes()).hexdigest()})
                print("BAKE_KEY " + json.dumps({"index": index, "name": block.name}), flush=True)
            finally:
                evaluated.to_mesh_clear()
        require([key.name for key in clone.data.shape_keys.key_blocks] == original_key_names,
                "Final shape-key names/order do not match source")
        require(source.data == source_mesh and
                [key.name for key in source.data.shape_keys.key_blocks] == original_key_names,
                "Source mesh or keys unexpectedly changed")
        require(len(clone.modifiers) == 1 and clone.modifiers[0].type == "ARMATURE",
                "Final clone must have exactly one Armature modifier")
        require(clone.parent == source.parent and clone.parent_type == source.parent_type and
                clone.parent_bone == source.parent_bone, "Clone parenting mismatch")
        bpy.context.view_layer.update()
        require(max_matrix_error(clone.matrix_world, original_world) < 1e-6,
                "Clone world transform differs from source")
        require(max_matrix_error(source.matrix_world, original_world) < 1e-6,
                "Source world transform changed during bake")
        report = {
            "status": "validated", "blender_version": bpy.app.version_string,
            "source_file": bpy.data.filepath, "source_object": source.name,
            "clone_object": clone.name, "frame": bpy.context.scene.frame_current,
            "source_vertices": len(source_mesh.vertices), "shape_key_count": len(blocks),
            "key_names": original_key_names, "keys": key_results,
            "geometry": reference,
            "armature": clone.modifiers[0].object.name,
            "parent": clone.parent.name if clone.parent else None,
            "matrix_world": [list(row) for row in clone.matrix_world],
            "limitations": [
                "Current viewport modifier settings/frame only; audited WIP_head stack only.",
                "Source preserved in scene; export clone explicitly to avoid duplicate geometry.",
                "New morph values start at zero; no source shape actions/drivers transferred.",
                "Combined morphs and posed equivalence require separate motion validation.",
            ],
        }
        success = True
        return clone, report
    finally:
        if temp is not None:
            bpy.data.objects.remove(temp, do_unlink=True)
        if temp_mesh is not None and temp_mesh.users == 0:
            bpy.data.meshes.remove(temp_mesh)
        if not success:
            if clone is not None:
                bpy.data.objects.remove(clone, do_unlink=True)
            if dense is not None and dense.users == 0:
                bpy.data.meshes.remove(dense)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--object", default="WIP_head")
    parser.add_argument("--clone-name", default="WIP_head_EXPORT")
    parser.add_argument("--expect-key-count", type=int, default=54)
    parser.add_argument("--output-blend")
    parser.add_argument("--report")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    require(args.expect_key_count > 1, "At least Basis and one expression are required")
    blend_path = output_path(args.output_blend, ".blend")
    report_path = output_path(args.report, ".json")
    clone = None
    try:
        clone, report = bake(bpy.data.objects.get(args.object), args.clone_name, args.expect_key_count)
        if blend_path:
            require(not blend_path.exists(), "Output appeared during bake; refusing overwrite")
            bpy.ops.wm.save_as_mainfile(filepath=str(blend_path), copy=True, check_existing=True)
            require(blend_path.is_file() and blend_path.stat().st_size > 0, "Blend was not saved")
            report["output_blend"] = str(blend_path)
        else:
            report["dry_run"] = True
        if report_path:
            with report_path.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        print("RESULT " + json.dumps(report, ensure_ascii=False, allow_nan=False), flush=True)
    finally:
        # The saved COPY contains the clone; the running source session remains clean.
        if clone is not None:
            mesh = clone.data
            bpy.data.objects.remove(clone, do_unlink=True)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)


if __name__ == "__main__":
    main()

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for read-only skin queries (BAB-51): inspect_vertex_weights,
inspect_weight_asymmetry, inspect_bone_weight_zone, check_weights non-deform weights and the
inspect_deformation region filter; BAB-35: hard weight steps, detached weight islands and
rest-vs-pose edge/face stretch; BAB-35/36 heatmap passes of render_diagnostic_pass.

A symmetric tube is skinned to spine / thigh.l / thigh.r with planted defects: one asymmetric
vertex pair, a thigh.l weight leaking far up the body, a center vertex weighted to thigh.l only,
and a weighted non-deform control group. Calls go through the real registry as a ``reader``
principal (no write lease), and the scene must be byte-for-byte unchanged afterwards.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/skin_query_blender.py
"""
import json
import math
import sys
import time
from pathlib import Path

import bmesh
import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))

import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import principal_auth, server  # noqa: E402
from blender_ai_bridge import tools  # noqa: E402

CHECKS = {}
REPORT = {}


def check(name, ok, detail=None):
    CHECKS[name] = bool(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {str(detail)[:600]}"), flush=True)


def call(reader, name, arguments):
    with principal_auth.scope(reader):
        result = tools.call_tool(name, arguments)
    payload = result.get("structuredContent")
    if payload is None:
        payload = json.loads(result["content"][0]["text"])
    return result, payload


def tube(name, rings, segments, radius=0.2, z0=0.0, z1=1.6):
    bm = bmesh.new()
    for k in range(rings + 1):
        z = z0 + (z1 - z0) * k / rings
        for s in range(segments):
            a = 2 * math.pi * s / segments
            bm.verts.new((radius * math.cos(a), radius * math.sin(a), z))
    bm.verts.ensure_lookup_table()
    for k in range(rings):
        for s in range(segments):
            a, b = k * segments + s, k * segments + (s + 1) % segments
            bm.faces.new((bm.verts[a], bm.verts[b], bm.verts[b + segments], bm.verts[a + segments]))
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def fingerprint(obj):
    rows = []
    for v in obj.data.vertices:
        rows.append((tuple(round(c, 7) for c in v.co), v.select,
                     tuple(sorted((g.group, round(g.weight, 7)) for g in v.groups))))
    return hash((tuple(rows), tuple(g.name for g in obj.vertex_groups), obj.mode,
                 bpy.context.scene.frame_current, obj.find_armature().data.pose_position))


def build():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    scene = bpy.context.scene
    arm = bpy.data.armatures.new("Rig")
    rig = bpy.data.objects.new("Rig", arm)
    scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    spine = arm.edit_bones.new("spine"); spine.head, spine.tail = (0, 0, 0.8), (0, 0, 1.6)
    for side, x in (("l", 0.1), ("r", -0.1)):
        b = arm.edit_bones.new(f"thigh.{side}"); b.head, b.tail = (x, 0, 0.8), (x, 0, 0.0)
    ctrl = arm.edit_bones.new("ctrl_root"); ctrl.head, ctrl.tail = (0, 0, 0), (0, 0.3, 0); ctrl.use_deform = False
    bpy.ops.object.mode_set(mode="OBJECT")

    body = tube("Body", rings=16, segments=16)  # mirrored in X: segment s <-> (8 - s) mod 16; x = 0 at s = 4 and 12
    groups = {n: body.vertex_groups.new(name=n) for n in ("spine", "thigh.l", "thigh.r", "ctrl_root")}
    for v in body.data.vertices:
        x, z = v.co.x, v.co.z
        if z >= 0.8:
            groups["spine"].add([v.index], 1.0, "REPLACE")
        elif abs(x) < 1e-6:
            groups["thigh.l"].add([v.index], 0.5, "REPLACE")
            groups["thigh.r"].add([v.index], 0.5, "REPLACE")
        else:
            groups["thigh.l" if x > 0 else "thigh.r"].add([v.index], 1.0, "REPLACE")
    body.modifiers.new("Armature", "ARMATURE").object = rig
    body.parent = rig
    segs = 16

    def vid(ring, seg):
        return ring * segs + seg
    planted = {
        # ring 3 (z=0.3), segment 2 (+x side): weight split differs from its mirror segment 6
        "asym": vid(3, 2), "asym_mirror": vid(3, 6),
        # ring 14 (z=1.4), segment 1 (+x): thigh.l leaks far up the torso
        "leak": vid(14, 1), "leak_mirror": vid(14, 7),
        # ring 12 (z=1.2), segment 4 (x=0 center): only thigh.l, no thigh.r counterpart
        "center": vid(12, 4),
        "ctrl": vid(0, 0),
    }
    groups["thigh.l"].add([planted["asym"]], 0.6, "REPLACE")
    groups["spine"].add([planted["asym"]], 0.4, "REPLACE")
    groups["spine"].add([planted["leak"]], 0.7, "REPLACE")
    groups["thigh.l"].add([planted["leak"]], 0.3, "REPLACE")
    groups["spine"].add([planted["center"]], 0.8, "REPLACE")
    groups["thigh.l"].add([planted["center"]], 0.2, "REPLACE")
    groups["ctrl_root"].add([planted["ctrl"]], 0.5, "REPLACE")
    bpy.context.view_layer.update()
    return rig, body, planted


def build_leg(rig):
    """Tube (21 rings x 12, z 0..2) with a smooth thigh.l -> spine falloff over z 0.6..1.0 plus a loose
    quad fully in thigh.l. Planted: a mid-falloff vertex jumped to thigh.l 1.0 (3 step edges >= 0.45,
    none hard) and a thigh.l 1.0 vertex high on the spine (4 hard edges, one detached island)."""
    leg = tube("Leg", rings=20, segments=12, z1=2.0)
    me = leg.data
    base = len(me.vertices)
    me.vertices.add(4)
    for k, co in enumerate(((2, 0, 0), (2.1, 0, 0), (2.1, 0.1, 0), (2, 0.1, 0))):
        me.vertices[base + k].co = co
    me.edges.add(4)
    for k in range(4):
        me.edges[len(me.edges) - 4 + k].vertices = (base + k, base + (k + 1) % 4)
    me.update()
    gl, gs = leg.vertex_groups.new(name="thigh.l"), leg.vertex_groups.new(name="spine")
    for v in me.vertices:
        if v.index >= base:
            gl.add([v.index], 1.0, "REPLACE")
            continue
        t = min(max((v.co.z - 0.6) / 0.4, 0.0), 1.0)
        w = 1.0 - t * t * (3 - 2 * t)
        if w > 0:
            gl.add([v.index], w, "REPLACE")
        if w < 1:
            gs.add([v.index], 1.0 - w, "REPLACE")
    step, island = 8 * 12 + 3, 15 * 12 + 3  # ring 8 (z=0.8, w=0.5) and ring 15 (z=1.5, w=0)
    gl.add([step, island], 1.0, "REPLACE")
    leg.modifiers.new("Armature", "ARMATURE").object = rig
    bpy.context.view_layer.update()
    return leg, {"step": step, "island": island, "button": base}


def colour_share(path):
    """Share of red-dominant and blue-dominant pixels of a PNG."""
    import numpy as np
    img = bpy.data.images.load(str(path))
    px = np.array(img.pixels[:]).reshape(-1, 4)[:, :3]
    bpy.data.images.remove(img)
    red = (px[:, 0] > 0.2) & (px[:, 0] > 2 * px[:, 1]) & (px[:, 0] > 2 * px[:, 2])
    blue = (px[:, 2] > 0.2) & (px[:, 2] > 2 * px[:, 0]) & (px[:, 2] > 2 * px[:, 1])
    return float(red.mean()), float(blue.mean())


def heat_state(objects):
    return [(o.name, o.hide_render, o.show_only_shape_key, o.active_shape_key_index,
             [a.name for a in o.data.color_attributes] if o.type == "MESH" else None,
             (o.data.color_attributes.active_color_name, o.data.color_attributes.default_color_name)
             if o.type == "MESH" else None) for o in objects]


def brute_stretch(rig, obj, tolerance):
    """Independent edge-ratio count with mathutils vectors (the tool uses numpy)."""
    def positions():
        bpy.context.view_layer.update()
        ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        me = ev.to_mesh()
        pts = [ev.matrix_world @ v.co for v in me.vertices]
        ev.to_mesh_clear()
        return pts
    rig.data.pose_position = "REST"
    rest = positions()
    rig.data.pose_position = "POSE"
    posed = positions()
    stretched = compressed = boundary = 0
    worst, worst_ratio = None, 0.0
    for e in obj.data.edges:
        i, j = e.vertices
        r = (posed[i] - posed[j]).length / (rest[i] - rest[j]).length
        if r > 1 + tolerance:
            stretched += 1
            boundary += sorted((i // 16, j // 16)) == [7, 8]
        elif r < 1 - tolerance:
            compressed += 1
        if r > worst_ratio:
            worst, worst_ratio = sorted((i, j)), r
    return {"stretched": stretched, "compressed": compressed, "max_ratio": round(worst_ratio, 3), "worst": worst,
            "boundary_stretched": boundary}


def main():
    blender_ai_bridge.register()
    server.start()
    try:
        reader = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("reader")["credential"])
        rig, body, planted = build()
        leg, leg_planted = build_leg(rig)
        listed = {t["name"]: t for t in tools.list_tools()}
        names = ("inspect_vertex_weights", "inspect_weight_asymmetry", "inspect_bone_weight_zone")
        check("tools_listed_read_only", all(n in listed and listed[n]["annotations"].get("readOnlyHint") for n in names))
        for v in body.data.vertices:
            v.select = v.index == planted["asym"]
        before = fingerprint(body)
        from blender_ai_bridge.tools import render
        revision_before = render._scene_revision()

        # 1. vertex weights + mirror pair
        res, out = call(reader, "inspect_vertex_weights", {"object": "Body", "vertices": [planted["leak"], planted["ctrl"]], "selected": True})
        check("vertex_weights_ok", not res.get("isError"), out)
        rows = {r["vertex"]: r for r in out.get("rows", [])}
        check("selected_added", planted["asym"] in rows and out.get("selected_total") == 1, out)
        asym = rows.get(planted["asym"], {})
        check("mirror_found", asym.get("mirror", {}).get("vertex") == planted["asym_mirror"], asym)
        check("mirror_diff", abs(asym.get("mirror", {}).get("diff", 0) - 0.8) < 1e-3, asym)
        delta = dict(asym.get("mirror", {}).get("delta", []))
        check("mirror_names_swapped", abs(delta.get("thigh.l", 0) + 0.4) < 1e-3 and abs(delta.get("spine", 0) - 0.4) < 1e-3, delta)
        check("non_deform_filtered", all(n != "ctrl_root" for n, _ in rows.get(planted["ctrl"], {}).get("weights", []))
              and len(rows.get(planted["ctrl"], {}).get("weights", [])) == 1, rows.get(planted["ctrl"]))
        check("source_mesh", out.get("source") == "mesh", out.get("source"))
        res, err = call(reader, "inspect_vertex_weights", {"object": "Body"})
        check("no_vertices_is_error", res.get("isError") and "NO_VERTICES" in json.dumps(err), err)
        res, err = call(reader, "inspect_vertex_weights", {"object": "Body", "vertices": [99999]})
        check("out_of_range_is_error", res.get("isError"), err)
        res, err = call(reader, "inspect_vertex_weights", {"object": "Body", "bogus": 1})
        check("schema_rejects_extra", res.get("isError") and "additional_property" in json.dumps(err), err)

        # 2. asymmetry
        res, out = call(reader, "inspect_weight_asymmetry", {"object": "Body", "threshold": 0.2})
        check("asym_ok", not res.get("isError"), out)
        top = {t["vertex"] for t in out.get("top", [])}
        check("asym_finds_planted", {planted["asym"], planted["leak"], planted["center"]} <= top, out.get("top"))
        check("asym_count_exact", out.get("asymmetric") == 3, out.get("asymmetric"))
        check("asym_all_paired", out.get("unpaired", {}).get("count") == 0
              and out.get("unmatched_other_side", {}).get("count") == 0, out)
        groups = {g["group"]: g for g in out.get("by_group", [])}
        check("asym_by_group", groups.get("thigh.l", {}).get("vertices") == 3, out.get("by_group"))
        bins = {round(b["from"], 1): b["vertices"] for b in out.get("by_height", {}).get("bins", [])}
        check("asym_by_height", len(bins) == 3 and sum(bins.values()) == 3 and min(bins) < 0.4 < 1.1 < max(bins), bins)
        center_row = next((t for t in out.get("top", []) if t["vertex"] == planted["center"]), {})
        check("center_compared_with_itself", center_row.get("mirror") == planted["center"]
              and abs(center_row.get("diff", 0) - 0.4) < 1e-3, center_row)
        res, out2 = call(reader, "inspect_weight_asymmetry", {"object": "Body", "threshold": 0.2, "groups": ["spine"]})
        check("asym_groups_filter", out2.get("groups_filter") == ["spine"] and out2.get("asymmetric") == 2, out2.get("asymmetric"))
        res, out3 = call(reader, "inspect_weight_asymmetry", {"object": "Body", "threshold": 0.9})
        check("asym_threshold", out3.get("asymmetric") == 0, out3.get("asymmetric"))

        # 3. bone zone
        res, out = call(reader, "inspect_bone_weight_zone", {"object": "Body", "bone": "thigh.l", "top_n": 3,
                                                              "sphere": {"center": [0.1, 0, 0.4], "radius": 0.6}})
        check("zone_ok", not res.get("isError"), out)
        far = out.get("distance_to_bone", {}).get("farthest", [])
        check("zone_farthest_is_leak", far and far[0]["vertex"] == planted["leak"], far)
        region = out.get("region", {})
        check("zone_outside_sphere", planted["leak"] in [r["vertex"] for r in region.get("outside_top", [])], region)
        check("zone_counts", out.get("max", {}).get("weight") == 1.0 and out.get("vertices", 0) > 50, out)
        mirror = out.get("mirror", {})
        check("zone_mirror", mirror.get("bone") == "thigh.r" and mirror.get("centroid_mirror_offset", 0) > 0.001, mirror)
        res, out = call(reader, "inspect_bone_weight_zone", {"object": "Body", "bone": "thigh.l",
                                                              "box": {"min": [-1, -1, -0.1], "max": [1, 1, 0.85]}})
        check("zone_box", out.get("region", {}).get("outside") == 2, out.get("region"))
        res, err = call(reader, "inspect_bone_weight_zone", {"object": "Body", "bone": "nope"})
        check("zone_missing_group_error", res.get("isError"), err)

        # 3b. hard steps and detached islands of one bone (BAB-35)
        leg_before = fingerprint(leg)
        res, out = call(reader, "inspect_bone_weight_zone", {"object": "Leg", "bone": "thigh.l", "step_threshold": 0.45,
                                                              "compare_mirror": False})
        steps, islands = out.get("steps", {}), out.get("islands", {})
        check("steps_count", steps.get("edges") == 7 and steps.get("hard_edges") == 4 and steps.get("max_step") == 1.0, steps)
        check("steps_top_is_island_vertex", steps.get("top") and leg_planted["island"] in steps["top"][0]["vertices"]
              and steps["top"][0]["step"] == 1.0, steps.get("top"))
        check("steps_mid_falloff", any(leg_planted["step"] in t["vertices"] and abs(t["step"] - 0.5) < 1e-3
                                       for t in steps.get("top", [])), steps.get("top"))
        check("islands_detached", islands.get("detached") == 1 and islands.get("detached_vertices") == 1
              and islands.get("top", [{}])[0].get("vertex") == leg_planted["island"], islands)
        check("islands_loose_part_not_detached", islands.get("parts_with_weight") == 2 and islands.get("islands") == 3, islands)
        res, out = call(reader, "inspect_bone_weight_zone", {"object": "Leg", "bone": "spine", "compare_mirror": False})
        check("steps_clean_group", out.get("steps", {}).get("edges") == 0 and out.get("islands", {}).get("detached") == 0, out)
        res, out = call(reader, "inspect_bone_weight_zone", {"object": "Leg", "bone": "thigh.l", "steps": False, "islands": False})
        check("steps_islands_optional", "steps" not in out and "islands" not in out, sorted(out))

        # 4b. check_weights: the same signatures for every group, only on request
        res, out = call(reader, "check_weights", {"objects": ["Leg"], "steps": True, "islands": True, "step_threshold": 0.45})
        item = (out.get("objects") or [{}])[0]
        ws, wi = item.get("weight_steps", {}), item.get("weight_islands", {})
        check("check_weights_steps", ws.get("groups_with_steps") == 1 and ws.get("edges") == 7 and ws.get("hard_edges") == 4
              and ws.get("groups", [{}])[0].get("group") == "thigh.l", ws)
        check("check_weights_islands", wi.get("groups_with_detached") == 1 and wi.get("detached_islands") == 1
              and wi.get("groups", [{}])[0].get("top", [{}])[0].get("vertex") == leg_planted["island"], wi)
        res, out = call(reader, "check_weights", {"objects": ["Leg"]})
        item = (out.get("objects") or [{}])[0]
        check("check_weights_topology_opt_in", "weight_steps" not in item and "weight_islands" not in item, sorted(item))
        check("leg_unchanged", fingerprint(leg) == leg_before)

        # 4. check_weights reports weight carried by a non-deform group
        res, out = call(reader, "check_weights", {"objects": ["Body"]})
        carried = (out.get("objects") or [{}])[0].get("weighted_non_deform_groups", [])
        check("non_deform_weights", carried == [{"group": "ctrl_root", "kind": "non_deform_bone", "vertices": 1, "max_weight": 0.5}], carried)

        # read-only: nothing changed
        check("scene_unchanged", fingerprint(body) == before and render._scene_revision() == revision_before)

        # Edit Mode: selection and weights come from the edit mesh
        bpy.context.view_layer.objects.active = body
        bpy.ops.object.mode_set(mode="EDIT")
        bm = bmesh.from_edit_mesh(body.data)
        for v in bm.verts:
            v.select = v.index == planted["leak"]
        bm.select_flush(False)
        res, out = call(reader, "inspect_vertex_weights", {"object": "Body", "selected": True})
        row = (out.get("rows") or [{}])[0]
        check("edit_mode_selection", out.get("source") == "edit_mesh" and row.get("vertex") == planted["leak"]
              and dict(row.get("weights", [])).get("thigh.l") == 0.3, out)
        check("edit_mode_kept", body.mode == "EDIT")
        res, edit_zone = call(reader, "inspect_bone_weight_zone", {"object": "Body", "bone": "thigh.l", "compare_mirror": False})
        bpy.ops.object.mode_set(mode="OBJECT")
        res, object_zone = call(reader, "inspect_bone_weight_zone", {"object": "Body", "bone": "thigh.l", "compare_mirror": False})
        check("edit_mode_steps_match", edit_zone.get("source") == "edit_mesh"
              and edit_zone.get("steps") == object_zone.get("steps") and edit_zone.get("islands") == object_zone.get("islands"),
              [edit_zone.get("steps", {}).get("edges"), object_zone.get("steps", {}).get("edges")])

        # 5. inspect_deformation region (its frame/pose switches are restored; tested directly, it needs a lease)
        pb = rig.pose.bones["thigh.l"]
        pb.rotation_mode = "XYZ"
        pb.rotation_euler = (math.radians(40), 0, 0)
        bpy.context.view_layer.update()
        from blender_ai_bridge.tools import deformation
        env = deformation.inspect_deformation("Rig", ["Body"], vertex_group="thigh.l", min_weight=0.5)
        data = env["structuredContent"]["data"]
        reg = data["meshes"][0]["region"]
        check("deformation_region", reg["vertices"] > 50 and reg["max_displacement"] > 0.1, reg)
        env = deformation.inspect_deformation("Rig", ["Body"], vertex_group="thigh.r", min_weight=0.9)
        reg = env["structuredContent"]["data"]["meshes"][0]["region"]
        check("deformation_region_unmoved", reg["max_displacement"] < 1e-6, reg)

        # 5b. stretch: the thigh.l / spine boundary (ring 7 -> 8) tears open when the thigh bends
        env = deformation.inspect_deformation("Rig", ["Body"], stretch=True, top_n=5)
        st = env["structuredContent"]["data"]["meshes"][0].get("stretch", {})
        top = (st.get("top_stretched") or [{}])[0]
        expected = brute_stretch(rig, body, 0.2)
        check("stretch_found", st.get("stretched_edges", 0) > 0 and st.get("max_ratio", 0) > 1.2, st)
        check("stretch_matches_brute_force", st.get("stretched_edges") == expected["stretched"]
              and st.get("compressed_edges") == expected["compressed"]
              and abs(st.get("max_ratio", 0) - expected["max_ratio"]) < 1e-3
              and sorted(top.get("vertices", [])) == expected["worst"], [st.get("stretched_edges"), st.get("max_ratio"), top, expected])
        check("stretch_boundary_ring", expected["boundary_stretched"] > 0, expected)
        by_bone = {r["bone"]: r for r in st.get("by_bone", [])}
        check("stretch_by_bone", by_bone.get("thigh.l", {}).get("stretched", 0) > 0
              and sum(r["stretched"] for r in by_bone.values()) == expected["stretched"], st.get("by_bone"))
        faces = st.get("faces", {})
        check("stretch_faces", faces.get("polygons") == 16 * 16 and faces.get("stretched", 0) > 0
              and faces.get("max_area_ratio", 0) > 1.44, faces)
        env = deformation.inspect_deformation("Rig", ["Body"], vertex_group="thigh.r", min_weight=0.9, stretch=True)
        st = env["structuredContent"]["data"]["meshes"][0].get("stretch", {})
        check("stretch_scoped_unmoved", st.get("scope") == "vertex_group" and st.get("stretched_edges") == 0
              and st.get("compressed_edges") == 0 and abs(st.get("max_ratio", 0) - 1.0) < 1e-6, st)
        check("stretch_pose_restored", rig.data.pose_position == "POSE" and bpy.context.scene.frame_current == 1)

        # outfit masks drop vertices from the evaluated mesh: switched off while measuring, then restored
        mask = body.modifiers.new("HideRightLeg", "MASK")
        mask.vertex_group = "thigh.r"
        mask.invert_vertex_group = True
        bpy.context.view_layer.update()
        env = deformation.inspect_deformation("Rig", ["Body"], vertex_group="thigh.l", min_weight=0.5, stretch=True)
        data = env["structuredContent"]["data"]
        mesh = data["meshes"][0]
        check("masks_ignored", data.get("masks_ignored") == ["Body/HideRightLeg"] and mesh["topology_match"]
              and mesh["region"].get("vertices", 0) > 50 and mesh.get("stretch", {}).get("stretched_edges", 0) > 0
              and mask.show_viewport, [data.get("masks_ignored"), mesh.get("region"), mask.show_viewport])
        env = deformation.inspect_deformation("Rig", ["Body"], vertex_group="thigh.l", ignore_masks=False)
        mesh = env["structuredContent"]["data"]["meshes"][0]
        check("masks_kept_on_request", mesh["region"].get("topology_match") is False and mask.show_viewport, mesh.get("region"))
        body.modifiers.remove(mask)

        # BAB-36: shape keys in the measured pose (driver from the thigh rotation, mask, relative chain, mute)
        body.shape_key_add(name="Basis", from_mix=False)
        knee = body.shape_key_add(name="knee_fix", from_mix=False)
        knee.vertex_group = "thigh.l"
        for v in body.data.vertices:
            if v.index // 16 == 3:
                knee.data[v.index].co.y += 0.01
        other = body.shape_key_add(name="other", from_mix=False)
        other.relative_key = knee
        for v in body.data.vertices:
            other.data[v.index].co = knee.data[v.index].co
            if v.index // 16 == 10:
                other.data[v.index].co.z += 0.02
        other.mute = True
        other.value = 1.0
        fcurve = knee.driver_add("value")
        fcurve.driver.type = "SUM"
        var = fcurve.driver.variables.new()
        var.type = "TRANSFORMS"
        var.targets[0].id = rig
        var.targets[0].bone_target = "thigh.l"
        var.targets[0].transform_type = "ROT_X"
        var.targets[0].transform_space = "LOCAL_SPACE"
        bpy.context.view_layer.update()
        env = deformation.inspect_deformation("Rig", ["Body"], shape_keys=True, top_n=3)
        sk = env["structuredContent"]["data"]["meshes"][0].get("shape_keys", {})
        keys = {k["name"]: k for k in sk.get("keys", [])}
        kf, ot = keys.get("knee_fix", {}), keys.get("other", {})
        check("shape_keys_listed", sk.get("key_count") == 2 and sk.get("reference_key") == "Basis" and set(keys) == {"knee_fix", "other"}, sk)
        check("shape_key_delta_masked", kf.get("moved_vertices") == 9 and abs(kf.get("max_delta", 0) - 0.01) < 1e-5
              and kf.get("vertex_group") == "thigh.l" and kf.get("relative_key") == "Basis", kf)
        check("shape_key_driven_value", kf.get("driver") == "active" and abs(kf.get("value", 0) - math.radians(40)) < 1e-3
              and abs(kf.get("applied_max", 0) - 0.01 * math.radians(40)) < 1e-5 and len(kf.get("top", [])) == 3
              and kf.get("bounds", {}).get("max", [0, 0, 0])[2] == 0.3, kf)
        check("shape_key_relative_and_mute", ot.get("relative_key") == "knee_fix" and ot.get("moved_vertices") == 16
              and ot.get("mute") and ot.get("applied_max") == 0.0 and "top" not in ot, ot)
        check("shape_keys_active_in_pose", [a["name"] for a in sk.get("active_in_pose", [])] == ["knee_fix"]
              and ot.get("driver") is None and sk.get("drivers", {}).get("active") == 1, sk.get("active_in_pose"))
        fcurve.mute = True
        env = deformation.inspect_deformation("Rig", ["Body"], shape_keys=True, shape_key_names=["knee_fix"])
        sk = env["structuredContent"]["data"]["meshes"][0].get("shape_keys", {})
        check("shape_key_muted_driver", sk.get("keys", [{}])[0].get("driver") == "muted"
              and sk.get("muted_drivers") == ["knee_fix"] and sk.get("drivers", {}).get("muted") == 1, sk)
        fcurve.mute = False
        env = deformation.inspect_deformation("Rig", ["Body"], shape_keys=True, vertex_group="spine", min_weight=0.9,
                                              shape_key_names=["other", "nope"])
        sk = env["structuredContent"]["data"]["meshes"][0].get("shape_keys", {})
        check("shape_keys_scoped", sk.get("scope") == "vertex_group" and [k["name"] for k in sk.get("keys", [])] == ["other"]
              and sk["keys"][0]["moved_vertices"] == 16 and "top" in sk["keys"][0] and sk.get("unknown_names") == ["nope"], sk)
        # BAB-35/36 heatmaps: weight ramp, rest->pose stretch, one shape key pinned alone; scene state returns
        from blender_ai_bridge.tools import diagnostic
        state_before, print_before = heat_state(bpy.context.scene.objects), fingerprint(body)
        env = deformation.inspect_deformation("Rig", ["Body"], stretch=True)
        measured = env["structuredContent"]["data"]["meshes"][0]["stretch"]
        started = time.perf_counter()
        heat = diagnostic.render_diagnostic_pass(["weight", "stretch", "shape_key"], 160, 160, "front", ["Body"],
                                                 vertex_group="thigh.l", shape_key="knee_fix")
        REPORT["heatmap_s"] = round(time.perf_counter() - started, 2)
        passes = {p["pass"]: p for p in heat["structuredContent"]["passes"]}
        weight, stretch, keyed = (passes.get(k, {}) for k in ("weight", "stretch", "shape_key"))
        w_red, w_blue = colour_share(weight["path"])
        s_red, s_blue = colour_share(stretch["path"])
        REPORT["heatmap_colours"] = {"weight": [w_red, w_blue], "stretch": [s_red, s_blue]}
        check("heat_weight", weight.get("detail", {}).get("objects", [{}])[0].get("weighted_vertices") == sum(
                  any(g.group == body.vertex_groups["thigh.l"].index and g.weight > 0 for g in v.groups)
                  for v in body.data.vertices)
              and w_red > 0.002 and w_blue > 0.02, [weight.get("detail"), w_red, w_blue])
        st = stretch.get("detail", {}).get("objects", [{}])[0]
        check("heat_stretch_matches_measure", abs(st.get("max_ratio", 0) - measured["max_ratio"]) < 2e-3
              and abs(st.get("min_ratio", 0) - measured["min_ratio"]) < 2e-3 and st.get("rigs") == ["Rig"]
              and s_red > 0.002, [st, measured.get("max_ratio"), measured.get("min_ratio"), s_red])
        ky = keyed.get("detail", {}).get("objects", [{}])[0]
        check("heat_shape_key", ky.get("moved_vertices") == 9 and abs(ky.get("max_delta_m", 0) - 0.01) < 1e-6
              and ky.get("vertex_group") == "thigh.l" and ky.get("relative_key") == "Basis", ky)
        check("heat_only_framed_and_restored", heat_state(bpy.context.scene.objects) == state_before
              and fingerprint(body) == print_before and not leg.hide_render, heat_state(bpy.context.scene.objects))
        # the pinned key alone keeps its vertex-group mask (what the shape_key pass relies on)
        body.active_shape_key_index, body.show_only_shape_key = 1, True
        rig.data.pose_position = "REST"
        bpy.context.view_layer.update()
        ev = body.evaluated_get(bpy.context.evaluated_depsgraph_get())
        moved = sum((ev.data.vertices[v.index].co - v.co).length > 1e-6 for v in body.data.vertices)
        body.show_only_shape_key, body.active_shape_key_index = False, 0
        rig.data.pose_position = "POSE"
        bpy.context.view_layer.update()
        check("pinned_key_respects_mask", moved == 9, moved)
        # an object whose hide_render is driven (outfit switch) stays hidden while the heatmap renders
        decoy = bpy.data.objects.new("Decoy", bpy.data.meshes.new("Decoy"))
        bpy.context.scene.collection.objects.link(decoy)
        decoy_driver = decoy.driver_add("hide_render")
        decoy_driver.driver.type = "SCRIPTED"
        decoy_driver.driver.expression = "0"
        seen = []

        def record(*_args):
            seen.append(bpy.data.objects["Decoy"].hide_render)
        bpy.app.handlers.render_pre.append(record)
        try:
            diagnostic.render_diagnostic_pass(["stretch"], 64, 64, "front", ["Body"])
        finally:
            bpy.app.handlers.render_pre.remove(record)
        check("heat_hides_driven_objects", seen == [True] and not decoy.hide_render and not decoy_driver.mute,
              [seen, decoy.hide_render, decoy_driver.mute])
        bpy.data.objects.remove(decoy)
        refused = []
        for kwargs in ({}, {"vertex_group": "nope"}):
            try:
                diagnostic.render_diagnostic_pass(["weight"], 64, 64, "front", ["Body"], **kwargs)
            except Exception as exc:  # ToolError
                refused.append(str(exc))
        check("heat_refuses_without_input", len(refused) == 2 and heat_state(bpy.context.scene.objects) == state_before,
              refused)
        body.shape_key_clear()
        pb.rotation_euler = (0, 0, 0)
        bpy.context.view_layer.update()
        env = deformation.inspect_deformation("Rig", ["Body"], stretch=True)
        st = env["structuredContent"]["data"]["meshes"][0].get("stretch", {})
        check("stretch_rest_pose_zero", st.get("stretched_edges") == 0 and st.get("compressed_edges") == 0, st)
        env = deformation.inspect_deformation("Rig", ["Body"])
        check("stretch_opt_in", "stretch" not in env["structuredContent"]["data"]["meshes"][0])

        # timing at character scale (~51k vertices)
        big = tube("BigBody", rings=200, segments=256)
        gl, gr, gs = (big.vertex_groups.new(name=n) for n in ("thigh.l", "thigh.r", "spine"))
        for v in big.data.vertices:
            (gs if v.co.z > 0.8 else gl if v.co.x > 0 else gr).add([v.index], 1.0, "REPLACE")
        big.modifiers.new("Armature", "ARMATURE").object = rig
        started = time.perf_counter()
        res, out = call(reader, "inspect_weight_asymmetry", {"object": "BigBody"})
        asym_s = time.perf_counter() - started
        started = time.perf_counter()
        call(reader, "inspect_bone_weight_zone", {"object": "BigBody", "bone": "thigh.l"})
        zone_s = time.perf_counter() - started
        started = time.perf_counter()
        res, cw = call(reader, "check_weights", {"objects": ["BigBody"], "steps": True, "islands": True})
        topology_s = time.perf_counter() - started
        big.parent = rig
        started = time.perf_counter()
        env = deformation.inspect_deformation("Rig", ["BigBody"], stretch=True)
        stretch_s = time.perf_counter() - started
        REPORT["timing_s"] = {"vertices": len(big.data.vertices), "asymmetry": round(asym_s, 2), "zone": round(zone_s, 2),
                              "check_weights_steps_islands": round(topology_s, 2), "stretch": round(stretch_s, 2),
                              "pairs_checked": out.get("pairs_checked"), "asymmetric": out.get("asymmetric")}
        check("character_scale_fast", asym_s < 10 and zone_s < 10 and topology_s < 10 and stretch_s < 10
              and not res.get("isError") and env.get("structuredContent", {}).get("status") == "complete", REPORT["timing_s"])
    finally:
        server.stop()
    REPORT["checks"] = CHECKS
    REPORT["ok"] = all(CHECKS.values())
    print("SKIN_QUERY_REPORT " + json.dumps(REPORT, default=str))
    if not REPORT["ok"]:
        raise SystemExit(1)


main()

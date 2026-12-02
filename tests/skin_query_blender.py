# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for read-only skin queries (BAB-51): inspect_vertex_weights,
inspect_weight_asymmetry, inspect_bone_weight_zone, check_weights non-deform weights and the
inspect_deformation region filter.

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


def main():
    blender_ai_bridge.register()
    server.start()
    try:
        reader = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("reader")["credential"])
        rig, body, planted = build()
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
        bpy.ops.object.mode_set(mode="OBJECT")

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
        pb.rotation_euler = (0, 0, 0)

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
        REPORT["timing_s"] = {"vertices": len(big.data.vertices), "asymmetry": round(asym_s, 2), "zone": round(zone_s, 2),
                              "pairs_checked": out.get("pairs_checked"), "asymmetric": out.get("asymmetric")}
        check("character_scale_fast", asym_s < 10 and zone_s < 10, REPORT["timing_s"])
    finally:
        server.stop()
    REPORT["checks"] = CHECKS
    REPORT["ok"] = all(CHECKS.values())
    print("SKIN_QUERY_REPORT " + json.dumps(REPORT, default=str))
    if not REPORT["ok"]:
        raise SystemExit(1)


main()

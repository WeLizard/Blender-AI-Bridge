"""Headless acceptance for garment tools: check_weights, garment_penetration, transfer_weights_robust, reload_bridge dry run.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/garment_blender.py
"""
import json
import math
import sys
from pathlib import Path

import bmesh
import bpy

ADDON = Path(__file__).resolve().parents[1] / "addon"
sys.path.insert(0, str(ADDON))


def tube(name, r_bottom, r_top, z0, z1, rings, segments=32, caps=False):
    bm = bmesh.new()
    for k in range(rings + 1):
        t = k / rings
        r, z = r_bottom + (r_top - r_bottom) * t, z0 + (z1 - z0) * t
        for s in range(segments):
            a = 2 * math.pi * s / segments
            bm.verts.new((r * math.cos(a), r * math.sin(a), z))
    bm.verts.ensure_lookup_table()
    for k in range(rings):
        for s in range(segments):
            a, b = k * segments + s, k * segments + (s + 1) % segments
            bm.faces.new((bm.verts[a], bm.verts[b], bm.verts[b + segments], bm.verts[a + segments]))
    if caps:
        bm.faces.new([bm.verts[s] for s in reversed(range(segments))])
        bm.faces.new([bm.verts[rings * segments + s] for s in range(segments)])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def main():
    from blender_ai_bridge.tools import garment, bridge_admin
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    checks = {}
    scene = bpy.context.scene

    arm = bpy.data.armatures.new("Rig")
    rig = bpy.data.objects.new("Rig", arm)
    scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode="EDIT")
    lower = arm.edit_bones.new("Lower"); lower.head, lower.tail = (0, 0, -1), (0, 0, 0)
    upper = arm.edit_bones.new("Upper"); upper.head, upper.tail = (0, 0, 0), (0, 0, 1); upper.parent = lower
    for side, x in (("L", 0.6), ("R", -0.6)):
        b = arm.edit_bones.new(f"Arm.{side}"); b.head, b.tail = (x, 0, 0.5), (x * 2, 0, 0.5)
    ctrl = arm.edit_bones.new("ctrl_root"); ctrl.head, ctrl.tail = (0, 0, -1.2), (0, 0.3, -1.2); ctrl.use_deform = False
    bpy.ops.object.mode_set(mode="OBJECT")

    body = tube("Body", 0.5, 0.5, -1.0, 1.0, 40, caps=True)
    gl, gu = body.vertex_groups.new(name="Lower"), body.vertex_groups.new(name="Upper")
    for v in body.data.vertices:
        t = min(1.0, max(0.0, (v.co.z + 0.4) / 0.8))
        t = t * t * (3 - 2 * t)
        if 1 - t > 0:
            gl.add([v.index], 1 - t, "REPLACE")
        if t > 0:
            gu.add([v.index], t, "REPLACE")
    body.modifiers.new("Armature", "ARMATURE").object = rig

    # flared skirt: top hugs the body (matched), the hem flares 0.15 m away (inpainted)
    skirt = tube("Skirt", 0.65, 0.52, -0.6, 0.6, 24)
    button = tube("Button", 0.05, 0.05, 0.0, 0.02, 1, segments=8)
    button.data.transform(__import__("mathutils").Matrix.Translation((0.9, 0, 0.3)))
    skirt.data.update()
    # join the far "button" into the skirt as a loose piece with no reliable match
    bpy.ops.object.select_all(action="DESELECT")
    skirt.select_set(True); button.select_set(True)
    bpy.context.view_layer.objects.active = skirt
    bpy.ops.object.join()

    dry = garment.transfer_weights_robust("Body", ["Skirt"], dry_run=True)
    t = dry["targets"][0]
    checks["dry_run_reports_matched_inpainted_loose"] = t["matched"] > 0 and t["inpainted"] > 0 and t["loose_pieces_nearest"] == 16
    checks["dry_run_writes_nothing"] = len(skirt.vertex_groups) == 0 and not any(m.type == "ARMATURE" for m in skirt.modifiers)

    out = garment.transfer_weights_robust("Body", ["Skirt"])
    checks["groups_written"] = {g.name for g in skirt.vertex_groups} == {"Lower", "Upper"}
    checks["armature_modifier_added"] = any(m.type == "ARMATURE" and m.object == rig for m in skirt.modifiers)
    cw = garment.check_weights(["Skirt"])
    checks["skirt_weights_clean"] = cw["objects"][0]["unweighted"]["count"] == 0 and cw["objects"][0]["unnormalized"]["count"] == 0
    idx_l = skirt.vertex_groups["Lower"].index

    def w(v, gi):
        return next((g.weight for g in v.groups if g.group == gi), 0.0)
    hem = [v for v in skirt.data.vertices if abs(v.co.z + 0.6) < 1e-4]
    top = [v for v in skirt.data.vertices if abs(v.co.z - 0.6) < 1e-4]
    checks["hem_inpainted_follows_lower"] = min(w(v, idx_l) for v in hem) > 0.9
    checks["top_follows_upper"] = max(w(v, idx_l) for v in top) < 0.1
    mid = [v for v in skirt.data.vertices if abs(v.co.z) < 0.03 and v.co.length < 0.8]
    checks["middle_blends"] = all(0.2 < w(v, idx_l) < 0.8 for v in mid) if mid else False
    REPORT["transfer"] = out

    # penetration: an unskinned sleeve sits outside at rest, the body bends through it at frame 10
    sleeve = tube("Sleeve", 0.53, 0.53, 0.2, 0.9, 10)
    inner = tube("Inner", 0.45, 0.45, -0.3, -0.1, 2)
    pb = rig.pose.bones["Upper"]
    pb.rotation_mode = "XYZ"
    scene.frame_set(1); pb.rotation_euler = (0, 0, 0); pb.keyframe_insert("rotation_euler", frame=1)
    pb.rotation_euler = (math.radians(50), 0, 0); pb.keyframe_insert("rotation_euler", frame=10)
    scene.frame_set(1)
    pen = garment.garment_penetration("Sleeve", "Body", frames=[10], max_distance=0.2)
    poses = {p["pose"]: p for p in pen["poses"]}
    checks["rest_no_penetration"] = poses["rest"]["inside_count"] == 0
    checks["bent_frame_penetrates"] = poses["frame 10"]["inside_count"] > 0 and poses["frame 10"]["deeper_than_rest_count"] > 0
    checks["frame_restored"] = scene.frame_current == 1 and rig.data.pose_position == "POSE"
    checks["current_pose_is_frame_1"] = poses["current"]["inside_count"] == 0
    pin = garment.garment_penetration("Inner", "Body")
    worst = pin["poses"][-1]["max_depth_mm"]
    checks["inside_ring_depth_about_50mm"] = 45 < worst < 55
    REPORT["penetration"] = {"sleeve": [(p["pose"], p["inside_count"], p["max_depth_mm"]) for p in pen["poses"]],
                             "inner_mm": worst}

    # weight QA on a deliberately broken body copy
    bad = body.copy(); bad.data = body.data.copy(); bad.name = "BadBody"
    scene.collection.objects.link(bad)
    al = bad.vertex_groups.new(name="Arm.L"); bad.vertex_groups.new(name="Arm.R")
    al.add([0, 1, 2], 0.5, "REPLACE")
    for g in ("Lower", "Upper"):
        bad.vertex_groups[g].remove([5])
    for k in range(5):
        bad.vertex_groups.new(name=f"Extra{k}")
    for name in ("Arm.L", "Lower", "Upper"):
        bad.vertex_groups[name].add([7], 0.3, "REPLACE")
    bad.vertex_groups.new(name="ctrl_root").add([9], 1.0, "REPLACE")
    cw = garment.check_weights(["BadBody"])["objects"][0]
    checks["finds_unweighted"] = 5 in cw["unweighted"]["sample"]
    checks["finds_unnormalized"] = cw["unnormalized"]["count"] >= 3
    checks["finds_asymmetry"] = any(p["group"] == "Arm.L" for p in cw["asymmetric_pairs"])
    checks["finds_non_deform_group"] = cw["groups_of_non_deform_bones"] == ["ctrl_root"]
    checks["finds_empty_group"] = "Arm.R" in cw["empty_deform_groups"]
    cw2 = garment.check_weights(["BadBody"], max_influences=2)["objects"][0]
    checks["finds_over_limit"] = 7 in cw2["over_influence_limit"]["sample"]
    checks["clean_body_ok"] = garment.check_weights(["Body"])["ok"] is True

    # character-scale timing: ~51k body vertices, ~19k garment vertices
    import time
    big = tube("BigBody", 0.5, 0.5, -1.0, 1.0, 200, segments=256, caps=True)
    bl, bu = big.vertex_groups.new(name="Lower"), big.vertex_groups.new(name="Upper")
    for v in big.data.vertices:
        t = min(1.0, max(0.0, (v.co.z + 0.4) / 0.8))
        bl.add([v.index], 1 - t, "REPLACE")
        bu.add([v.index], t, "REPLACE")
    big.modifiers.new("Armature", "ARMATURE").object = rig
    tube("BigSkirt", 0.65, 0.52, -0.6, 0.6, 150, segments=128)
    started = time.perf_counter()
    big_out = garment.transfer_weights_robust("BigBody", ["BigSkirt"])
    transfer_s = time.perf_counter() - started
    started = time.perf_counter()
    garment.garment_penetration("BigSkirt", "BigBody", frames=[10])
    penetration_s = time.perf_counter() - started
    started = time.perf_counter()
    garment.check_weights(["BigBody", "BigSkirt"])
    check_s = time.perf_counter() - started
    REPORT["timing_s"] = {"vertices": [len(big.data.vertices), big_out["targets"][0]["vertices"]],
                          "transfer": round(transfer_s, 2), "penetration_3_poses": round(penetration_s, 2),
                          "check_weights": round(check_s, 2), "cg_iterations": big_out["targets"][0]["cg_iterations"]}
    checks["character_scale_under_60s"] = transfer_s + penetration_s + check_s < 60

    info = bridge_admin.reload_bridge()
    checks["reload_dry_run_does_not_schedule"] = info["scheduled"] is False and info["package"] == "blender_ai_bridge"
    REPORT["reload_info"] = info

    REPORT["checks"] = checks
    REPORT["ok"] = all(checks.values())
    print("GARMENT_REPORT " + json.dumps(REPORT, default=str))
    if not REPORT["ok"]:
        raise SystemExit(1)


REPORT = {}
main()

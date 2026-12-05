# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for MeshQuery UV-seam tools (GEO-08):
mesh_snapshot, mesh_query, mesh_path_candidates, mesh_loop_candidates,
mesh_uv_trial (with background Blender unwrap + Euler topology QA), mesh_uv_commit.

Run:
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
        --python tests/mesh_query_blender.py
"""

import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
_ISOLATED_TEST_DIR = Path(tempfile.mkdtemp(prefix="bridge-mq-env-"))
for _sub in ("candidates", "discovery"):
    (_ISOLATED_TEST_DIR / _sub).mkdir(parents=True, exist_ok=True)
os.environ["BLENDER_AI_BRIDGE_SLOT_ROOT"] = ""
os.environ.pop("BLENDER_AI_BRIDGE_SHARED_GPU_ROOT", None)
os.environ.setdefault("BLENDER_AI_BRIDGE_CANDIDATE_ROOT", str(_ISOLATED_TEST_DIR / "candidates"))
os.environ.setdefault("BLENDER_AI_BRIDGE_DISCOVERY_DIR", str(_ISOLATED_TEST_DIR / "discovery"))
os.environ.setdefault("BLENDER_AI_BRIDGE_OPERATIONS_LOG", str(_ISOLATED_TEST_DIR / "operations.jsonl"))
sys.path.insert(0, str(PROJECT / "addon"))

import bmesh  # noqa: E402
import bpy  # noqa: E402
from blender_ai_bridge import effect_manifest, principal_auth, server, write_leases  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge.tools import TOOLS, call_tool  # noqa: E402

STATE = {"context": None, "nonce": 0}
CHECKS = {}
READER = None
WRITER = None
ADMIN = None
SCOPED_CHILD = None


def check(name, ok, detail=None):
    CHECKS[name] = bool(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {str(detail)[:500]}"), flush=True)


def call_as(principal, name, arguments, lease_ctx=None):
    with principal_auth.scope(principal), write_leases.scope(lease_ctx):
        res = call_tool(name, arguments)
    if lease_ctx and principal is WRITER:
        refreshed = write_leases.MANAGER.private_after_write(principal, lease_ctx)
        if refreshed:
            STATE["context"] = refreshed
    payload = res.get("structuredContent") or {}
    return res, payload


def acquire(principal):
    observed = call_as(principal, "observe_write_context", {})[1]
    STATE["nonce"] += 1
    nonce = f"mq-{STATE['nonce']}"
    with principal_auth.scope(principal), write_leases.scope(None, nonce):
        res = call_tool(
            "write_lease_acquire",
            {"scene_id": observed["scene_id"], "expected_revision": observed["revision"]},
        )
    if res.get("isError"):
        raise RuntimeError(f"Could not acquire write lease: {res}")
    STATE["context"] = write_leases.MANAGER.private_delivery(principal, nonce)
    return STATE["context"]


def release(principal):
    if STATE["context"] is not None:
        call_as(principal, "write_lease_release", {}, lease_ctx=STATE["context"])
        STATE["context"] = None


def unwrap_data(payload):
    return payload.get("data", payload)


def err_code(payload):
    errs = payload.get("errors") or []
    return errs[0].get("code") if errs else None


def clear_scene():
    if bpy.context.active_object and bpy.context.active_object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def make_open_cylinder(name, rings=6, segs=12, radius=0.4, z0=0.0, z1=1.2, offset=(0.0, 0.0, 0.0)):
    bm = bmesh.new()
    for r in range(rings + 1):
        z = z0 + (z1 - z0) * (r / rings)
        for s in range(segs):
            a = 2.0 * math.pi * s / segs
            bm.verts.new((radius * math.cos(a) + offset[0], radius * math.sin(a) + offset[1], z + offset[2]))
    bm.verts.ensure_lookup_table()
    for r in range(rings):
        for s in range(segs):
            a = r * segs + s
            b = r * segs + (s + 1) % segs
            bm.faces.new((bm.verts[a], bm.verts[b], bm.verts[b + segs], bm.verts[a + segs]))
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def make_torus(name, major=12, minor=8, R=1.0, r=0.35):
    bm = bmesh.new()
    for i in range(major):
        theta = 2.0 * math.pi * i / major
        ct, st = math.cos(theta), math.sin(theta)
        for j in range(minor):
            phi = 2.0 * math.pi * j / minor
            cp, sp = math.cos(phi), math.sin(phi)
            x = (R + r * cp) * ct
            y = (R + r * cp) * st
            z = r * sp
            bm.verts.new((x, y, z))
    bm.verts.ensure_lookup_table()
    for i in range(major):
        ni = (i + 1) % major
        for j in range(minor):
            nj = (j + 1) % minor
            v00 = bm.verts[i * minor + j]
            v10 = bm.verts[ni * minor + j]
            v11 = bm.verts[ni * minor + nj]
            v01 = bm.verts[i * minor + nj]
            bm.faces.new((v00, v10, v11, v01))
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def make_pentagon_pole_patch(name):
    """All-quad disk whose center interior vertex has valence 5 (pole) at highest vertex index."""
    bm = bmesh.new()
    outer_spokes = []
    outer_corners = []
    inner_spokes = []
    inner_corners = []
    # 5 sectors around origin; build outer -> inner so center gets last index
    for k in range(5):
        a = 2.0 * math.pi * k / 5.0
        a_mid = 2.0 * math.pi * (k + 0.5) / 5.0
        outer_spokes.append(bm.verts.new((2.0 * math.cos(a), 2.0 * math.sin(a), 0.0)))
        outer_corners.append(bm.verts.new((2.2 * math.cos(a_mid), 2.2 * math.sin(a_mid), 0.0)))
    for k in range(5):
        a = 2.0 * math.pi * k / 5.0
        a_mid = 2.0 * math.pi * (k + 0.5) / 5.0
        inner_spokes.append(bm.verts.new((0.8 * math.cos(a), 0.8 * math.sin(a), 0.0)))
        inner_corners.append(bm.verts.new((1.0 * math.cos(a_mid), 1.0 * math.sin(a_mid), 0.0)))
    center = bm.verts.new((0.0, 0.0, 0.0))

    for k in range(5):
        nk = (k + 1) % 5
        # inner pentagon sector quad
        bm.faces.new((center, inner_spokes[k], inner_corners[k], inner_spokes[nk]))
        # two outer quads surrounding the spoke & corner
        bm.faces.new((inner_spokes[k], outer_spokes[k], outer_corners[k], inner_corners[k]))
        bm.faces.new((inner_corners[k], outer_corners[k], outer_spokes[nk], inner_spokes[nk]))

    bm.verts.ensure_lookup_table()
    bm.verts.index_update()
    center_idx = center.index
    spoke0_idx = inner_spokes[0].index

    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    return obj, center_idx, spoke0_idx


def main():
    global READER, WRITER, ADMIN, SCOPED_CHILD
    blender_ai_bridge.register()
    server.start()
    try:
        READER = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("reader")["credential"])
        WRITER = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("writer")["credential"])
        ADMIN = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("admin")["credential"])
        SCOPED_CHILD = dict(WRITER)
        SCOPED_CHILD["scope"] = "slot_mq_test"

        # 1. Registry and S3 Authority checks
        mq_names = {
            "mesh_snapshot", "mesh_query", "mesh_path_candidates",
            "mesh_loop_candidates", "mesh_uv_trial", "mesh_uv_commit",
        }
        check("tools_registered_and_manifest", mq_names <= set(TOOLS) and mq_names <= set(effect_manifest.MANIFEST))

        clear_scene()
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=0.5, location=(0.0, 0.0, 0.0))
        ico = bpy.context.active_object
        ico.name = "IcoTriSphere"

        res, p_snap_ico = call_as(READER, "mesh_snapshot", {"object_id": "IcoTriSphere"})
        check("reader_snapshot_ok", not res.get("isError"), p_snap_ico)
        d_ico = unwrap_data(p_snap_ico)
        snap_ico_id = d_ico["snapshot_id"]
        check(
            "closed_sphere_euler_qa",
            len(d_ico["charts"]) == 1
            and d_ico["charts"][0]["euler_chi"] == 2
            and d_ico["charts"][0]["borders"] == 0
            and d_ico["charts"][0]["genus"] == 0
            and d_ico["charts"][0]["is_disk"] is False
            and d_ico["charts"][0]["topology_class"] == "closed_sphere",
            d_ico["charts"],
        )

        # Authority denials / permissions
        r_ov, p_ov = call_as(READER, "mesh_query", {"snapshot_id": snap_ico_id, "overlay": True})
        check("reader_denied_overlay", r_ov.get("isError") and err_code(p_ov) == "ROLE_FORBIDDEN", p_ov)

        r_wt_no_lease, p_wnl = call_as(WRITER, "mesh_query", {"snapshot_id": snap_ico_id, "overlay": True})
        check("writer_overlay_requires_lease", r_wt_no_lease.get("isError") and err_code(p_wnl) == "LEASE_REQUIRED", p_wnl)

        r_tr_ro, p_tro = call_as(READER, "mesh_uv_trial", {"snapshot_id": snap_ico_id, "unwrap": False, "compare_baseline": False})
        check("reader_trial_no_unwrap_ok", not r_tr_ro.get("isError"), p_tro)

        r_tr_un, p_tun = call_as(READER, "mesh_uv_trial", {"snapshot_id": snap_ico_id, "unwrap": True})
        check("reader_denied_trial_unwrap", r_tr_un.get("isError") and err_code(p_tun) == "ROLE_FORBIDDEN", p_tun)

        # Test CHILD_ALLOWED / scoped-child denial via effect_manifest.authorize (host Authority only authenticates unscoped tokens)
        scoped_trial_denied = False
        scoped_commit_denied = False
        scoped_read_allowed = False
        try:
            effect_manifest.authorize("mesh_uv_trial", SCOPED_CHILD, {"unwrap": True})
        except ValueError as exc:
            scoped_trial_denied = str(exc) == "CREDENTIAL_SCOPE_FORBIDDEN"
        try:
            effect_manifest.authorize("mesh_uv_commit", SCOPED_CHILD, {})
        except ValueError as exc:
            scoped_commit_denied = str(exc) == "CREDENTIAL_SCOPE_FORBIDDEN"
        effect_manifest.authorize("mesh_snapshot", SCOPED_CHILD, {})
        effect_manifest.authorize("mesh_query", SCOPED_CHILD, {"overlay": False})
        scoped_read_allowed = True
        check("scoped_child_effect_boundary", scoped_trial_denied and scoped_commit_denied and scoped_read_allowed)

        # Uncut closed sphere trial unwrap -> must return status == "failed_candidate"
        r_sph, p_sph = call_as(WRITER, "mesh_uv_trial", {"snapshot_id": snap_ico_id, "unwrap": True, "compare_baseline": False})
        d_sph = unwrap_data(p_sph)
        check(
            "closed_sphere_trial_fails_gates",
            not r_sph.get("isError")
            and d_sph["status"] == "failed_candidate"
            and d_sph["topology_summary"]["closed_charts"] == 1,
            d_sph,
        )

        # 2. Triangular non-quad mesh loop check -> must return non_quad_hit, never invent fake loop
        r_tri_lp, p_tri_lp = call_as(READER, "mesh_loop_candidates", {"snapshot_id": snap_ico_id, "seed_edge_ids": [0]})
        d_tri_lp = unwrap_data(p_tri_lp)
        check(
            "tri_mesh_loop_non_quad_hit",
            not r_tri_lp.get("isError")
            and d_tri_lp["loops"][0]["closure_status"] == "non_quad_hit"
            and d_tri_lp["loops"][0]["is_quad_reliable"] is False
            and bool(d_tri_lp["loops"][0]["recommendation"]),
            d_tri_lp,
        )

        # 3. Torus topology progression: 0 cuts -> 1 meridian -> 1 meridian + 1 longitude
        clear_scene()
        torus = make_torus("Torus", major=12, minor=8)
        d_tor0 = unwrap_data(call_as(READER, "mesh_snapshot", {"object_id": "Torus"})[1])
        tor_snap_id = d_tor0["snapshot_id"]
        check(
            "torus_uncut_higher_genus",
            d_tor0["charts"][0]["topology_class"] == "closed_higher_genus"
            and d_tor0["charts"][0]["euler_chi"] == 0
            and d_tor0["charts"][0]["genus"] == 1,
            d_tor0["charts"],
        )

        meridian_edges = []
        longitude_edges = []
        tor_me = torus.data
        for e in tor_me.edges:
            a, b = sorted(e.vertices)
            ia, ja = divmod(a, 8)
            ib, jb = divmod(b, 8)
            if ia == 0 and ib == 0:
                meridian_edges.append(e.index)
            if ja == 0 and jb == 0:
                longitude_edges.append(e.index)

        d_tor1 = unwrap_data(call_as(
            READER, "mesh_uv_trial",
            {"snapshot_id": tor_snap_id, "seam_edge_ids": meridian_edges, "unwrap": False, "compare_baseline": False},
        )[1])
        check(
            "torus_one_cut_annulus",
            d_tor1["charts"][0]["topology_class"] == "annulus"
            and d_tor1["charts"][0]["borders"] == 2
            and d_tor1["charts"][0]["euler_chi"] == 0
            and d_tor1["charts"][0]["genus"] == 0
            and d_tor1["charts"][0]["is_disk"] is False,
            d_tor1["charts"],
        )

        d_tor2 = unwrap_data(call_as(
            WRITER, "mesh_uv_trial",
            {"snapshot_id": tor_snap_id, "seam_edge_ids": meridian_edges + longitude_edges, "unwrap": True, "compare_baseline": False},
        )[1])
        check(
            "torus_two_cuts_disk_passes_unwrap",
            d_tor2["status"] == "passed"
            and d_tor2["charts"][0]["is_disk"] is True
            and d_tor2["charts"][0]["topology_class"] == "disk"
            and d_tor2["unwrap_metrics"]["foldover_tris"] == 0
            and d_tor2["unwrap_metrics"]["overlap_ratio"] < 0.001,
            d_tor2,
        )

        # 4. Pole fixture + quad grid boundary_hit
        clear_scene()
        patch_obj, center_vi, spoke0_vi = make_pentagon_pole_patch("PolePatch")
        d_pole_snap = unwrap_data(call_as(READER, "mesh_snapshot", {"object_id": "PolePatch"})[1])
        pole_snap_id = d_pole_snap["snapshot_id"]
        # Edge from spoke0_vi to center_vi
        spoke_eid = next(
            e.index for e in patch_obj.data.edges
            if set(e.vertices) == {spoke0_vi, center_vi}
        )
        d_pole_loop = unwrap_data(call_as(
            READER, "mesh_loop_candidates",
            {"snapshot_id": pole_snap_id, "seed_edge_ids": [spoke_eid]},
        )[1])
        check(
            "quad_pole_hit",
            d_pole_loop["loops"][0]["closure_status"] == "pole_hit",
            d_pole_loop,
        )
        # Edge between outer_spokes[0] and inner_spokes[0] vs circumferential edge
        # Find circumferential inner ring edge (between inner_spokes[0] and inner_corners[0]):
        # wait - tracing from a quad patch interior edge ending on outer boundary triggers boundary_hit
        # Use a clean 4x4 open quad grid for boundary_hit
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4, size=1.0)
        grid = bpy.context.active_object
        grid.name = "QuadGrid"
        grid_interior_eid = next(
            e.index for e in grid.data.edges
            if sum(1 for p in grid.data.polygons if set(e.vertices) <= set(p.vertices)) == 2
        )
        d_grid_snap = unwrap_data(call_as(READER, "mesh_snapshot", {"object_id": "QuadGrid"})[1])
        d_grid_loop = unwrap_data(call_as(
            READER, "mesh_loop_candidates",
            {"snapshot_id": d_grid_snap["snapshot_id"], "seed_edge_ids": [grid_interior_eid]},
        )[1])
        check(
            "quad_grid_boundary_hit",
            d_grid_loop["loops"][0]["closure_status"] == "boundary_hit"
            and d_grid_loop["loops"][0]["is_quad_reliable"] is True,
            d_grid_loop,
        )

        # 5. Open cylinder / annulus, cut cylinder, path candidates, constraints, mirror, Edit Mode, stale invalidation, commit preservation
        clear_scene()
        cyl = make_open_cylinder("CylMain", rings=6, segs=12, radius=0.5, z0=0.0, z1=1.5)
        # Disconnected second part at +X for component/material/part_annotations tests
        bm = bmesh.new()
        bm.from_mesh(cyl.data)
        ret = bmesh.ops.create_cube(bm, size=0.35)
        for v in ret["verts"]:
            v.co.x += 2.0
        bm.to_mesh(cyl.data)
        bm.free()

        mat_a = bpy.data.materials.new("MatBody")
        mat_b = bpy.data.materials.new("MatStrap")
        cyl.data.materials.append(mat_a)
        cyl.data.materials.append(mat_b)
        for p in cyl.data.polygons:
            p.material_index = 1 if p.center.x > 1.2 else 0

        d_cs = unwrap_data(call_as(
            READER, "mesh_snapshot",
            {
                "object_id": "CylMain",
                "part_annotations": {"material_names": {"MatBody": "shaft", "MatStrap": "buckle"}},
            },
        )[1])
        cs_id = d_cs["snapshot_id"]
        check(
            "two_parts_and_annotations",
            d_cs["counts"]["components"] == 2
            and len(d_cs["charts"]) == 2
            and d_cs["charts"][0]["topology_class"] == "annulus"
            and any(p["part_label"] == "shaft" and p["origin"] == "user" for p in d_cs["parts"])
            and any(p["part_label"] == "buckle" and p["origin"] == "user" for p in d_cs["parts"]),
            d_cs,
        )

        # SQL query checks: component_id, part_label, rel_z, min_dihedral_deg, exclude_face_ids
        q_shaft = unwrap_data(call_as(
            READER, "mesh_query",
            {
                "snapshot_id": cs_id,
                "target": "edges",
                "filters": {"part_label": "shaft", "rel_z": {"min": 0.45, "max": 0.55}, "is_boundary": False},
                "include_rows": True,
            },
        )[1])
        check("sql_query_part_and_relz", q_shaft["total_matched"] > 0 and all("shaft" in r["parts"] for r in q_shaft["rows"]), q_shaft)

        q_buckle_sharp = unwrap_data(call_as(
            READER, "mesh_query",
            {
                "snapshot_id": cs_id,
                "target": "edges",
                "filters": {"part_label": "buckle", "min_dihedral_deg": 80.0},
            },
        )[1])
        check("sql_query_dihedral_buckle", q_buckle_sharp["total_matched"] == 12, q_buckle_sharp)

        q_top_faces = unwrap_data(call_as(
            READER, "mesh_query",
            {
                "snapshot_id": cs_id,
                "target": "faces",
                "filters": {"part_label": "buckle", "normal_dot": {"dir": [0.0, 0.0, 1.0], "min": 0.9}},
            },
        )[1])
        top_face_ids = q_top_faces["ids"]
        q_excl_edges = unwrap_data(call_as(
            READER, "mesh_query",
            {
                "snapshot_id": cs_id,
                "target": "edges",
                "filters": {"part_label": "buckle", "exclude_face_ids": top_face_ids},
            },
        )[1])
        check("sql_query_normal_dot_and_exclude_faces", len(top_face_ids) == 1 and q_excl_edges["total_matched"] == 8, {"top": top_face_ids, "edges": q_excl_edges["total_matched"]})

        # Single clean cylinder for seam/path/loop/trial/commit tests
        clear_scene()
        cyl = make_open_cylinder("CylUV", rings=6, segs=12, radius=0.5, z0=0.0, z1=1.5)
        # Add weights, shape keys, material slot, and bad overlapping baseline UVMap
        vg = cyl.vertex_groups.new(name="spine")
        vg.add(list(range(len(cyl.data.vertices))), 1.0, "REPLACE")
        sk_basis = cyl.shape_key_add(name="Basis", from_mix=False)
        sk_mod = cyl.shape_key_add(name="Squash", from_mix=False)
        sk_mod.value = 0.25
        for kb_v in sk_mod.data:
            kb_v.co.z *= 0.9
        cyl.data.materials.append(mat_a)
        base_uv = cyl.data.uv_layers.new(name="UVMap")
        # Deliberately bad baseline UV: all triangles collapsed/overlapping on [0,0]..[0.2,0.2]
        for lp in cyl.data.loops:
            v = cyl.data.vertices[lp.vertex_index].co
            base_uv.data[lp.index].uv = (abs(v.x) * 0.2, (v.z / 1.5) * 0.2)
        base_uv_before = hashlib.sha256(
            np.array([c for item in base_uv.data for c in item.uv], dtype=np.float32).tobytes()
        ).hexdigest()

        d_u = unwrap_data(call_as(READER, "mesh_snapshot", {"object_id": "CylUV"})[1])
        u_id = d_u["snapshot_id"]

        # Closed circumference quad loop on cylinder + constraint_hit check
        ring_seed_eid = next(
            e.index for e in cyl.data.edges
            if abs(cyl.data.vertices[e.vertices[0]].co.z - 0.5) < 1e-4
            and abs(cyl.data.vertices[e.vertices[1]].co.z - 0.5) < 1e-4
        )
        d_ring = unwrap_data(call_as(READER, "mesh_loop_candidates", {"snapshot_id": u_id, "seed_edge_ids": [ring_seed_eid]})[1])
        check(
            "cylinder_circumference_closed_loop",
            d_ring["loops"][0]["closure_status"] == "closed"
            and d_ring["loops"][0]["edge_count"] == 12
            and d_ring["loops"][0]["is_quad_reliable"] is True,
            d_ring,
        )
        other_ring_edge = next(ei for ei in d_ring["loops"][0]["edge_ids"] if ei != ring_seed_eid)
        d_ring_const = unwrap_data(call_as(
            READER, "mesh_loop_candidates",
            {"snapshot_id": u_id, "seed_edge_ids": [ring_seed_eid], "forbidden_edge_ids": [other_ring_edge]},
        )[1])
        check("loop_stops_on_constraint_hit", d_ring_const["loops"][0]["closure_status"] == "constraint_hit", d_ring_const)

        # Path candidates: front emblem protected faces (+Y? no wait, protect front -Y faces)
        front_faces = [p.index for p in cyl.data.polygons if p.center.y < -0.25]
        # Start and end at s=0 (+X): v(0, 0) and v(6, 0)
        start_v = 0
        end_v = 6 * 12 + 0
        d_path_forb = unwrap_data(call_as(
            READER, "mesh_path_candidates",
            {
                "snapshot_id": u_id,
                "start_vertex": start_v,
                "end_vertex": end_v,
                "k": 3,
                "forbidden_face_ids": front_faces,
            },
        )[1])
        front_set = set(front_faces)
        chosen_edges = d_path_forb["candidates"][0]["edge_ids"] if d_path_forb["candidates"] else []
        touches_forbidden = any(
            any(p.index in front_set for p in cyl.data.polygons if set(cyl.data.edges[ei].vertices) <= set(p.vertices))
            for ei in chosen_edges
        )
        check(
            "path_avoids_forbidden_faces_and_diverse",
            d_path_forb["status"] == "ok"
            and len(d_path_forb["candidates"]) >= 2
            and not touches_forbidden,
            d_path_forb,
        )

        # Visibility routing: vis_dir = [0, -1, 0] (camera looking from -Y toward +Y -> -Y faces exposed)
        # Choose path from (+X, z=0) around to back (+Y) when visibility_direction=[0, -1, 0]
        # Actually use two symmetric poles or endpoints on X=0 plane? Wait: start=(0, -Y?, no) use endpoints (+0.5,0,0) -> (-0.5,0,1.5)
        start_px = 0          # (+0.5, 0, 0)
        end_nx = 6 * 12 + 6   # (-0.5, 0, 1.5)
        d_vis_back = unwrap_data(call_as(
            READER, "mesh_path_candidates",
            {
                "snapshot_id": u_id,
                "start_vertex": start_px,
                "end_vertex": end_nx,
                "k": 1,
                "visibility_direction": [0.0, -1.0, 0.0],
                "check_mirror": True,
                "mirror_axis": "Y",
            },
        )[1])
        cand_edges_vis = d_vis_back["candidates"][0]["edge_ids"]
        mean_y_vis = sum(
            (cyl.data.vertices[cyl.data.edges[ei].vertices[0]].co.y + cyl.data.vertices[cyl.data.edges[ei].vertices[1]].co.y) * 0.5
            for ei in cand_edges_vis
        ) / len(cand_edges_vis)
        check(
            "path_visibility_routes_to_back_side",
            d_vis_back["status"] == "ok" and mean_y_vis > 0.05 and d_vis_back["candidates"][0]["mean_visibility_exposure"] <= 0.15,
            {"mean_y": mean_y_vis, "vis": d_vis_back["candidates"][0]["mean_visibility_exposure"]},
        )

        # Blocked path: forbid full ring of faces -> blocked_by_constraints
        ring2_faces = [p.index for p in cyl.data.polygons if 0.50 < p.center.z < 0.75]
        d_blocked = unwrap_data(call_as(
            READER, "mesh_path_candidates",
            {"snapshot_id": u_id, "start_vertex": start_v, "end_vertex": end_v, "forbidden_face_ids": ring2_faces},
        )[1])
        check("path_blocked_by_constraints", d_blocked["status"] == "no_path" and d_blocked["reason"] == "blocked_by_constraints", d_blocked)

        # Vertical seam along s=6 (vertices 6, 18, 30, 42, 54, 66, 78) -> turns annulus into disk
        vert_seam_pairs = {(r * 12 + 6, (r + 1) * 12 + 6) for r in range(6)}
        vert_seam_ids = [e.index for e in cyl.data.edges if tuple(sorted(e.vertices)) in vert_seam_pairs]
        d_cyl_trial = unwrap_data(call_as(
            WRITER, "mesh_uv_trial",
            {"snapshot_id": u_id, "seam_edge_ids": vert_seam_ids, "unwrap": True, "compare_baseline": True},
        )[1])
        cyl_trial_id = d_cyl_trial["trial_id"]
        check(
            "cut_cylinder_passes_with_baseline_delta",
            d_cyl_trial["status"] == "passed"
            and d_cyl_trial["charts"][0]["is_disk"] is True
            and d_cyl_trial["charts"][0]["euler_chi"] == 1
            and d_cyl_trial["charts"][0]["borders"] == 1
            and d_cyl_trial["unwrap_metrics"]["foldover_tris"] == 0
            and d_cyl_trial["unwrap_metrics"]["overlap_ratio"] < 0.001
            and d_cyl_trial["baseline"]["available"] is True
            and d_cyl_trial["delta_vs_baseline"]["overlap_ratio"] < 0.0,
            d_cyl_trial,
        )

        # Mirror symmetry check on symmetric vs asymmetric path
        d_sym_path = unwrap_data(call_as(
            READER, "mesh_path_candidates",
            {
                "snapshot_id": u_id,
                "start_point": [0.5, 0.0, 0.0],
                "end_point": [0.5, 0.0, 1.5],
                "k": 1,
                "check_mirror": True,
                "mirror_axis": "X",
            },
        )[1])
        check("mirror_symmetric_coverage_1", d_sym_path["candidates"][0]["mirror"]["mirror_coverage"] == 1.0, d_sym_path)

        # Edit Mode safety: read tools work, commit refuses
        bpy.context.view_layer.objects.active = cyl
        bpy.ops.object.mode_set(mode="EDIT")
        r_ed_snap, p_ed_snap = call_as(READER, "mesh_snapshot", {"object_id": "CylUV"})
        check("edit_mode_snapshot_keeps_edit_mode", (not r_ed_snap.get("isError")) and cyl.mode == "EDIT", p_ed_snap)

        lease = acquire(WRITER)
        # Overlay test under lease while checking
        r_ov_ok, p_ov_ok = call_as(WRITER, "mesh_query", {"snapshot_id": u_id, "filters": {"is_boundary": True}, "overlay": True, "overlay_layer": "mq_test"}, lease_ctx=lease)
        check("overlay_with_lease_ok", (not r_ov_ok.get("isError")) and (unwrap_data(p_ov_ok)["overlay"]["layer"] == "mq_test"), p_ov_ok)
        call_as(WRITER, "overlay_clear", {"layer": "mq_test"}, lease_ctx=lease)

        r_ed_commit, p_ed_commit = call_as(
            WRITER, "mesh_uv_commit",
            {
                "trial_id": cyl_trial_id,
                "expected_topology_hash": d_u["hashes"]["topology_hash"],
                "expected_geometry_hash": d_u["hashes"]["geometry_hash"],
            },
            lease_ctx=lease,
        )
        check("commit_refuses_edit_mode", r_ed_commit.get("isError") and err_code(p_ed_commit) == "CAPABILITY_UNAVAILABLE", p_ed_commit)
        release(WRITER)
        bpy.ops.object.mode_set(mode="OBJECT")
        lease = acquire(WRITER)

        # Dry run and real guarded commit
        r_dry, p_dry = call_as(
            WRITER, "mesh_uv_commit",
            {
                "trial_id": cyl_trial_id,
                "expected_topology_hash": d_u["hashes"]["topology_hash"],
                "expected_geometry_hash": d_u["hashes"]["geometry_hash"],
                "dry_run": True,
            },
            lease_ctx=lease,
        )
        check("commit_dry_run_no_mutation", (not r_dry.get("isError")) and ("UV_MeshQuery_Candidate" not in cyl.data.uv_layers), p_dry)

        # Failed candidate commit refused by default
        failed_trial_id = d_sph["trial_id"]  # closed sphere from earlier (already gone -> TRIAL or gates fail)
        # Create a failed trial on CylUV (no seams -> annulus closed? wait borders=2 passes max_closed_charts=0 unless require_all_disks)
        d_fail_cyl = unwrap_data(call_as(
            WRITER, "mesh_uv_trial",
            {"snapshot_id": u_id, "seam_edge_ids": [], "unwrap": False, "gates": {"require_all_disks": True}, "compare_baseline": False},
        )[1])
        r_fc, p_fc = call_as(
            WRITER, "mesh_uv_commit",
            {
                "trial_id": d_fail_cyl["trial_id"],
                "expected_topology_hash": d_u["hashes"]["topology_hash"],
                "expected_geometry_hash": d_u["hashes"]["geometry_hash"],
            },
            lease_ctx=lease,
        )
        check("commit_refuses_failed_gates", r_fc.get("isError") and err_code(p_fc) == "TRIAL_GATES_FAILED", p_fc)

        # Execute real commit!
        r_cm, p_cm = call_as(
            WRITER, "mesh_uv_commit",
            {
                "trial_id": cyl_trial_id,
                "expected_topology_hash": d_u["hashes"]["topology_hash"],
                "expected_geometry_hash": d_u["hashes"]["geometry_hash"],
            },
            lease_ctx=lease,
        )
        d_cm = unwrap_data(p_cm)
        base_uv_after = hashlib.sha256(
            np.array([c for item in cyl.data.uv_layers["UVMap"].data for c in item.uv], dtype=np.float32).tobytes()
        ).hexdigest()
        check(
            "commit_succeeds_and_preserves_all",
            (not r_cm.get("isError"))
            and d_cm["all_preserved"] is True
            and "UV_MeshQuery_Candidate" in cyl.data.uv_layers
            and cyl.data.uv_layers.active.name == "UVMap"
            and base_uv_after == base_uv_before
            and sum(1 for e in cyl.data.edges if e.use_seam) == len(vert_seam_ids),
            d_cm,
        )

        # Repeat commit without overwrite_uv -> UV_LAYER_EXISTS
        r_dup, p_dup = call_as(
            WRITER, "mesh_uv_commit",
            {
                "trial_id": cyl_trial_id,
                "expected_topology_hash": d_u["hashes"]["topology_hash"],
                "expected_geometry_hash": d_u["hashes"]["geometry_hash"],
            },
            lease_ctx=lease,
        )
        check("commit_refuses_existing_uv_layer", r_dup.get("isError") and err_code(p_dup) == "UV_LAYER_EXISTS", p_dup)

        # Scale invariance check of seam_ratio_v1
        cyl.scale = (3.0, 3.0, 3.0)
        bpy.context.view_layer.update()
        d_scaled = unwrap_data(call_as(READER, "mesh_snapshot", {"object_id": "CylUV"})[1])
        check(
            "seam_ratio_scale_invariant",
            abs(d_scaled["seam_metric"]["value"] - d_cyl_trial["seam_metric"]["value"]) < 1e-5,
            {"orig": d_cyl_trial["seam_metric"], "scaled": d_scaled["seam_metric"]},
        )

        # Stale snapshot checks: vertex coordinate move -> geometry warning on query + STALE_SNAPSHOT on commit
        release(WRITER)
        cyl.data.vertices[0].co.x += 0.25
        cyl.data.update()
        bpy.context.view_layer.update()
        lease = acquire(WRITER)
        d_warn = unwrap_data(call_as(READER, "mesh_query", {"snapshot_id": u_id, "filters": {"is_boundary": True}})[1])
        check("geometry_drift_warns_query", "GEOMETRY_CHANGED_SINCE_SNAPSHOT" in d_warn["warnings"], d_warn["warnings"])

        r_stale_c, p_stale_c = call_as(
            WRITER, "mesh_uv_commit",
            {
                "trial_id": cyl_trial_id,
                "expected_topology_hash": d_u["hashes"]["topology_hash"],
                "expected_geometry_hash": d_u["hashes"]["geometry_hash"],
                "target_uv_layer": "UV_Other",
            },
            lease_ctx=lease,
        )
        check("commit_refuses_geometry_drift", r_stale_c.get("isError") and err_code(p_stale_c) == "STALE_SNAPSHOT", p_stale_c)

        # Asymmetric mirror warning check after shifting one -X side vertex
        cyl.data.vertices[6].co.y += 0.2
        cyl.data.update()
        d_asym_snap = unwrap_data(call_as(READER, "mesh_snapshot", {"object_id": "CylUV"})[1])
        d_asym_path = unwrap_data(call_as(
            READER, "mesh_path_candidates",
            {
                "snapshot_id": d_asym_snap["snapshot_id"],
                "start_vertex": 6,
                "end_vertex": 6 * 12 + 6,
                "k": 1,
                "check_mirror": True,
                "mirror_axis": "X",
            },
        )[1])
        check(
            "mirror_asymmetric_warning_detected",
            d_asym_path["candidates"][0]["mirror"]["mirror_coverage"] < 1.0
            and d_asym_path["candidates"][0]["mirror"]["asymmetric_warning"] is True,
            d_asym_path["candidates"][0]["mirror"],
        )

        # Topology edit -> STALE_SNAPSHOT on mesh_query
        bm_top = bmesh.new()
        bm_top.from_mesh(cyl.data)
        bm_top.faces.ensure_lookup_table()
        bm_top.faces.remove(bm_top.faces[0])
        bm_top.to_mesh(cyl.data)
        bm_top.free()
        r_stale_q, p_stale_q = call_as(READER, "mesh_query", {"snapshot_id": u_id})
        check("query_refuses_topology_change", r_stale_q.get("isError") and err_code(p_stale_q) == "STALE_SNAPSHOT", p_stale_q)

        release(WRITER)
    finally:
        try:
            release(WRITER)
        except Exception:
            pass
        try:
            blender_ai_bridge.unregister()
        except Exception:
            pass
        shutil.rmtree(_ISOLATED_TEST_DIR, ignore_errors=True)

    passed = sum(1 for v in CHECKS.values() if v)
    total = len(CHECKS)
    print(json.dumps({"passed": passed, "total": total, "checks": CHECKS}, ensure_ascii=False))
    if passed != total:
        print("MESH_QUERY_FAIL", flush=True)
        sys.exit(1)
    print("MESH_QUERY_OK", flush=True)


if __name__ == "__main__":
    main()

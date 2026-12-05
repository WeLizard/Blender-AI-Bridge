# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for TZ_MIDPOLY_PAINTING Phase 2: T1 bake_mesh_maps.

Verifies S3 authority, preflight guards (UV_UNAVAILABLE, Edit Mode, FILE_EXISTS),
torus acceptance fixture (8 outer convex >0.52 vs 8 inner concave <0.48 curvature points,
AO bounds & occlusion gradient, ws_normal unit length & 0 NaN, position bounds, thickness),
live scene immutability, T3 rebuild -> T1 PBR/ts_normal bake roundtrip, queue & cancel.

Run:
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
        --python tests/bake_maps_blender.py
"""

import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
_ISOLATED_TEST_DIR = Path(tempfile.mkdtemp(prefix="bridge-bake-env-"))
for _sub in ("jobs", "candidates", "discovery"):
    (_ISOLATED_TEST_DIR / _sub).mkdir(parents=True, exist_ok=True)
os.environ["BLENDER_AI_BRIDGE_SLOT_ROOT"] = ""
os.environ.pop("BLENDER_AI_BRIDGE_SHARED_GPU_ROOT", None)
os.environ.setdefault("BLENDER_AI_BRIDGE_CANDIDATE_ROOT", str(_ISOLATED_TEST_DIR / "candidates"))
os.environ.setdefault("BLENDER_AI_BRIDGE_DISCOVERY_DIR", str(_ISOLATED_TEST_DIR / "discovery"))
os.environ.setdefault("BLENDER_AI_BRIDGE_OPERATIONS_LOG", str(_ISOLATED_TEST_DIR / "operations.jsonl"))
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import effect_manifest, mcp_server, principal_auth, server, write_leases  # noqa: E402
from blender_ai_bridge.tools import TOOLS, call_tool, render_jobs  # noqa: E402

STATE = {"context": None, "nonce": 0}
CHECKS = {}
READER = None
WRITER = None


def check(name, ok, detail=None):
    CHECKS[name] = bool(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {str(detail)[:600]}"), flush=True)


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
    nonce = f"bake-{STATE['nonce']}"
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


def err_code(payload):
    errs = payload.get("errors") or []
    return errs[0].get("code") if errs else None


def unwrap_data(payload):
    return payload.get("data", payload)


def clear_scene():
    if bpy.context.active_object and bpy.context.active_object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for mat in list(bpy.data.materials):
        if mat.users == 0:
            bpy.data.materials.remove(mat)


def load_noncolor_pixels(path):
    img = bpy.data.images.load(str(path), check_existing=False)
    try:
        for cs in ("Non-Color", "Generic Data", "Raw"):
            try:
                img.colorspace_settings.name = cs
                break
            except Exception:
                continue
        w, h = int(img.size[0]), int(img.size[1])
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        return buf.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(img)


def poll_until_done(principal, job_id, timeout=180):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        res, payload = call_as(principal, "get_render_job", {"job_id": job_id})
        if res.get("isError"):
            raise RuntimeError(f"get_render_job failed: {payload}")
        last = unwrap_data(payload).get("job") or {}
        if last.get("status") in ("completed", "failed", "cancelled", "timeout"):
            return last
        time.sleep(0.25)
    return last


def main():
    global READER, WRITER
    previous_job_root = render_jobs.JOB_ROOT
    render_jobs.JOB_ROOT = _ISOLATED_TEST_DIR / "jobs"
    blender_ai_bridge.register()
    server.start()
    try:
        READER = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("reader")["credential"])
        WRITER = principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant("writer")["credential"])
        scoped_child = dict(WRITER)
        scoped_child["scope"] = "slot_bake_test"

        # 1. Registry, manifest, and MCP TASK_TOOLS
        check(
            "registered_and_declared",
            "bake_mesh_maps" in TOOLS
            and "bake_mesh_maps" in effect_manifest.MANIFEST
            and mcp_server.TASK_TOOLS.get("bake_mesh_maps") == "bake",
        )

        clear_scene()
        bpy.ops.mesh.primitive_torus_add(major_segments=32, minor_segments=16, major_radius=1.0, minor_radius=0.35)
        torus = bpy.context.active_object
        torus.name = "BakeTorus"
        bpy.ops.object.shade_smooth()

        # Role / lease / child denials
        r_read, p_read = call_as(READER, "bake_mesh_maps", {"object_id": "BakeTorus"})
        check("reader_denied", r_read.get("isError") and err_code(p_read) == "ROLE_FORBIDDEN", p_read)

        r_nl, p_nl = call_as(WRITER, "bake_mesh_maps", {"object_id": "BakeTorus"})
        check("writer_requires_lease", r_nl.get("isError") and err_code(p_nl) == "LEASE_REQUIRED", p_nl)

        scoped_denied = False
        try:
            effect_manifest.authorize("bake_mesh_maps", scoped_child, {"object_id": "BakeTorus"})
        except ValueError as exc:
            scoped_denied = str(exc) == "CREDENTIAL_SCOPE_FORBIDDEN"
        check("scoped_child_denied", scoped_denied)

        # Preflight guards: Edit Mode and UV_UNAVAILABLE
        bpy.ops.object.mode_set(mode="EDIT")
        lease = acquire(WRITER)
        r_ed, p_ed = call_as(WRITER, "bake_mesh_maps", {"object_id": "BakeTorus"}, lease_ctx=lease)
        check("edit_mode_refused", r_ed.get("isError") and err_code(p_ed) == "CAPABILITY_UNAVAILABLE", p_ed)
        release(WRITER)
        bpy.ops.object.mode_set(mode="OBJECT")

        lease = acquire(WRITER)
        r_nouv, p_nouv = call_as(WRITER, "bake_mesh_maps", {"object_id": "BakeTorus", "uv_layer": "NoSuchUV"}, lease_ctx=lease)
        check("missing_uv_refused", r_nouv.get("isError") and err_code(p_nouv) == "UV_UNAVAILABLE", p_nouv)

        # Snapshot live scene invariants before baking
        scene_before = (
            sorted(o.name for o in bpy.data.objects),
            sorted(m.name for m in bpy.data.materials),
            len(torus.material_slots),
            bpy.data.filepath,
        )

        # 2. Full 5-map bake on Torus
        out_torus = _ISOLATED_TEST_DIR / "torus_out"
        r_sub, p_sub = call_as(
            WRITER,
            "bake_mesh_maps",
            {
                "object_id": "BakeTorus",
                "resolution": 128,
                "samples": 16,
                "margin": 4,
                "ray_distance": 1.0,
                "only_local_ao": True,
                "file_format": "PNG16",
                "output_dir": str(out_torus),
                "timeout_seconds": 180,
            },
            lease_ctx=lease,
        )
        d_sub = unwrap_data(p_sub)
        job_id = (d_sub.get("job") or {}).get("job_id")
        check("torus_submit_ok", (not r_sub.get("isError")) and bool(job_id) and d_sub.get("queued") is False, p_sub)

        job = poll_until_done(WRITER, job_id, timeout=180)
        check("torus_job_completed", bool(job and job.get("status") == "completed" and (job.get("result") or {}).get("ok")), job)

        _, p_list = call_as(WRITER, "list_render_jobs", {"limit": 10})
        listed_jobs = unwrap_data(p_list).get("jobs") or []
        check("list_contains_bake_job", any(item.get("job_id") == job_id and item.get("kind") == "bake_mesh_maps" for item in listed_jobs), listed_jobs)

        artifacts = {a["map"]: a for a in ((job or {}).get("result") or {}).get("artifacts", [])}
        expected_maps = {"curvature", "ao", "ws_normal", "position", "thickness"}
        hashes_ok = expected_maps <= set(artifacts) and all(
            Path(artifacts[m]["path"]).is_file()
            and Path(artifacts[m]["path"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
            and hashlib.sha256(Path(artifacts[m]["path"]).read_bytes()).hexdigest() == artifacts[m]["sha256"]
            for m in expected_maps
        )
        approx_ok = hashes_ok and (
            artifacts["curvature"]["approximation"] is True
            and artifacts["thickness"]["approximation"] is True
            and artifacts["ao"]["approximation"] is False
            and artifacts["ws_normal"]["approximation"] is False
            and artifacts["position"]["approximation"] is False
            and all(bool(artifacts[m]["method"]) for m in expected_maps)
        )
        check("artifacts_sha256_and_approximation_flags", approx_ok, artifacts)

        # Inspect reloaded pixels of all 5 maps
        curv_px = load_noncolor_pixels(artifacts["curvature"]["path"])
        ao_px = load_noncolor_pixels(artifacts["ao"]["path"])
        wn_px = load_noncolor_pixels(artifacts["ws_normal"]["path"])
        pos_px = load_noncolor_pixels(artifacts["position"]["path"])
        thk_px = load_noncolor_pixels(artifacts["thickness"]["path"])

        # Collect 8 azimuthally distinct outer equator UVs and 8 inner equator UVs avoiding UV border seams
        uv_layer = torus.data.uv_layers.active
        outer_pts = {}
        inner_pts = {}
        for poly in torus.data.polygons:
            for li in poly.loop_indices:
                v = torus.data.vertices[torus.data.loops[li].vertex_index].co
                u, vv = uv_layer.data[li].uv
                if not (0.04 < u < 0.96):
                    continue
                rad = math.hypot(v.x, v.y)
                az_bin = int(((math.atan2(v.y, v.x) + math.pi) / (2.0 * math.pi)) * 8.0) % 8
                px_x = int(min(126, max(1, round(u * 127.0))))
                px_y = int(min(126, max(1, round(vv * 127.0))))
                if curv_px[px_y, px_x, 3] < 0.5:
                    continue
                if rad > 1.33 and az_bin not in outer_pts:
                    outer_pts[az_bin] = (px_y, px_x)
                elif rad < 0.70 and az_bin not in inner_pts:
                    inner_pts[az_bin] = (px_y, px_x)

        outer_curv = [float(curv_px[y, x, 0]) for y, x in outer_pts.values()]
        inner_curv = [float(curv_px[y, x, 0]) for y, x in inner_pts.values()]
        check(
            "torus_curvature_8_outer_convex_8_inner_concave",
            len(outer_curv) == 8
            and len(inner_curv) == 8
            and all(val > 0.52 for val in outer_curv)
            and all(val < 0.48 for val in inner_curv),
            {"outer": outer_curv, "inner": inner_curv},
        )

        ao_mask = ao_px[:, :, 3] > 0.5
        ao_mean = float(ao_px[ao_mask, 0].mean())
        outer_ao = sum(float(ao_px[y, x, 0]) for y, x in outer_pts.values()) / len(outer_pts)
        inner_ao = sum(float(ao_px[y, x, 0]) for y, x in inner_pts.values()) / len(inner_pts)
        check(
            "torus_ao_bounds_and_occlusion",
            np.all(np.isfinite(ao_px))
            and float(ao_px[ao_mask, 0].min()) >= 0.0
            and float(ao_px[ao_mask, 0].max()) <= 1.0
            and 0.55 < ao_mean < 0.995
            and inner_ao < outer_ao,
            {"ao_mean": ao_mean, "inner_ao": inner_ao, "outer_ao": outer_ao},
        )

        wn_mask = wn_px[:, :, 3] > 0.5
        wn_vec = wn_px[wn_mask, :3] * 2.0 - 1.0
        wn_lens = np.linalg.norm(wn_vec, axis=1)
        check(
            "torus_ws_normal_unit_and_finite",
            np.all(np.isfinite(wn_px))
            and 0.95 < float(wn_lens.mean()) < 1.05
            and float(wn_lens.min()) > 0.85,
            {"mean_len": float(wn_lens.mean()), "min_len": float(wn_lens.min())},
        )

        pos_mask = pos_px[:, :, 3] > 0.5
        check(
            "torus_position_bounds",
            np.all(np.isfinite(pos_px))
            and float(pos_px[pos_mask, :3].min()) >= -1e-5
            and float(pos_px[pos_mask, :3].max()) <= 1.00001
            and "bbox_min" in artifacts["position"]["meta"],
            artifacts["position"]["meta"],
        )

        thk_mask = thk_px[:, :, 3] > 0.5
        check(
            "torus_thickness_bounds",
            np.all(np.isfinite(thk_px))
            and float(thk_px[thk_mask, 0].min()) >= 0.0
            and float(thk_px[thk_mask, 0].max()) <= 1.0
            and float(thk_px[thk_mask, 0].max()) > float(thk_px[thk_mask, 0].min()),
            {"min": float(thk_px[thk_mask, 0].min()), "max": float(thk_px[thk_mask, 0].max())},
        )

        scene_after = (
            sorted(o.name for o in bpy.data.objects),
            sorted(m.name for m in bpy.data.materials),
            len(torus.material_slots),
            bpy.data.filepath,
        )
        check("live_scene_unchanged_after_bake", scene_before == scene_after, {"before": scene_before, "after": scene_after})

        # Overwrite guard (refresh lease after direct bpy.data.images load/remove notifications)
        release(WRITER)
        lease = acquire(WRITER)
        r_ow, p_ow = call_as(
            WRITER,
            "bake_mesh_maps",
            {"object_id": "BakeTorus", "resolution": 64, "output_dir": str(out_torus), "overwrite": False},
            lease_ctx=lease,
        )
        check("overwrite_false_refuses_existing", r_ow.get("isError") and err_code(p_ow) == "FILE_EXISTS", p_ow)

        # 3. T3 rebuild -> T1 PBR & ts_normal bake roundtrip on Cube
        release(WRITER)
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(4.0, 0.0, 0.0))
        cube = bpy.context.active_object
        cube.name = "PBRCube"
        mat = bpy.data.materials.new("TripoSourceMat")
        if mat.node_tree is None:
            mat.use_nodes = True
        nt = mat.node_tree
        bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        img_bc = bpy.data.images.new("CubeBaseColor", width=64, height=64, alpha=True)
        px_bc = np.zeros((64, 64, 4), dtype=np.float32)
        px_bc[:, :32, :3] = (0.35, 0.35, 0.35)   # dark half (~0.10 linear) -> dielectric & rougher
        px_bc[:, 32:, :3] = (0.89, 0.89, 0.89)   # bright half (~0.77 linear > 0.72) -> metallic & smoother
        px_bc[:, :, 3] = 1.0
        img_bc.pixels.foreach_set(px_bc.ravel())
        bc_path = _ISOLATED_TEST_DIR / "cube_bc.png"
        img_bc.filepath_raw = str(bc_path)
        img_bc.file_format = "PNG"
        img_bc.save()
        tex_bc = nt.nodes.new("ShaderNodeTexImage")
        tex_bc.image = img_bc
        nt.links.new(tex_bc.outputs["Color"], bsdf.inputs["Base Color"])
        cube.data.materials.append(mat)
        bpy.context.view_layer.update()
        lease = acquire(WRITER)

        r_reb, p_reb = call_as(WRITER, "rebuild_pbr_from_source", {"object_id": "PBRCube"}, lease_ctx=lease)
        check("t3_rebuild_for_bake_ok", not r_reb.get("isError"), p_reb)

        out_pbr = _ISOLATED_TEST_DIR / "pbr_out"
        r_pb, p_pb = call_as(
            WRITER,
            "bake_mesh_maps",
            {
                "object_id": "PBRCube",
                "maps": ["ts_normal", "pbr_roughness", "pbr_metallic"],
                "resolution": 128,
                "samples": 4,
                "margin": 0,
                "output_dir": str(out_pbr),
            },
            lease_ctx=lease,
        )
        pbr_jid = (unwrap_data(p_pb).get("job") or {}).get("job_id")
        pbr_job = poll_until_done(WRITER, pbr_jid, timeout=120)
        pbr_arts = {a["map"]: a for a in ((pbr_job or {}).get("result") or {}).get("artifacts", [])}
        check("t3_to_t1_pbr_bake_completed", bool(pbr_job and pbr_job.get("status") == "completed" and len(pbr_arts) == 3), pbr_job)

        ts_px = load_noncolor_pixels(pbr_arts["ts_normal"]["path"])
        ts_mask = ts_px[:, :, 3] > 0.5
        ts_len = np.linalg.norm(ts_px[ts_mask, :3] * 2.0 - 1.0, axis=1)
        check("ts_normal_valid", np.all(np.isfinite(ts_px)) and 0.95 < float(ts_len.mean()) < 1.05, float(ts_len.mean()))

        r_px = load_noncolor_pixels(pbr_arts["pbr_roughness"]["path"])
        r_cov = r_px[r_px[:, :, 3] > 0.5, 0]
        check("pbr_roughness_baked_std", float(r_cov.std()) >= 0.03, float(r_cov.std()))

        m_px = load_noncolor_pixels(pbr_arts["pbr_metallic"]["path"])
        m_cov = m_px[m_px[:, :, 3] > 0.5, 0]
        m_dist = float(np.minimum(m_cov, 1.0 - m_cov).max())
        check("pbr_metallic_baked_binary", m_dist <= 0.01 and float(m_cov.max()) > 0.99 and float(m_cov.min()) < 0.01, {"max_dist": m_dist, "min": float(m_cov.min()), "max": float(m_cov.max())})

        # 4. Queue + BUSY + Cancellation (refresh lease after load_noncolor_pixels)
        release(WRITER)
        lease = acquire(WRITER)
        slow_out_1 = _ISOLATED_TEST_DIR / "slow_1"
        slow_out_2 = _ISOLATED_TEST_DIR / "slow_2"
        _, p_s1 = call_as(
            WRITER,
            "bake_mesh_maps",
            {"object_id": "BakeTorus", "maps": ["ao", "thickness"], "resolution": 512, "samples": 64, "output_dir": str(slow_out_1)},
            lease_ctx=lease,
        )
        s1_id = (unwrap_data(p_s1).get("job") or {}).get("job_id")

        r_busy, p_busy = call_as(
            WRITER,
            "bake_mesh_maps",
            {"object_id": "BakeTorus", "maps": ["ao"], "resolution": 64, "output_dir": str(slow_out_2), "queue": False},
            lease_ctx=lease,
        )
        check("second_bake_without_queue_busy", r_busy.get("isError") and err_code(p_busy) == "BUSY", p_busy)

        r_q, p_q = call_as(
            WRITER,
            "bake_mesh_maps",
            {"object_id": "BakeTorus", "maps": ["ao"], "resolution": 64, "output_dir": str(slow_out_2), "queue": True},
            lease_ctx=lease,
        )
        d_q = unwrap_data(p_q)
        s2_id = (d_q.get("job") or {}).get("job_id")
        check("queued_bake_accepted", (not r_q.get("isError")) and d_q.get("queued") is True and d_q.get("queue_position") == 1, d_q)

        r_cq, p_cq = call_as(WRITER, "cancel_render_job", {"job_id": s2_id}, lease_ctx=lease)
        r_c1, p_c1 = call_as(WRITER, "cancel_render_job", {"job_id": s1_id}, lease_ctx=lease)
        check(
            "cancel_queued_and_running_bake",
            (not r_cq.get("isError"))
            and unwrap_data(p_cq).get("cancelled") is True
            and (not r_c1.get("isError"))
            and unwrap_data(p_c1).get("cancelled") is True,
            {"cq": p_cq, "c1": p_c1},
        )

        release(WRITER)
    finally:
        try:
            release(WRITER)
        except Exception:
            pass
        render_jobs.JOB_ROOT = previous_job_root
        try:
            blender_ai_bridge.unregister()
        except Exception:
            pass
        shutil.rmtree(_ISOLATED_TEST_DIR, ignore_errors=True)

    passed = sum(1 for v in CHECKS.values() if v)
    total = len(CHECKS)
    print(json.dumps({"passed": passed, "total": total, "checks": CHECKS}, ensure_ascii=False))
    if passed != total:
        print("BAKE_MAPS_FAIL", flush=True)
        sys.exit(1)
    print("BAKE_MAPS_OK", flush=True)


if __name__ == "__main__":
    main()

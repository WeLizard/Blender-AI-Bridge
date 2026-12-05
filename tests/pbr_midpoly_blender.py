# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for TZ_MIDPOLY_PAINTING Phase 1: pbr_validate (T2) and rebuild_pbr_from_source (T3)."""

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
_ISOLATED_TEST_DIR = Path(tempfile.mkdtemp(prefix="bridge-pbr-env-"))
for _sub in ("candidates", "discovery"):
    (_ISOLATED_TEST_DIR / _sub).mkdir(parents=True, exist_ok=True)
os.environ["BLENDER_AI_BRIDGE_SLOT_ROOT"] = ""
os.environ.pop("BLENDER_AI_BRIDGE_SHARED_GPU_ROOT", None)
os.environ.setdefault("BLENDER_AI_BRIDGE_CANDIDATE_ROOT", str(_ISOLATED_TEST_DIR / "candidates"))
os.environ.setdefault("BLENDER_AI_BRIDGE_DISCOVERY_DIR", str(_ISOLATED_TEST_DIR / "discovery"))
os.environ.setdefault("BLENDER_AI_BRIDGE_OPERATIONS_LOG", str(_ISOLATED_TEST_DIR / "operations.jsonl"))
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge import principal_auth, revision_context, write_leases  # noqa: E402
from blender_ai_bridge.tools import call_tool, color_management, pbr_midpoly, vision  # noqa: E402

STATE = {"context": None, "nonce": 0}
ADMIN = None
READER = None
WRITER = None


def call_as(principal, name, arguments, lease_ctx=None):
    with principal_auth.scope(principal), write_leases.scope(lease_ctx):
        result = call_tool(name, arguments)
    if lease_ctx and principal is WRITER:
        refreshed = write_leases.MANAGER.private_after_write(principal, lease_ctx)
        if refreshed:
            STATE["context"] = refreshed
    return result, result.get("structuredContent") or {}


def acquire(principal):
    observed = call_as(principal, "observe_write_context", {})[1]
    if "scene_id" not in observed or "revision" not in observed:
        raise RuntimeError(f"Unexpected observe_write_context payload: {observed}")
    STATE["nonce"] += 1
    nonce = f"pbr-midpoly-{STATE['nonce']}"
    with principal_auth.scope(principal), write_leases.scope(None, nonce):
        result = call_tool(
            "write_lease_acquire",
            {"scene_id": observed["scene_id"], "expected_revision": observed["revision"]},
        )
    if result.get("isError"):
        raise RuntimeError(f"Could not acquire write lease: {result}")
    STATE["context"] = write_leases.MANAGER.private_delivery(principal, nonce)
    return STATE["context"]


def release(principal):
    if STATE["context"] is not None:
        call_as(principal, "write_lease_release", {}, lease_ctx=STATE["context"])
        STATE["context"] = None


def save_png(arr_rgba_01, path):
    arr = np.asarray(arr_rgba_01, dtype=np.float32)
    h, w, ch = arr.shape
    img = bpy.data.images.new("__TempSave", width=w, height=h, alpha=(ch == 4), float_buffer=False)
    try:
        if ch == 3:
            rgba = np.ones((h, w, 4), dtype=np.float32)
            rgba[:, :, :3] = arr
        else:
            rgba = arr
        img.pixels.foreach_set(rgba.ravel())
        img.filepath_raw = str(path)
        img.file_format = "PNG"
        img.save()
    finally:
        bpy.data.images.remove(img)


def load_image(path, role, created_images):
    img = bpy.data.images.load(str(path), check_existing=False)
    color_management.set_image_colorspace(img, role)
    created_images.append(img)
    return img


def pixel_sha256(image):
    buf = np.empty(len(image.pixels), dtype=np.float32)
    image.pixels.foreach_get(buf)
    return hashlib.sha256(buf.tobytes()).hexdigest()


def uv_sha256(obj):
    uv_layer = obj.data.uv_layers.active
    buf = np.empty(len(obj.data.loops) * 2, dtype=np.float32)
    uv_layer.data.foreach_get("uv", buf)
    return hashlib.sha256(buf.tobytes()).hexdigest()


def new_cube(name, location, created_objects):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
    obj = bpy.context.active_object
    obj.name = name
    created_objects.append(obj)
    return obj


def build_pbr_material(name, base_img, rough_img, metal_img, normal_img, normal_strength, created_materials, assign_to=None):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    created_materials.append(mat)
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")

    if base_img is not None:
        t_bc = nt.nodes.new("ShaderNodeTexImage")
        t_bc.image = base_img
        t_bc.location = (-500, 300)
        nt.links.new(t_bc.outputs["Color"], bsdf.inputs["Base Color"])

    if rough_img is not None:
        t_r = nt.nodes.new("ShaderNodeTexImage")
        t_r.image = rough_img
        t_r.location = (-500, 50)
        nt.links.new(t_r.outputs["Color"], bsdf.inputs["Roughness"])

    if metal_img is not None:
        t_m = nt.nodes.new("ShaderNodeTexImage")
        t_m.image = metal_img
        t_m.location = (-500, -200)
        nt.links.new(t_m.outputs["Color"], bsdf.inputs["Metallic"])

    if normal_img is not None:
        t_n = nt.nodes.new("ShaderNodeTexImage")
        t_n.image = normal_img
        t_n.location = (-720, -450)
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.location = (-420, -450)
        nm.inputs["Strength"].default_value = float(normal_strength)
        nt.links.new(t_n.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])

    if assign_to is not None:
        if assign_to.data.materials:
            assign_to.data.materials[0] = mat
        else:
            assign_to.data.materials.append(mat)
    return mat


def bake_socket_cycles(source_obj, mat, out_socket_name, directory, tag, created_objects, created_materials, created_images):
    mesh_copy = source_obj.data.copy()
    probe_obj = bpy.data.objects.new(f"BakeProbe_{tag}", mesh_copy)
    bpy.context.scene.collection.objects.link(probe_obj)
    created_objects.append(probe_obj)

    mat_copy = mat.copy()
    created_materials.append(mat_copy)
    nt = mat_copy.node_tree
    grp = next(n for n in nt.nodes if pbr_midpoly._is_rebuilt_group(n))
    if grp.node_tree is not None and grp.node_tree.users > 1:
        grp.node_tree = grp.node_tree.copy()
    out_node = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    emit = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(grp.outputs[out_socket_name], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out_node.inputs["Surface"])

    target_img = bpy.data.images.new(f"BakeTarget_{tag}", width=32, height=32, alpha=True, float_buffer=True)
    target_img.colorspace_settings.is_data = True
    created_images.append(target_img)

    tex_node = nt.nodes.new("ShaderNodeTexImage")
    tex_node.image = target_img
    nt.nodes.active = tex_node
    tex_node.select = True

    probe_obj.data.materials.clear()
    probe_obj.data.materials.append(mat_copy)

    bpy.ops.object.select_all(action="DESELECT")
    probe_obj.select_set(True)
    bpy.context.view_layer.objects.active = probe_obj

    scene = bpy.context.scene
    saved_engine = scene.render.engine
    saved_device = scene.cycles.device
    saved_samples = scene.cycles.samples
    saved_filter = scene.cycles.pixel_filter_type
    try:
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = 1
        scene.cycles.pixel_filter_type = "BOX"
        res = bpy.ops.object.bake(type="EMIT", use_clear=True, margin=0)
        if "FINISHED" not in res:
            raise RuntimeError(f"Cycles bake returned {res}")
    finally:
        scene.render.engine = saved_engine
        scene.cycles.device = saved_device
        scene.cycles.samples = saved_samples
        scene.cycles.pixel_filter_type = saved_filter

    buf = np.empty(32 * 32 * 4, dtype=np.float32)
    target_img.pixels.foreach_get(buf)
    rgba = buf.reshape(-1, 4)
    covered = rgba[:, 3] > 0.5
    return rgba[covered, 0] if covered.any() else rgba[:, 0]


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    directory = Path(tempfile.mkdtemp(prefix="bridge-pbr-midpoly-"))
    created_objects = []
    created_materials = []
    created_images = []
    checks = {}

    try:
        # ----------------------------------------------------------------
        # 1. T2 Plastic Tripo fixture (Albedo 8/255, flat Roughness 0.5, Metallic 0.4, Normal strength 0.85)
        # ----------------------------------------------------------------
        save_png(np.full((32, 32, 3), 8.0 / 255.0, dtype=np.float32), directory / "tripo_bc.png")
        save_png(np.full((32, 32, 3), 0.5, dtype=np.float32), directory / "tripo_rough.png")
        save_png(np.full((32, 32, 3), 0.4, dtype=np.float32), directory / "tripo_metal.png")
        norm_flat = np.zeros((32, 32, 3), dtype=np.float32)
        norm_flat[:, :, 0] = 0.5
        norm_flat[:, :, 1] = 0.5
        norm_flat[:, :, 2] = 1.0
        save_png(norm_flat, directory / "flat_norm.png")

        tripo_cube = new_cube("TripoPlasticCube", (0, 0, 0), created_objects)
        build_pbr_material(
            "TripoPlasticMat",
            load_image(directory / "tripo_bc.png", "srgb", created_images),
            load_image(directory / "tripo_rough.png", "data", created_images),
            load_image(directory / "tripo_metal.png", "data", created_images),
            load_image(directory / "flat_norm.png", "data", created_images),
            0.85,
            created_materials,
            assign_to=tripo_cube,
        )

        rev_before = vision._scene_revision()
        res_t, env_t = call_as(READER, "pbr_validate", {"object_id": "TripoPlasticCube"})
        rev_after = vision._scene_revision()
        d_t = ((env_t.get("data") or {}).get("materials") or [{}])[0]
        ch_t = d_t.get("channels") or {}
        checks["t2_reader_no_lease_ok"] = not res_t.get("isError") and env_t.get("status") == "complete"
        checks["t2_readonly_no_rev_change"] = (rev_before == rev_after) and ((env_t.get("data") or {}).get("undo_pushed") is False)
        checks["t2_plastic_overall_fail"] = d_t.get("verdict") == "fail"
        checks["t2_plastic_albedo_fail"] = (
            ch_t.get("albedo", {}).get("verdict") == "fail"
            and ch_t.get("albedo", {}).get("below_min_ratio") == 1.0
        )
        checks["t2_plastic_roughness_fail"] = (
            ch_t.get("roughness", {}).get("verdict") == "fail"
            and ch_t.get("roughness", {}).get("is_flat") is True
            and ch_t.get("roughness", {}).get("std", 1.0) < 0.001
        )
        checks["t2_plastic_metallic_fail"] = (
            ch_t.get("metallic", {}).get("verdict") == "fail"
            and ch_t.get("metallic", {}).get("intermediate_ratio") == 1.0
        )
        checks["t2_plastic_normal_warn"] = (
            ch_t.get("normal", {}).get("verdict") == "warn"
            and ch_t.get("normal", {}).get("max_strength") == 0.85
        )

        # ----------------------------------------------------------------
        # 2. T2 Baked-lighting gradient fixture on UV sphere
        # ----------------------------------------------------------------
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, location=(3, 0, 0))
        sphere = bpy.context.active_object
        sphere.name = "BakedLightSphere"
        created_objects.append(sphere)

        ys = np.linspace(0.20, 0.85, 64, dtype=np.float32)[:, None, None]
        grad_rgb = np.broadcast_to(ys, (64, 64, 3)).copy()
        save_png(grad_rgb, directory / "baked_light_bc.png")
        rough_var = np.broadcast_to(np.linspace(0.25, 0.75, 64, dtype=np.float32)[None, :, None], (64, 64, 3)).copy()
        save_png(rough_var, directory / "ref_rough.png")
        metal_zero = np.zeros((64, 64, 3), dtype=np.float32)
        save_png(metal_zero, directory / "ref_metal_zero.png")

        build_pbr_material(
            "BakedLightMat",
            load_image(directory / "baked_light_bc.png", "srgb", created_images),
            load_image(directory / "ref_rough.png", "data", created_images),
            load_image(directory / "ref_metal_zero.png", "data", created_images),
            None,
            0.0,
            created_materials,
            assign_to=sphere,
        )
        res_bl, env_bl = call_as(READER, "pbr_validate", {"object_id": "BakedLightSphere"})
        bl_mat = ((env_bl.get("data") or {}).get("materials") or [{}])[0]
        bl_albedo = (bl_mat.get("channels") or {}).get("albedo") or {}
        checks["t2_baked_light_detected"] = (
            not res_bl.get("isError")
            and bl_albedo.get("baked_lighting", {}).get("checked") is True
            and bl_albedo.get("baked_lighting", {}).get("correlation_r", 0.0) >= 0.75
            and bl_albedo.get("verdict") == "fail"
            and "baked_lighting_gradient" in bl_albedo.get("issues", [])
        )

        # Unlit checkerboard on UV sphere must NOT trigger baked_lighting false positive
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, location=(3, 3, 0))
        checker_sphere = bpy.context.active_object
        checker_sphere.name = "UnlitCheckerSphere"
        created_objects.append(checker_sphere)
        chk = np.full((64, 64, 3), 70.0 / 255.0, dtype=np.float32)
        yy, xx = np.indices((64, 64))
        chk[((yy // 8) + (xx // 8)) % 2 == 0] = 190.0 / 255.0
        save_png(chk, directory / "unlit_checker_bc.png")
        build_pbr_material(
            "UnlitCheckerMat",
            load_image(directory / "unlit_checker_bc.png", "srgb", created_images),
            load_image(directory / "ref_rough.png", "data", created_images),
            load_image(directory / "ref_metal_zero.png", "data", created_images),
            None,
            0.0,
            created_materials,
            assign_to=checker_sphere,
        )
        _, env_chk = call_as(READER, "pbr_validate", {"object_id": "UnlitCheckerSphere"})
        chk_mat = ((env_chk.get("data") or {}).get("materials") or [{}])[0]
        chk_bl = ((chk_mat.get("channels") or {}).get("albedo") or {}).get("baked_lighting") or {}
        checks["t2_unlit_checker_sphere_passes"] = (
            chk_mat.get("verdict") == "pass"
            and chk_bl.get("checked") is True
            and chk_bl.get("correlation_r", 1.0) < 0.3
        )

        # ----------------------------------------------------------------
        # 3. T2 M-01 contract checks (wrong colorspace, direct normal) & FWN valid asset
        # ----------------------------------------------------------------
        bc_clean = np.full((64, 64, 3), 120.0 / 255.0, dtype=np.float32)
        save_png(bc_clean, directory / "clean_bc.png")

        # 3a. Wrong colorspace on roughness (sRGB instead of Non-Color) + direct image -> Normal
        bad_contract_cube = new_cube("BadContractCube", (6, 0, 0), created_objects)
        bad_mat = build_pbr_material(
            "BadContractMat",
            load_image(directory / "clean_bc.png", "srgb", created_images),
            load_image(directory / "ref_rough.png", "srgb", created_images),
            None,
            None,
            0.0,
            created_materials,
            assign_to=bad_contract_cube,
        )
        t_direct_n = bad_mat.node_tree.nodes.new("ShaderNodeTexImage")
        t_direct_n.image = load_image(directory / "flat_norm.png", "data", created_images)
        bsdf_bad = next(n for n in bad_mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bad_mat.node_tree.links.new(t_direct_n.outputs["Color"], bsdf_bad.inputs["Normal"])

        _, env_bc = call_as(READER, "pbr_validate", {"object_id": "BadContractCube"})
        bc_rep = ((env_bc.get("data") or {}).get("materials") or [{}])[0]
        checks["t2_m01_wrong_colorspace_flagged"] = any(
            item.get("code") == "data_color_transform"
            for item in (bc_rep.get("contract_checks") or {}).get("colorspace_issues", [])
        )
        checks["t2_direct_normal_link_fail"] = (
            (bc_rep.get("channels") or {}).get("normal", {}).get("verdict") == "fail"
            and (bc_rep.get("channels") or {}).get("normal", {}).get("direct_image_link") is True
        )

        # 3b. FWN valid asset without Normal Map
        fwn_cube = new_cube("FwnCube", (9, 0, 0), created_objects)
        build_pbr_material(
            "FwnMat",
            load_image(directory / "clean_bc.png", "srgb", created_images),
            load_image(directory / "ref_rough.png", "data", created_images),
            load_image(directory / "ref_metal_zero.png", "data", created_images),
            None,
            0.0,
            created_materials,
            assign_to=fwn_cube,
        )
        _, env_fwn = call_as(READER, "pbr_validate", {"object_id": "FwnCube"})
        fwn_rep = ((env_fwn.get("data") or {}).get("materials") or [{}])[0]
        checks["t2_fwn_no_normal_map_passes"] = (
            fwn_rep.get("verdict") == "pass"
            and (fwn_rep.get("channels") or {}).get("normal", {}).get("verdict") == "pass"
            and (fwn_rep.get("channels") or {}).get("normal", {}).get("mode") == "fwn_or_procedural"
        )

        # ----------------------------------------------------------------
        # 4. T2 Clean reference PBR with 1px anti-aliased Metallic border
        # ----------------------------------------------------------------
        ref_bc = np.broadcast_to(np.linspace(60.0 / 255.0, 200.0 / 255.0, 64, dtype=np.float32)[None, :, None], (64, 64, 3)).copy()
        save_png(ref_bc, directory / "ref_bc.png")
        metal_aa = np.zeros((64, 64, 3), dtype=np.float32)
        metal_aa[:, 31, :] = 0.5
        metal_aa[:, 32:, :] = 1.0
        save_png(metal_aa, directory / "ref_metal_aa.png")

        ref_cube = new_cube("RefPbrCube", (12, 0, 0), created_objects)
        build_pbr_material(
            "RefPbrMat",
            load_image(directory / "ref_bc.png", "srgb", created_images),
            load_image(directory / "ref_rough.png", "data", created_images),
            load_image(directory / "ref_metal_aa.png", "data", created_images),
            load_image(directory / "flat_norm.png", "data", created_images),
            0.4,
            created_materials,
            assign_to=ref_cube,
        )
        _, env_ref = call_as(READER, "pbr_validate", {"object_id": "RefPbrCube"})
        ref_rep = ((env_ref.get("data") or {}).get("materials") or [{}])[0]
        ref_m = (ref_rep.get("channels") or {}).get("metallic") or {}
        checks["t2_reference_pbr_passes"] = (
            ref_rep.get("verdict") == "pass"
            and all((ref_rep.get("channels") or {})[k].get("verdict") == "pass" for k in ("albedo", "roughness", "metallic", "normal"))
            and (ref_rep.get("contract_checks") or {}).get("verdict") == "pass"
        )
        checks["t2_metallic_aa_border_forgiven"] = (
            ref_m.get("border_intermediate_ratio", 0.0) > 0.0
            and ref_m.get("non_border_intermediate_ratio", 1.0) == 0.0
        )

        # ----------------------------------------------------------------
        # 5. T2 Relaxed profile check on clean smooth painted metal
        # ----------------------------------------------------------------
        smooth_cube = new_cube("SmoothMetalCube", (15, 0, 0), created_objects)
        smooth_mat = build_pbr_material(
            "SmoothMetalMat",
            load_image(directory / "clean_bc.png", "srgb", created_images),
            None,
            None,
            None,
            0.0,
            created_materials,
            assign_to=smooth_cube,
        )
        bsdf_sm = next(n for n in smooth_mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bsdf_sm.inputs["Roughness"].default_value = 0.35
        bsdf_sm.inputs["Metallic"].default_value = 1.0
        _, env_sm_strict = call_as(READER, "pbr_validate", {"object_id": "SmoothMetalCube", "profile": "midpoly_tripo"})
        _, env_sm_relaxed = call_as(READER, "pbr_validate", {"object_id": "SmoothMetalCube", "profile": "relaxed"})
        sm_strict_r = (((env_sm_strict.get("data") or {}).get("materials") or [{}])[0].get("channels") or {}).get("roughness") or {}
        sm_relaxed_m = ((env_sm_relaxed.get("data") or {}).get("materials") or [{}])[0]
        checks["t2_relaxed_profile_warns_not_fails"] = (
            sm_strict_r.get("verdict") == "fail"
            and (sm_relaxed_m.get("channels") or {}).get("roughness", {}).get("verdict") == "warn"
            and sm_relaxed_m.get("verdict") == "warn"
        )

        # ----------------------------------------------------------------
        # 6. T3 rebuild_pbr_from_source + S3 + idempotency + Cycles bake check
        # ----------------------------------------------------------------
        # Create Base Color with dark matte (55/255) and bright metallic (225/255 -> linear 0.753 > 0.72) stripes
        salvage_bc_arr = np.full((64, 64, 3), 55.0 / 255.0, dtype=np.float32)
        salvage_bc_arr[:, 32:, :] = 225.0 / 255.0
        save_png(salvage_bc_arr, directory / "salvage_bc.png")

        salvage_bc_img = load_image(directory / "salvage_bc.png", "srgb", created_images)
        salvage_cube = new_cube("TripoSalvageCube", (18, 0, 0), created_objects)
        salvage_mat = build_pbr_material(
            "TripoSalvageMat",
            salvage_bc_img,
            load_image(directory / "tripo_rough.png", "data", created_images),
            load_image(directory / "tripo_metal.png", "data", created_images),
            load_image(directory / "flat_norm.png", "data", created_images),
            0.9,
            created_materials,
            assign_to=salvage_cube,
        )
        bc_sha_before = pixel_sha256(salvage_bc_img)
        uv_sha_before = uv_sha256(salvage_cube)

        # S3 checks: reader forbidden; writer without lease refused
        res_r, env_r = call_as(READER, "rebuild_pbr_from_source", {"object_id": "TripoSalvageCube"})
        res_wl, env_wl = call_as(WRITER, "rebuild_pbr_from_source", {"object_id": "TripoSalvageCube"})
        checks["t3_s3_reader_forbidden"] = res_r.get("isError") is True and "ROLE_FORBIDDEN" in json.dumps(env_r)
        checks["t3_s3_writer_requires_lease"] = res_wl.get("isError") is True and "LEASE_REQUIRED" in json.dumps(env_wl)

        lease = acquire(WRITER)

        # dry_run leaves node count unchanged
        nodes_before_dry = len(salvage_mat.node_tree.nodes)
        res_dry, env_dry = call_as(WRITER, "rebuild_pbr_from_source", {"object_id": "TripoSalvageCube", "dry_run": True}, lease_ctx=lease)
        checks["t3_dry_run_no_mutation"] = (
            not res_dry.get("isError")
            and ((env_dry.get("data") or {}).get("materials") or [{}])[0].get("status") == "dry_run"
            and len(salvage_mat.node_tree.nodes) == nodes_before_dry
        )

        # First real rebuild
        lease = STATE["context"]
        res_rb1, env_rb1 = call_as(WRITER, "rebuild_pbr_from_source", {"object_id": "TripoSalvageCube"}, lease_ctx=lease)
        rb1_mat = ((env_rb1.get("data") or {}).get("materials") or [{}])[0]
        grp_nodes = [n for n in salvage_mat.node_tree.nodes if pbr_midpoly._is_rebuilt_group(n)]
        grp = grp_nodes[0] if grp_nodes else None
        nm_node = next((n for n in salvage_mat.node_tree.nodes if n.type == "NORMAL_MAP"), None)
        bevel_in_grp = grp.node_tree.nodes.get("bevel") if (grp and grp.node_tree) else None
        checks["t3_rebuild_created_single_group"] = (
            not res_rb1.get("isError")
            and rb1_mat.get("status") == "rebuilt"
            and rb1_mat.get("reused_group") is False
            and len(grp_nodes) == 1
        )
        checks["t3_preserved_clamped_normal_map"] = (
            nm_node is not None
            and round(float(nm_node.inputs["Strength"].default_value), 4) == 0.45
            and grp is not None
            and grp.inputs["Normal"].is_linked
            and grp.inputs["Normal"].links[0].from_node == nm_node
            and bevel_in_grp is not None
            and bevel_in_grp.inputs["Normal"].is_linked
        )

        # Validate rebuilt material via pbr_validate
        _, env_val_after = call_as(READER, "pbr_validate", {"object_id": "TripoSalvageCube"})
        val_after = ((env_val_after.get("data") or {}).get("materials") or [{}])[0]
        val_ch = val_after.get("channels") or {}
        checks["t3_validate_after_rebuild_passes"] = (
            val_after.get("verdict") == "pass"
            and val_ch.get("roughness", {}).get("std", 0.0) >= 0.03
            and val_ch.get("metallic", {}).get("intermediate_ratio") == 0.0
            and val_ch.get("metallic", {}).get("zero_ratio", 0.0) > 0.4
            and val_ch.get("metallic", {}).get("one_ratio", 0.0) > 0.4
            and val_ch.get("normal", {}).get("verdict") == "pass"
        )

        # Real Cycles EMIT bake cross-check of BAB_REBUILT_PBR outputs
        rough_baked = bake_socket_cycles(
            salvage_cube, salvage_mat, "Roughness", directory, "rough",
            created_objects, created_materials, created_images,
        )
        metal_baked = bake_socket_cycles(
            salvage_cube, salvage_mat, "Metallic", directory, "metal",
            created_objects, created_materials, created_images,
        )
        metal_dist_to_binary = float(np.max(np.minimum(np.abs(metal_baked), np.abs(metal_baked - 1.0))))
        checks["t3_cycles_bake_roughness_std_ge_0_03"] = len(rough_baked) >= 64 and float(np.std(rough_baked)) >= 0.03
        checks["t3_cycles_bake_metallic_strictly_binary"] = (
            len(metal_baked) >= 64
            and metal_dist_to_binary <= 1e-6
            and float(np.mean(metal_baked < 0.1)) > 0.35
            and float(np.mean(metal_baked > 0.9)) > 0.35
        )

        # Repeat rebuild on same material -> idempotent
        lease = STATE["context"]
        res_rb2, env_rb2 = call_as(WRITER, "rebuild_pbr_from_source", {"object_id": "TripoSalvageCube", "rough_min": 0.24}, lease_ctx=lease)
        rb2_mat = ((env_rb2.get("data") or {}).get("materials") or [{}])[0]
        checks["t3_repeat_rebuild_idempotent"] = (
            not res_rb2.get("isError")
            and rb2_mat.get("reused_group") is True
            and rb2_mat.get("bab_rebuilt_pbr_count") == 1
            and rb2_mat.get("node_count_before") == rb2_mat.get("node_count_after")
            and rb2_mat.get("group_node_count_before") == rb2_mat.get("group_node_count_after")
        )
        checks["t3_base_color_and_uv_bit_identical"] = (
            pixel_sha256(salvage_bc_img) == bc_sha_before
            and uv_sha256(salvage_cube) == uv_sha_before
        )

        # Rebuild without Normal Map -> internal group_input.Normal -> bevel.Normal MUST NOT be linked
        no_norm_cube = new_cube("NoNormSalvageCube", (21, 0, 0), created_objects)
        no_norm_mat = build_pbr_material(
            "NoNormSalvageMat",
            salvage_bc_img,
            load_image(directory / "tripo_rough.png", "data", created_images),
            None,
            None,
            0.0,
            created_materials,
            assign_to=no_norm_cube,
        )
        lease = STATE["context"]
        res_nn, env_nn = call_as(WRITER, "rebuild_pbr_from_source", {"object_id": "NoNormSalvageCube"}, lease_ctx=lease)
        nn_grp = next(n for n in no_norm_mat.node_tree.nodes if pbr_midpoly._is_rebuilt_group(n))
        nn_bevel = nn_grp.node_tree.nodes.get("bevel")
        checks["t3_no_normal_map_unlinks_bevel_group_input"] = (
            not res_nn.get("isError")
            and not nn_grp.inputs["Normal"].is_linked
            and nn_bevel is not None
            and not nn_bevel.inputs["Normal"].is_linked
        )

    finally:
        release(WRITER)
        for obj in reversed(created_objects):
            if obj.name in bpy.data.objects:
                mesh = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                if mesh and mesh.users == 0 and mesh.name in bpy.data.meshes:
                    bpy.data.meshes.remove(mesh)
        for mat in reversed(created_materials):
            if mat.name in bpy.data.materials and mat.users == 0:
                bpy.data.materials.remove(mat)
        for ng in list(bpy.data.node_groups):
            if ng.users == 0:
                bpy.data.node_groups.remove(ng)
        for img in reversed(created_images):
            if img.name in bpy.data.images and img.users == 0:
                bpy.data.images.remove(img)
        shutil.rmtree(directory, ignore_errors=True)
        shutil.rmtree(_ISOLATED_TEST_DIR, ignore_errors=True)

    summary = {"checks": checks, "passed": sum(1 for v in checks.values() if v), "total": len(checks)}
    print(json.dumps(summary, indent=2))
    print("PBR_MIDPOLY_OK" if all(checks.values()) else "PBR_MIDPOLY_FAIL")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    credential = "fixture-local-admin"
    principal_auth.AUTHORITY = principal_auth.Authority(credential)
    write_leases.MANAGER = write_leases.LeaseManager(principal_auth.AUTHORITY.validate)
    revision_context.initialize(principal_auth.AUTHORITY.host_epoch)
    ADMIN = principal_auth.AUTHORITY.authenticate(credential)
    reader_cred = principal_auth.AUTHORITY.grant("reader")["credential"]
    READER = principal_auth.AUTHORITY.authenticate(reader_cred, principal_auth.AUTHORITY.host_epoch)
    writer_cred = principal_auth.AUTHORITY.grant("writer")["credential"]
    WRITER = principal_auth.AUTHORITY.authenticate(writer_cred, principal_auth.AUTHORITY.host_epoch)
    with principal_auth.scope(ADMIN):
        sys.exit(main())

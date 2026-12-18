# SPDX-License-Identifier: GPL-3.0-or-later
"""Tool registry shared by the HTTP bridge and the MCP proxy."""

from __future__ import annotations

import json
from contextlib import nullcontext
import time
import traceback

from .errors import ToolError
from .. import authority_guard, effect_manifest
from . import lease_tools, project_save, propbr_jobs, recovery
from . import agent_desk, edit_material, bridge_admin, garment
from . import slots, slot_jobs, slot_operations, candidate_tasks
from . import addons, animation, api, assembly, asset_catalogs, assets, bake_maps, character_acceptance, checkpoints, comfy_jobs, comfy_queue, comfy_templates, contract, contract_extra, deformation, diagnostic, documentation, export_scene, geometry, glb_character, inspection, material_layers, materials, mesh_inspect, mesh_query, moodboard, node_trees, observation_transform, operations, paint_projects, pbr_midpoly, projects, render, render_jobs, rig_studio, rules, scene, scene_graph, scenes, schema, script, skin_query, spatial, terrain, texture_alignment, ui, uv_artifacts, uv_metrics, uv_overlap, verify, viewport, vision

_GROUPS = (
    lease_tools.TOOLS,
    project_save.TOOLS,
    recovery.TOOLS,
    slots.TOOLS,
    slot_jobs.TOOLS,
    slot_operations.TOOLS,
    candidate_tasks.TOOLS,
    addons.TOOLS,
    rig_studio.TOOLS,
    character_acceptance.TOOLS,
    glb_character.TOOLS,
    api.TOOLS,
    documentation.TOOLS,
    scene.TOOLS,
    script.TOOLS,
    render.TOOLS,
    diagnostic.TOOLS,
    verify.TOOLS,
    inspection.TOOLS,
    animation.TOOLS,
    node_trees.TOOLS,
    contract.TOOLS,
    contract_extra.TOOLS,
    viewport.TOOLS,
    ui.TOOLS,
    mesh_inspect.TOOLS,
    mesh_query.TOOLS,
    scenes.TOOLS,
    assets.TOOLS,
    asset_catalogs.TOOLS,
    terrain.TOOLS,
    checkpoints.TOOLS,
    uv_overlap.TOOLS,
    uv_metrics.TOOLS,
    uv_artifacts.TOOLS,
    texture_alignment.TOOLS,
    comfy_queue.TOOLS,
    comfy_jobs.TOOLS,
    comfy_templates.TOOLS,
    rules.TOOLS,
    moodboard.TOOLS,
    render_jobs.TOOLS,
    propbr_jobs.TOOLS,
    materials.TOOLS,
    material_layers.TOOLS,
    pbr_midpoly.TOOLS,
    bake_maps.TOOLS,
    paint_projects.TOOLS,
    deformation.TOOLS,
    assembly.TOOLS,
    spatial.TOOLS,
    scene_graph.TOOLS,
    operations.TOOLS,
    projects.TOOLS,
    {"list_observations": vision.TOOLS["list_observations"]},
    observation_transform.TOOLS,
    export_scene.TOOLS,
    geometry.TOOLS,
    agent_desk.TOOLS,
    edit_material.TOOLS,
    garment.TOOLS,
    skin_query.TOOLS,
    bridge_admin.TOOLS,
)
TOOLS = {}
for _group in _GROUPS:
    TOOLS.update(_group)
effect_manifest.verify_registry(TOOLS)

CONTRACT_TOOLS = {
    "save_scene_copy", "cleanup_scene_copy", "slot_open", "slot_list", "slot_heartbeat", "slot_close", "slot_transform", "slot_publish",
    "render_views", "slot_job_status", "slot_job_cancel", "slot_job_cleanup",
    "slot_set_pose", "slot_set_shape_keys", "slot_set_visibility", "slot_measure",
    "candidate_inspect", "candidate_translate", "candidate_status", "candidate_accept",
    "candidate_list", "candidate_cancel",
    "get_capabilities", "observe_scene", "inspect_object", "inspect_rig",
    "inspect_character_source", "inspect_glb_character",
    "capture_views", "crop_observation", "pick_surface", "measure_geometry",
    "analyze_reference", "plan_next_view", "compare_observations", "validate_task_result",
    "viewport_state", "viewport_frame", "viewport_navigate",
    "ui_context", "ui_observe", "ui_act", "ui_call_status",
    "list_scenes", "create_scene", "switch_scene",
    "list_asset_libraries", "search_asset_library", "inspect_asset", "append_library_asset", "assign_asset_catalog",
    "list_terrain_assets", "import_terrain_asset",
    "create_checkpoint", "list_checkpoints", "restore_checkpoint", "transform_observation",
    "inspect_uv_overlap", "inspect_uv_metrics", "inspect_uv_artifacts", "inspect_evaluated_mesh", "inspect_texture_alignment",
    "mesh_snapshot", "mesh_query", "mesh_path_candidates", "mesh_loop_candidates", "mesh_uv_trial", "mesh_uv_commit",
    "submit_render_job", "submit_export_job", "get_render_job", "list_render_jobs", "cancel_render_job",
    "describe_propbr_operation", "submit_propbr_job",
    "inspect_material", "inspect_paint_channels", "inspect_paint_layer_stack",
    "inspect_assembly", "inspect_spatial_constraints", "measure_groups", "move_groups",
    "scene_graph_query", "list_recent_projects", "save_current_blend",
    "create_layered_material", "create_procedural_material", "set_paint_layer", "remove_paint_layer",
    "pbr_validate", "rebuild_pbr_from_source", "bake_mesh_maps",
    "save_paint_project", "list_paint_projects", "load_paint_project", "remove_paint_project",
    "inspect_deformation", "list_asset_catalogs", "inspect_animation", "inspect_node_tree",
    "open_recent_project",
    "list_operations", "get_operation", "operations_for_object", "operation_history_summary",
    "comfy_queue", "submit_comfy_workflow", "get_comfy_job", "cancel_comfy_job",
    "list_comfy_templates", "submit_comfy_template",
    "add_rule", "list_rules", "update_rule", "remove_rule",
    "add_moodboard_image", "list_moodboard_images", "inspect_moodboard_image", "crop_moodboard_image",
    "arrange_moodboard_grid", "view_moodboard_video",
    "search_documentation",
    "bridge_clients", "set_operation_lease", "prune_operations", "clear_operations",
}


def list_tools():
    return [
        {
            "name": name,
            "description": spec["description"],
            "inputSchema": spec["inputSchema"],
            "annotations": spec.get("annotations", {}),
        }
        for name, spec in sorted(TOOLS.items())
    ]


def call_tool(name, arguments):
    try:
        authority_guard.fast_check(name,arguments)
    except ValueError as exc:
        return contract._error(str(exc).split(":",1)[0],str(exc))
    spec = TOOLS.get(name)
    if spec is None:
        return _text({"error": f"Unknown tool '{name}'", "available": sorted(TOOLS)}, is_error=True)
    arguments = arguments or {}
    if not isinstance(arguments, dict):
        return _text({"error": "Arguments must be an object"}, is_error=True)
    violations = schema.validate(arguments, spec["inputSchema"])
    if violations:
        if name in CONTRACT_TOOLS:
            return contract._error(
                "INVALID_INPUT", "Arguments do not match inputSchema", {"violations": violations[:20]}
            )
        return _text({"error": "Arguments do not match inputSchema", "violations": violations[:20]}, is_error=True)
    started = time.monotonic()
    authority = None
    # Trusted callbacks only: these stop before any live-scene effect. Holding
    # actual slot admission here preserves managed/owner/GPU policy precedence.
    early = name in {"observe_scene", "capture_views", "render_viewport", "render_scene_image"}
    try:
        if early:
            slots.initialize()
        with slots.admission(name) if early else nullcontext():
            preflight = None
            if name == "observe_scene":
                preflight = contract._preflight_observe_scene(**arguments)
            elif name == "capture_views":
                preflight = contract_extra._preflight_capture_views(**arguments)
            elif name == "render_viewport":
                preflight = render._preflight_render_viewport(**arguments)
            elif name == "render_scene_image":
                preflight = render._preflight_render_scene_image(**arguments)
            if preflight is not None:
                authority_guard.fast_check(name, arguments)
                return preflight
            with authority_guard.admit(name,arguments) as authority:
                if not early and name not in {"recovery_preview", "recovery_apply"}:
                    slots.initialize()
                with nullcontext() if early else slots.admission(name):
                    result = spec["fn"](**arguments)
                result = result if isinstance(result, dict) and "content" in result else _text(result, is_error=isinstance(result, dict) and result.get("success") is False)
                authority['success'] = not result.get('isError',False)
    except ToolError as exc:
        if early and authority is None:
            try:
                authority_guard.fast_check(name, arguments)
            except ValueError as denied:
                return contract._error(str(denied).split(":", 1)[0], str(denied))
        if name in CONTRACT_TOOLS:
            response = contract._error("INVALID_INPUT", str(exc), {"error_type": "invalid_request"})
        else:
            response = _text({"error": str(exc), "error_type": "invalid_request"}, is_error=True)
        if name != "recovery_preview":
            _log_operation(name, arguments, response, started, authority)
        return response
    except ValueError as exc:
        response = contract._error(str(exc).split(":", 1)[0], str(exc))
        if name != "recovery_preview":
            _log_operation(name, arguments, response, started, authority)
        return response
    except Exception as exc:
        response = _text(
            {
                "error": f"{type(exc).__name__}: {exc}",
                "error_type": "tool_failed",
                "traceback": traceback.format_exc(limit=6),
            },
            is_error=True,
        )
        if name != "recovery_preview":
            _log_operation(name, arguments, response, started, authority)
        return response
    response = result if isinstance(result, dict) and "content" in result else _text(result, is_error=isinstance(result, dict) and result.get("success") is False)
    if name != "recovery_preview":
        _log_operation(name, arguments, response, started, authority)
    return response


def _log_operation(name, arguments, result, started, authority=None):
    try:
        if authority is not None and "_standard_revision" in authority:
            operations.record_operation(name, arguments, result, started, scene_revision=authority["_standard_revision"])
        else:
            operations.record_operation(name, arguments, result, started)
    except Exception:
        pass


def _text(data, is_error=False):
    if isinstance(data, str):
        text = data
        structured = {"result": data}
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        structured = data if isinstance(data, dict) else {"result": data}
    return {"content": [{"type": "text", "text": text}], "structuredContent": structured, "isError": is_error}

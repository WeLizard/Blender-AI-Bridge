# SPDX-License-Identifier: GPL-3.0-or-later
"""Trusted exhaustive effect declarations. Tool hints/names/client metadata confer no trust."""
from types import MappingProxyType

_ROWS={}
def _declare(names,effects,roles=('writer','admin'),target='live',completion='synchronous'):
    for name in names.split():
        if name in _ROWS:raise RuntimeError('duplicate trusted effect declaration: '+name)
        _ROWS[name]=MappingProxyType({'effects':tuple(effects),'roles':frozenset(roles),'target':target,'completion_mode':completion})

_declare('''list_addons inspect_addon inspect_animation inspect_api inspect_assembly list_asset_libraries search_asset_library list_asset_catalogs
get_capabilities inspect_object inspect_rig measure_geometry plan_next_view validate_task_result search_documentation inspect_geometry inspect_glb_character
inspect_material inspect_paint_channels inspect_paint_layer_stack inspect_mesh_seams inspect_evaluated_mesh inspect_uv_map inspect_node_tree
scene_overview scene_hierarchy get_object_details list_scene_meshes list_scenes scene_graph_query inspect_spatial_constraints measure_groups inspect_uv_metrics inspect_uv_artifacts inspect_uv_overlap
list_recent_projects list_checkpoints list_operations get_operation operations_for_object operation_history_summary bridge_clients list_rules list_terrain_assets
list_paint_projects list_moodboard_images viewport_state ui_context list_observations pick_surface vision_pick_surface
vision_get_capabilities list_comfy_templates rig_studio_contract observe_write_context verify_geometry''',('live_read',),('reader','writer','admin'))
_declare('''observe_scene capture_views render_viewport render_scene_image render_diagnostic_pass ui_observe inspect_character_source inspect_scene inspect_deformation compare_observations vision_compare_observations inspect_moodboard_image''',('live_read','transient_live_write','private_workspace_write'))
_declare('''crop_observation transform_observation crop_moodboard_image view_image vision_crop_observation''',('live_read','private_workspace_write'))
_declare('vision_observe_scene',('live_read','transient_live_write','private_workspace_write'))
_declare('''append_library_asset import_terrain_asset create_scene switch_scene create_layered_material create_procedural_material set_paint_layer remove_paint_layer
place_camera move_groups load_paint_project add_moodboard_image arrange_moodboard_grid view_moodboard_video''',('live_write',))
_declare('''assign_asset_catalog create_checkpoint export_scene save_paint_project remove_paint_project add_rule update_rule remove_rule prune_operations clear_operations''',('external_write',))
_declare('''execute_bpy_script call_addon_operator rig_studio_command''',('admin_opaque','live_write','external_write'),('admin',))
_declare('viewport_frame viewport_navigate',('transient_live_write',))
_declare('ui_act',('admin_opaque','transient_live_write'),('admin',))
_declare('''open_recent_project restore_checkpoint''',('live_write',),completion='deferred_unsupported')
_declare('save_current_blend',('live_write','external_write'))
_declare('''submit_render_job submit_export_job bake_mesh_maps submit_comfy_workflow submit_comfy_template analyze_reference segment_reference''',('external_write',),completion='owned_job')
_declare('describe_propbr_operation',('live_read',),('reader','writer','admin'))
_declare('submit_propbr_job',('private_workspace_write',),target='private_workspace',completion='owned_job')
_declare('''get_render_job list_render_jobs get_comfy_job ui_call_status''',('job_status',),('reader','writer','admin'),target='owned_job')
_declare('''cancel_render_job cancel_comfy_job''',('job_control',),target='owned_job')
_declare('''candidate_inspect candidate_status candidate_list slot_list slot_job_status''',('job_status',),('reader','writer','admin'),target='private_workspace')
_declare('''candidate_translate save_scene_copy slot_open''',('private_workspace_write',),target='private_workspace',completion='owned_job')
_declare('''candidate_cancel cleanup_scene_copy slot_heartbeat slot_close slot_job_cancel slot_job_cleanup''',('job_control',),target='private_workspace')
_declare('''slot_transform slot_set_pose slot_set_shape_keys slot_set_visibility slot_publish render_views''',('private_workspace_write',),target='managed_child')
_declare('inspect_asset',('private_workspace_write',),target='private_workspace')
_declare('candidate_accept',('external_write',))
_declare('comfy_queue',('live_read',),('admin',))
_declare('slot_measure',('live_read',),('reader','writer','admin'),target='managed_child')
_declare('''set_operation_lease write_lease_acquire write_lease_renew write_lease_release''',('authority_control',))
_declare('recovery_preview recovery_apply',('authority_control',),('admin',),target='recovery_storage')
_declare('write_lease_status',('authority_control',),('reader','writer','admin'))
_declare('overlay_list edit_journal',('live_read',),('reader','writer','admin'))
_declare('overlay_draw overlay_clear',('transient_live_write',))
_declare('set_addon_preferences',('live_write','external_write'))
_declare('check_weights',('live_read',),('reader','writer','admin'))
_declare('inspect_vertex_weights inspect_weight_asymmetry inspect_bone_weight_zone',('live_read',),('reader','writer','admin'))
_declare('pbr_validate',('live_read',),('reader','writer','admin'))
_declare('garment_penetration',('live_read','transient_live_write'))
_declare('assign_edit_material transfer_weights_robust',('live_write',))
_declare('rebuild_pbr_from_source',('live_write',))
_declare('mesh_snapshot mesh_query mesh_path_candidates mesh_loop_candidates',('live_read',),('reader','writer','admin'))
_declare('inspect_texture_alignment',('live_read',),('reader','writer','admin'))
_declare('mesh_uv_trial',('live_read','private_workspace_write'),('writer','admin'),target='private_workspace')
_declare('mesh_uv_commit',('live_write',))
_declare('reload_bridge',('admin_opaque','authority_control'),('admin',))
MANIFEST=MappingProxyType(_ROWS)
CHILD_ALLOWED=frozenset('''get_capabilities scene_overview scene_hierarchy get_object_details list_scene_meshes inspect_object inspect_rig inspect_geometry inspect_animation inspect_deformation inspect_assembly
inspect_spatial_constraints measure_groups scene_graph_query inspect_evaluated_mesh inspect_uv_map inspect_mesh_seams inspect_uv_metrics inspect_uv_overlap inspect_material inspect_node_tree pbr_validate
mesh_snapshot mesh_query mesh_path_candidates mesh_loop_candidates
inspect_vertex_weights inspect_weight_asymmetry inspect_bone_weight_zone observe_write_context slot_transform slot_set_pose slot_set_shape_keys slot_set_visibility slot_measure slot_publish render_views slot_job_status slot_job_cancel slot_job_cleanup'''.split())

# execute_bpy_script with read_only=true is an inspection: it keeps the admin role (opaque code)
# but needs no write lease, so reading never waits on, consumes or loses a lease. The script tool
# reports a bounded-diff mutation as READ_ONLY_SCRIPT_CHANGED_SCENE.
_READ_ONLY_SCRIPT=MappingProxyType({'effects':('admin_opaque_read','live_read'),'roles':frozenset(('admin',)),
                                    'target':'live','completion_mode':'synchronous'})
_OVERLAY_READ=MappingProxyType({'effects':('live_read','transient_live_write'),'roles':frozenset(('writer','admin')),
                                'target':'live','completion_mode':'synchronous'})
_PURE_LIVE_READ=MappingProxyType({'effects':('live_read',),'roles':frozenset(('reader','writer','admin')),
                                  'target':'live','completion_mode':'synchronous'})

def declaration_for(name,arguments=None):
    """Trusted declaration of this call: argument-dependent variants resolved, no role checks."""
    if name=='execute_bpy_script' and isinstance(arguments,dict) and arguments.get('read_only') is True:
        return _READ_ONLY_SCRIPT
    if name in {'mesh_query','mesh_path_candidates','mesh_loop_candidates','inspect_texture_alignment'} and isinstance(arguments,dict) and arguments.get('overlay') is True:
        return _OVERLAY_READ
    if name=='mesh_uv_trial' and isinstance(arguments,dict) and arguments.get('unwrap') is False:
        return _PURE_LIVE_READ
    return MANIFEST.get(name)

def authorize(name,principal,arguments=None):
    declaration=declaration_for(name,arguments)
    if declaration is None:raise ValueError('TOOL_EFFECT_UNKNOWN')
    if principal.get('role') not in declaration['roles']:raise ValueError('ROLE_FORBIDDEN')
    if principal.get('scope') and name not in CHILD_ALLOWED:raise ValueError('CREDENTIAL_SCOPE_FORBIDDEN')
    if declaration['completion_mode']=='deferred_unsupported' or (name=='ui_act' and (arguments or {}).get('action')=='workspace.set'):
        raise ValueError('LEASE_UNSUPPORTED_DEFERRED_EFFECT')
    return declaration

def requires_lease(declaration):
    return declaration['target']=='live' and bool(set(declaration['effects']) & {'live_write','transient_live_write','private_workspace_write','external_write','admin_opaque'})

def verify_registry(registry):
    unknown=set(registry)-set(MANIFEST)
    if unknown:raise RuntimeError('TOOL_EFFECT_UNKNOWN: '+','.join(sorted(unknown)))

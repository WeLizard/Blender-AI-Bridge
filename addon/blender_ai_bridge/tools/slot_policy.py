# SPDX-License-Identifier: GPL-3.0-or-later
"""Audited managed-family dispatch classification. New tools deny by default."""
CPU = frozenset(
    {
        "scene_overview",
        "scene_hierarchy",
        "get_object_details",
        "list_scene_meshes",
        "inspect_material",
        "inspect_paint_channels",
        "inspect_animation",
        "slot_transform",
        "save_scene_copy",
        "cleanup_scene_copy",
        "slot_set_pose",
        "slot_set_shape_keys",
        "slot_set_visibility",
        "slot_measure",
        "render_views",
        "slot_job_status",
        "slot_job_cancel",
        "slot_job_cleanup",
        "slot_open",
        "slot_list",
        "slot_heartbeat",
        "slot_close",
        "slot_publish",
    }
)
GPU = frozenset({"render_viewport", "render_scene_image", "capture_views"})


# Audited root-only synchronous CPU routes; never extend child capabilities from effects/hints.
MASTER_CPU=frozenset({'observe_write_context','write_lease_acquire','write_lease_renew','write_lease_release','write_lease_status',
                      'place_camera','create_scene','switch_scene','move_groups','viewport_state','save_current_blend'})


def classify(name,child=False):
    if name in MASTER_CPU:return 'forbidden' if child else 'cpu_sync'
    return "cpu_sync" if name in CPU else "gpu_sync" if name in GPU else "forbidden"


def capabilities():
    return {
        "version": 1,
        "cpu_sync": sorted(CPU),
        "master_cpu_sync": sorted(MASTER_CPU),
        "gpu_sync": sorted(GPU),
        "default": "forbidden",
        "raw_python": False,
        "async_descendants": False,
        "security_boundary": "Cooperative bridge admission; not an OS sandbox or manual UI lock",
    }

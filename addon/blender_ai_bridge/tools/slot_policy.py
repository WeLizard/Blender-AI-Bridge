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


def classify(name):
    return "cpu_sync" if name in CPU else "gpu_sync" if name in GPU else "forbidden"


def capabilities():
    return {
        "version": 1,
        "cpu_sync": sorted(CPU),
        "gpu_sync": sorted(GPU),
        "default": "forbidden",
        "raw_python": False,
        "async_descendants": False,
        "security_boundary": "Cooperative bridge admission; not an OS sandbox or manual UI lock",
    }

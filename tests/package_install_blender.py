# SPDX-License-Identifier: GPL-3.0-or-later
"""Install a built Bridge ZIP into an isolated extension repository on F:.

Run with BLENDER_USER_EXTENSIONS pointing at an empty temporary folder. Installing an extension
makes Blender sync the wheels in <user extensions>/.local with the enabled extensions; under
--factory-startup none of the owner's extensions are enabled, so without that variable the sync
deletes their dependencies (seen 2026-12-02: cv2, PIL, networkx, requests, opencc removed).
"""

import argparse
import importlib
import json
import os
from pathlib import Path
import sys

import bpy
import addon_utils


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--outdir", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    user_extensions = Path(bpy.utils.user_resource("EXTENSIONS")).resolve()
    if not os.environ.get("BLENDER_USER_EXTENSIONS") or user_extensions.drive.upper() != "F:":
        print("PACKAGE_INSTALL_REFUSED set BLENDER_USER_EXTENSIONS to an empty folder on F: (now "
              f"{user_extensions}); the extension wheel sync would delete the owner's extension dependencies")
        raise SystemExit(2)
    output = args.outdir.resolve()
    if output.drive.upper() != "F:":
        raise AssertionError("Isolated install output must be on F:")
    repository = output / "extensions"
    repository.mkdir(parents=True, exist_ok=False)
    repo = bpy.context.preferences.extensions.repos.new(
        name="Bridge isolated validation",
        module="bridge_package_test",
        custom_directory=str(repository),
        remote_url="",
        source="USER",
    )
    result = bpy.ops.extensions.package_install_files(
        repo=repo.module, filepath=str(args.zip.resolve()), enable_on_install=True
    )
    assert result == {"FINISHED"}, result
    module = importlib.import_module("bl_ext." + repo.module + ".blender_ai_bridge")
    assert Path(module.__file__).resolve().is_relative_to(repository)
    tools = importlib.import_module(module.__name__ + ".tools")
    count = len(tools.list_tools())
    assert count == 170, count
    assert addon_utils.module_bl_info(module)["version"] == (0, 4, 108)
    names = {tool["name"] for tool in tools.list_tools()}
    assert "inspect_uv_artifacts" in names
    assert {"describe_propbr_operation", "submit_propbr_job"} <= names
    assert bpy.ops.blender_ai_bridge.propbr_submit.get_rna_type().identifier.endswith("_OT_propbr_submit")
    assert {"slot_open", "save_scene_copy", "render_views", "slot_job_status", "slot_set_pose", "slot_measure"} <= names
    assert {"candidate_inspect", "candidate_translate", "candidate_status", "candidate_accept"} <= names
    assert {"pbr_validate", "rebuild_pbr_from_source", "bake_mesh_maps"} <= names
    assert {"edit_journal", "assign_edit_material", "save_current_blend", "inspect_texture_alignment"} <= names
    assert {"mesh_snapshot", "mesh_query", "mesh_path_candidates", "mesh_loop_candidates", "mesh_uv_trial", "mesh_uv_commit"} <= names
    package_root = Path(module.__file__).resolve().parent
    assert (package_root / "tools" / "uv_artifacts.py").is_file(), "tools/uv_artifacts.py"
    assert (package_root / "tools" / "propbr_jobs.py").is_file(), "tools/propbr_jobs.py"
    for name in ("principal_auth.py", "authority_guard.py", "effect_manifest.py", "private_http.py", "write_leases.py", "revision_context.py"):
        assert (package_root / name).is_file(), name
    assert (package_root / "tools" / "lease_tools.py").is_file(), "tools/lease_tools.py"
    assert (package_root / "tools" / "color_management.py").is_file(), "tools/color_management.py"
    assert (package_root / "tools" / "pbr_midpoly.py").is_file(), "tools/pbr_midpoly.py"
    assert (package_root / "tools" / "bake_maps.py").is_file(), "tools/bake_maps.py"
    assert (package_root / "tools" / "bake_maps_worker.py").is_file(), "tools/bake_maps_worker.py"
    assert (package_root / "tools" / "mesh_query.py").is_file(), "tools/mesh_query.py"
    assert (package_root / "tools" / "mesh_query_unwrap_worker.py").is_file(), "tools/mesh_query_unwrap_worker.py"
    for name in ("candidate_state.py", "candidate_store.py", "candidate_tasks.py",
                 "candidate_worker.py", "worker_admission.py", "slot_worker.py", "slots.py", "slot_jobs.py", "slot_render.py", "heavy_admission.py", "slot_snapshot.py", "slot_store.py", "slot_config.py", "slot_policy.py", "slot_operations.py", "slot_lock.py",
                 "gpu_config.py", "gpu_scheduler.py", "gpu_worker.py"):
        assert (package_root / "tools" / name).is_file(), name
    candidate = importlib.import_module(module.__name__ + ".tools.candidate_tasks")
    assert bpy.app.timers.is_registered(candidate.tick)
    assert module._candidate_load_pre in bpy.app.handlers.load_pre
    addon_utils.disable(module.__name__, default_set=True)
    assert not addon_utils.check(module.__name__)[1], "Addon bookkeeping still enabled after cleanup"
    assert not bpy.app.timers.is_registered(candidate.tick)
    assert not bpy.app.timers.is_registered(module.server._timer)
    assert module._candidate_load_pre not in bpy.app.handlers.load_pre
    assert module.server.on_load_post not in bpy.app.handlers.load_post
    assert all("bl_rna" not in cls.__dict__ for cls in module.CLASSES)
    print("BRIDGE_PACKAGE_INSTALL_OK", json.dumps({
        "blender": bpy.app.version_string,
        "module": module.__name__,
        "tool_count": count,
        "source": module.__file__,
        "candidate_worker_packaged": True,
        "candidate_lifecycle_registered": True,
        "authority_modules_packaged": True,
    }))


if __name__ == "__main__":
    main()

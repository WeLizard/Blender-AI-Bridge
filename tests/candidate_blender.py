# SPDX-License-Identifier: GPL-3.0-or-later
"""Factory-only candidate integration; owns every fixture and child process.

Run Blender --background --factory-startup --disable-autoexec
--python-exit-code 1 --python tests/candidate_blender.py with explicit
BLENDER_AI_BRIDGE_CANDIDATE_ROOT under ignored F: test storage.
"""
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))
import bpy
import blender_ai_bridge
from blender_ai_bridge.tools import call_tool, list_tools
from blender_ai_bridge.tools import candidate_tasks as tasks, candidate_state as state, render_jobs


def call(name, **arguments):
    result = call_tool(name, arguments)
    env = result.get("structuredContent") or {}
    if result.get("isError"):
        return {"error": (env.get("errors") or [{}])[0].get("code"), "details": env}
    return env["data"]


def okay(result):
    assert "error" not in result, json.dumps(result, default=str)
    return result


def fixture():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for name in ("meshes", "materials", "worlds", "cameras", "lights", "node_groups"):
        for item in list(getattr(bpy.data, name)):
            getattr(bpy.data, name).remove(item)
    bpy.ops.mesh.primitive_cube_add()
    first = bpy.context.object
    first.name = "CandidateCube"
    for layer in list(first.data.uv_layers):
        first.data.uv_layers.remove(layer)
    bpy.ops.mesh.primitive_cube_add(location=(5, 0, 0))
    second = bpy.context.object
    second.name = "ProtectedCube"
    for layer in list(second.data.uv_layers):
        second.data.uv_layers.remove(layer)
    bpy.context.view_layer.update()
    return first, second


def await_job(job_id):
    for _ in range(240):
        result = okay(call("candidate_status", job_id=job_id))
        if result["state"] != "running":
            return result
        time.sleep(.25)
    raise AssertionError("Owned child did not finish before test deadline")


def submit(key):
    inspected = okay(call("candidate_inspect"))
    return okay(call("candidate_translate", source_token=inspected["source_token"],
        target="CandidateCube", delta_xyz=[.1, .2, .3], operation_key=key))


def main():
    assert bpy.app.background
    assert os.environ.get(tasks.ROOT_ENV), "Explicit test storage is required"
    root = Path(os.environ[tasks.ROOT_ENV]).resolve()
    assert root.drive.upper() == "F:"
    root.mkdir(parents=True, exist_ok=True)
    old_jobs = render_jobs.JOB_ROOT
    render_jobs.JOB_ROOT = root.parent / "legacy-test-jobs"
    blender_ai_bridge.register()
    checks = {}
    try:
        first, second = fixture()
        checks["native_version"] = list(bpy.app.version)
        checks["registry_exposes_115_bridge_tools"] = len(list_tools()) == 115
        checks["unknown_code_argument_refused"] = (call_tool("candidate_inspect", {"code": "raise RuntimeError()"})
            .get("structuredContent", {}).get("errors", [{}])[0].get("code") == "INVALID_INPUT")
        checks["nonfinite_delta_refused_by_schema"] = (call_tool("candidate_translate", {
            "source_token": "unused", "target": "CandidateCube", "delta_xyz": [float("nan"), 0, 0],
            "operation_key": "nonfinite"}).get("structuredContent", {}).get("errors", [{}])[0].get("code") == "INVALID_INPUT")
        print("FIXTURE_SCENE", {key: str(getattr(bpy.context.scene, key, None)) for key in
            ("world", "camera", "compositing_node_group", "rigidbody_world", "sequence_editor")},
            "VIEW_LAYERS", len(bpy.context.scene.view_layers), flush=True)
        before = state.collect(bpy)
        source_path = bpy.data.filepath
        dirty = bool(bpy.data.is_dirty)
        print("NATIVE_ATTRIBUTES", [(a.name, a.data_type, a.domain) for a in first.data.attributes], flush=True)
        # Unsupported influencing data and shared meshes must be refused.
        modifier = first.modifiers.new("unsupported", "SUBSURF")
        checks["modifier_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        first.modifiers.remove(modifier)
        constraint = first.constraints.new("LIMIT_LOCATION")
        checks["constraint_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        first.constraints.remove(constraint)
        first.parent = second
        checks["parent_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        first.parent = None
        first.shape_key_add(name="Basis")
        checks["shape_key_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        first.shape_key_clear()
        first.driver_add("location", 0)
        checks["driver_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        first.driver_remove("location", 0)
        first.animation_data_clear()
        attribute = first.data.attributes.new("unsupported_attribute", "FLOAT", "POINT")
        checks["unknown_attribute_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        first.data.attributes.remove(attribute)
        with patch.object(state, "MAX_VERTICES", 7):
            checks["vertex_budget_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        original_mesh = second.data
        second.data = first.data
        checks["shared_mesh_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        second.data = original_mesh
        first["unsupported"] = 1
        checks["custom_property_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        del first["unsupported"]
        def unsafe_handler(*args):
            first.location.x += 10
        bpy.app.handlers.save_pre.append(unsafe_handler)
        try:
            checks["custom_save_handler_refused"] = call("candidate_inspect").get("error") == "UNSUPPORTED"
        finally:
            bpy.app.handlers.save_pre.remove(unsafe_handler)
        inspected = okay(call("candidate_inspect"))
        with patch.object(tasks, "_save_copy", return_value={"CANCELLED"}):
            cancelled = call("candidate_translate", source_token=inspected["source_token"],
                target=first.name, delta_xyz=[1, 0, 0], operation_key="cancelled-save")
        checks["cancelled_snapshot_no_child"] = cancelled.get("error") == "SNAPSHOT_FAILED" and not tasks.ACTIVE
        real_save = tasks._save_copy
        def mutated_save(path):
            result = real_save(path)
            second.location.x += 1
            bpy.context.view_layer.update()
            return result
        inspected = okay(call("candidate_inspect"))
        with patch.object(tasks, "_save_copy", side_effect=mutated_save):
            mutated = call("candidate_translate", source_token=inspected["source_token"],
                target=first.name, delta_xyz=[1, 0, 0], operation_key="changed-during-save")
        checks["post_save_mutation_no_child"] = mutated.get("error") == "STALE_SOURCE" and not tasks.ACTIVE
        second.location.x -= 1
        bpy.context.view_layer.update()
        # Unknown legacy owner blocks candidate in the reverse admission direction.
        render_jobs._write_record({"job_id": "old-owner", "status": "running_unattached"})
        inspected = okay(call("candidate_inspect"))
        blocked = call("candidate_translate", source_token=inspected["source_token"],
            target=first.name, delta_xyz=[1, 0, 0], operation_key="blocked")
        checks["legacy_unknown_owner_blocks_candidate"] = blocked.get("error") == "BUSY"
        render_jobs._record_path("old-owner").unlink()
        before = state.collect(bpy)
        dirty = bool(bpy.data.is_dirty)
        job = submit("fractional-native")
        job_id = job["job_id"]
        checks["candidate_blocks_render"] = call("submit_render_job").get("error") == "BUSY"
        checks["candidate_blocks_export"] = call("submit_export_job").get("error") == "BUSY"
        final = await_job(job_id)
        assert final["state"] == "verified", json.dumps(final, default=str)
        checks["reopened_candidate_verified"] = final["measurement"]["verified"]
        checks["unsaved_live_source_preserved"] = (bpy.data.filepath == source_path
            and bool(bpy.data.is_dirty) == dirty and before == state.collect(bpy))
        output = root.parent / "verified-new.blend"
        accepted = okay(call("candidate_accept", job_id=job_id,
            expected_result_sha256=final["result_sha256"], output_path=str(output), operation_key="accept-native"))
        checks["published_new_blend"] = accepted["state"] == "accepted" and output.is_file()
        checks["accepted_sha_matches"] = tasks.journal.sha(output) == final["candidate_sha256"]
        checks["accept_does_not_open_merge_or_save_source"] = bpy.data.filepath == source_path and before == state.collect(bpy)
        stale_job = await_job(submit("stale-native")["job_id"])
        second.data.vertices[0].co.x += .125
        stale_path = root.parent / "stale-must-not-exist.blend"
        stale = call("candidate_accept", job_id=stale_job["job_id"], expected_result_sha256=stale_job["result_sha256"],
            output_path=str(stale_path), operation_key="accept-stale")
        checks["protected_mesh_change_refuses_accept"] = stale.get("error") == "STALE_SOURCE" and not stale_path.exists()
        checks["all_owned_children_reaped"] = not tasks.ACTIVE
        print("CANDIDATE_CHECKS", json.dumps(checks, sort_keys=True), flush=True)
        assert all(v is True for k, v in checks.items() if k != "native_version"), checks
        print("CANDIDATE_NATIVE_OK", flush=True)
    finally:
        blender_ai_bridge.unregister()
        render_jobs.JOB_ROOT = old_jobs


if __name__ == "__main__":
    main()

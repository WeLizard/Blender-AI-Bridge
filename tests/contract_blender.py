# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract end-to-end test for the Agent Eyes tool surface."""

import json
import sys
import threading
import time
import traceback
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402

sys.path.insert(0, str(PROJECT / "tests"))
from smoke_blender import rpc  # noqa: E402

def payload(result):
    return (result.get("structuredContent") or {}).get("data") or {}

def error_code(result):
    structured = result.get("structuredContent") or {}
    errors = structured.get("errors") or []
    return errors[0].get("code") if errors else structured.get("code")

def observation_ref(observation_id, access_mode="live_if_unchanged"):
    return {"observation_id": observation_id, "access_mode": access_mode}

DELIVERY = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
VIEW = {"kind": "diagnostic", "projection": "perspective", "resolution": {"width": 320, "height": 240}}


def main():
    results = {}
    failure = {}

    def client():
        try:
            for _ in range(100):
                if server.STATE["port"]:
                    break
                time.sleep(0.05)
            port = server.STATE["port"]
            token = server.STATE["token"]
            setup = (
                "import bpy\n"
                "bpy.ops.object.select_all(action='SELECT')\n"
                "bpy.ops.object.delete(use_global=False)\n"
                "bpy.ops.mesh.primitive_plane_add(size=2.0, location=(0, 0, 0))\n"
                "ground = bpy.context.active_object\n"
                "ground.name = 'Ground'\n"
                "bpy.ops.mesh.primitive_cube_add(size=0.5, location=(0, 0, 0.25))\n"
                "crate = bpy.context.active_object\n"
                "crate.name = 'Crate'\n"
                "arm_data = bpy.data.armatures.new('TestRigData')\n"
                "rig = bpy.data.objects.new('TestRig', arm_data)\n"
                "bpy.context.scene.collection.objects.link(rig)\n"
                "bpy.context.view_layer.objects.active = rig\n"
                "bpy.ops.object.mode_set(mode='EDIT')\n"
                "bone = arm_data.edit_bones.new('root')\n"
                "bone.head = (0, 0, 0)\n"
                "bone.tail = (0, 0, 0.5)\n"
                "bpy.ops.object.mode_set(mode='OBJECT')\n"
                "result = {'objects': [o.name for o in bpy.context.scene.objects]}\n"
            )
            results["setup"] = rpc(
                "tools/call", {"name": "execute_bpy_script", "arguments": {"code": setup}}, 1, port, token
            )
            results["capabilities"] = rpc(
                "tools/call",
                {"name": "get_capabilities", "arguments": {"session_id": "contract-test", "client_profile_id": "default"}},
                2,
                port,
                token,
            )
            first = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "contract-test",
                        "view": VIEW,
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["Crate", "Ground"]},
                    },
                },
                3,
                port,
                token,
            )
            results["observe"] = first
            observation_id = payload(first).get("observation_id")
            core = (payload(first).get("observations") or [{}])[0]
            results["core_required"] = all(
                key in core for key in (
                    "schema_version", "data_status", "fixture", "observation_id", "timestamp", "source_kind",
                    "pixel_coordinate_convention", "provenance", "scene", "camera", "images", "channels",
                    "entities", "evidence", "notes",
                )
            )
            results["registry"] = bool(payload(first).get("registry", {}).get("artifacts"))
            results["pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "image_artifact_id": f"artifact-{observation_id}-source",
                        "pixel": {"x": 160.0, "y": 120.0, "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                4,
                port,
                token,
            )
            results["crop"] = rpc(
                "tools/call",
                {
                    "name": "crop_observation",
                    "arguments": {
                        "observation_id": observation_id,
                        "source_image_artifact_id": f"artifact-{observation_id}-source",
                        "rectangle": {"x": 120, "y": 80, "width": 80, "height": 80},
                        "coordinate_space": "source_pixels",
                        "resampling": "none",
                        "delivery": DELIVERY,
                    },
                },
                5,
                port,
                token,
            )
            results["inspect_object"] = rpc(
                "tools/call",
                {
                    "name": "inspect_object",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "object_id": "Crate",
                        "fields": ["modifiers", "uv"],
                        "geometry_state": "both",
                    },
                },
                6,
                port,
                token,
            )
            results["inspect_rig"] = rpc(
                "tools/call",
                {
                    "name": "inspect_rig",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "rig_id": "TestRig",
                        "states": ["rest", "evaluated_pose"],
                        "fields": ["bones"],
                        "mesh_ids": ["Crate"],
                    },
                },
                7,
                port,
                token,
            )
            results["measure"] = rpc(
                "tools/call",
                {
                    "name": "measure_geometry",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "operation": "distance",
                        "scope": {"object_ids": ["Crate"]},
                        "other_scope": {"object_ids": ["Ground"]},
                        "geometry_state": "evaluated",
                        "tolerance_spec_id": None,
                    },
                },
                8,
                port,
                token,
            )
            criteria = [
                {
                    "criterion_id": "c1",
                    "statement": "Crate contact with Ground is measured.",
                    "required_evidence": ["native measurement"],
                    "requirement_source": "contract-test",
                    "tolerance_spec_id": None,
                }
            ]
            results["plan"] = rpc(
                "tools/call",
                {
                    "name": "plan_next_view",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "task_criteria": criteria,
                        "target_scope": {"object_ids": ["Crate"]},
                        "allowed_modes": ["orbit", "detail_crop"],
                    },
                },
                9,
                port,
                token,
            )
            results["validate"] = rpc(
                "tools/call",
                {
                    "name": "validate_task_result",
                    "arguments": {
                        "task_id": "task-1",
                        "criteria": criteria,
                        "observation_ids": [observation_id],
                        "evidence_artifact_ids": ["native measurement artifact"],
                        "allow_additional_readonly_checks": False,
                    },
                },
                10,
                port,
                token,
            )
            results["capture"] = rpc(
                "tools/call",
                {
                    "name": "capture_views",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "views": [
                            {
                                "kind": "diagnostic",
                                "projection": "perspective",
                                "resolution": {"width": 320, "height": 240},
                            }
                        ],
                        "channels": ["rgb"],
                        "delivery": DELIVERY,
                        "allow_render_fallback": True,
                        "frames": [
                            {"frame": 1, "subframe": 0.0},
                            {"frame": 2, "subframe": 0.0},
                        ],
                    },
                },
                11,
                port,
                token,
            )
            results["reference"] = rpc(
                "tools/call",
                {
                    "name": "analyze_reference",
                    "arguments": {
                        "image_artifact_id": f"artifact-{payload(first).get('observation_id')}-source",
                        "analyses": ["depth"],
                        "model_ids": ["depth-pro"],
                        "requested_use": "visual_hypothesis",
                        "delivery": DELIVERY,
                    },
                },
                12,
                port,
                token,
            )
            second = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "contract-test",
                        "view": VIEW,
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["Crate", "Ground"]},
                    },
                },
                13,
                port,
                token,
            )
            after_id = payload(second).get("observation_id")
            results["compare"] = rpc(
                "tools/call",
                {
                    "name": "compare_observations",
                    "arguments": {
                        "before_observation_id": observation_id,
                        "after_observation_id": after_id,
                        "target_scope": {"object_ids": ["Crate", "Ground"]},
                        "channels": ["rgb"],
                        "alignment": "same_view_required",
                        "allowed_changes": ["none"],
                        "protected_properties": [],
                        "task_criteria": criteria,
                    },
                },
                14,
                port,
                token,
            )
        except Exception:
            failure["traceback"] = traceback.format_exc()
        finally:
            results["done"] = True

    blender_ai_bridge.register()
    try:
        server.start()
        thread = threading.Thread(target=client, daemon=True)
        thread.start()
        deadline = time.time() + 180
        while not results.get("done") and time.time() < deadline:
            execution.pump_once()
            time.sleep(0.01)
        thread.join(timeout=2)
        if failure:
            print("CONTRACT_FAIL")
            print(failure["traceback"])
            return 1
        if not results.get("done"):
            print("CONTRACT_FAIL: timeout")
            return 1
        pick = payload(results["pick"])
        crop = payload(results["crop"])
        obj = payload(results["inspect_object"])
        rig = payload(results["inspect_rig"])
        measure = payload(results["measure"])
        plan = payload(results["plan"])
        validate = payload(results["validate"])
        capture = payload(results["capture"])
        reference = payload(results["reference"])
        compare = payload(results["compare"])
        ok = (
            results["core_required"]
            and results["registry"]
            and pick.get("hit", {}).get("object") == "Crate"
            and crop.get("observations")
            and obj.get("object", {}).get("name") == "Crate"
            and rig.get("bone_count") == 1
            and measure.get("result", {}).get("units") == "m"
            and bool(plan.get("suggestions"))
            and all(item.get("verdict") == "unverified" for item in validate.get("verdicts", []))
            and any(part.get("type") == "image" for part in results["capture"].get("content", []))
            and len(capture.get("observations") or []) == 2
            and bool((capture.get("registry") or {}).get("artifacts"))
            and len((capture.get("contact_sheet") or {}).get("tiles") or []) == 2
            and error_code(results["reference"]) == "MODEL_UNAVAILABLE"
            and compare.get("changed_pixels") == 0
        )
        summary = {
            "observation": payload(results["observe"]).get("observation_id"),
            "core_schema_fields": results["core_required"],
            "registry": results["registry"],
            "pick": (pick.get("hit") or {}).get("object"),
            "pick_errors": (results["pick"].get("structuredContent") or {}).get("errors"),
            "compare_errors": (results["compare"].get("structuredContent") or {}).get("errors"),
            "pick_uv": ((pick.get("hit") or {}).get("uv") or {}).get("uv"),
            "crop_observations": len(crop.get("observations") or []),
            "rig_bones": rig.get("bone_count"),
            "measure": measure.get("result"),
            "plan_suggestions": len(plan.get("suggestions") or []),
            "validate": [item.get("verdict") for item in validate.get("verdicts", [])],
            "capture_image": any(part.get("type") == "image" for part in results["capture"].get("content", [])),
            "capture_observations": len(capture.get("observations") or []),
            "capture_registry": len((capture.get("registry") or {}).get("artifacts") or []),
            "capture_tiles": len((capture.get("contact_sheet") or {}).get("tiles") or []),
            "reference_code": error_code(results["reference"]),
            "compare_changed_pixels": compare.get("changed_pixels"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("CONTRACT_OK" if ok else "CONTRACT_FAIL: assertions")
        return 0 if ok else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

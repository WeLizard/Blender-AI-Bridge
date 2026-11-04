# SPDX-License-Identifier: GPL-3.0-or-later
"""Feature test: camera, final render, image return, geometry checks, FBX export."""

import json
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402

sys.path.insert(0, str(PROJECT / "tests"))
from smoke_blender import http_json, rpc  # noqa: E402

DELIVERY = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}


def payload(result):
    return (result.get("structuredContent") or {}).get("data") or {}


def error_code(result):
    structured = result.get("structuredContent") or {}
    errors = structured.get("errors") or []
    return errors[0].get("code") if errors else structured.get("code")

def observation_ref(observation_id, access_mode="live_if_unchanged"):
    return {"observation_id": observation_id, "access_mode": access_mode}


def criterion():
    return [
        {
            "criterion_id": "c1",
            "statement": "The requested surface is visible and measurable.",
            "required_evidence": ["observation"],
            "requirement_source": "features-test",
            "tolerance_spec_id": None,
        }
    ]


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
                "arm_data = bpy.data.armatures.new('FeatureRigData')\n"
                "rig = bpy.data.objects.new('FeatureRig', arm_data)\n"
                "bpy.context.scene.collection.objects.link(rig)\n"
                "bpy.context.view_layer.objects.active = rig\n"
                "bpy.ops.object.mode_set(mode='EDIT')\n"
                "bone = arm_data.edit_bones.new('root')\n"
                "bone.head = (0, 0, 0)\n"
                "bone.tail = (0, 0, 1)\n"
                "bpy.ops.object.mode_set(mode='OBJECT')\n"
                "empty = bpy.data.objects.new('Нейри · Риг · кандидат', None)\n"
                "bpy.context.scene.collection.objects.link(empty)\n"
                "result = {'objects': [o.name for o in bpy.context.scene.objects]}\n"
            )
            results["setup"] = rpc(
                "tools/call", {"name": "execute_bpy_script", "arguments": {"code": setup}}, 2, port, token
            )
            move = (
                "import bpy\n"
                "crate = bpy.data.objects['Crate']\n"
                "crate.data.vertices[0].co.x += 0.05\n"
                "crate.data.update()\n"
                "result = {'vertex': list(crate.data.vertices[0].co)}\n"
                "print('moved one vertex')\n"
            )
            results["move"] = rpc(
                "tools/call", {"name": "execute_bpy_script", "arguments": {"code": move}}, 21, port, token
            )
            results["api_operator"] = rpc(
                "tools/call",
                {"name": "inspect_api", "arguments": {"path": "bpy.ops.mesh.primitive_cube_add"}},
                22,
                port,
                token,
            )
            results["api_type"] = rpc(
                "tools/call", {"name": "inspect_api", "arguments": {"path": "Object"}}, 23, port, token
            )
            results["api_query"] = rpc(
                "tools/call", {"name": "inspect_api", "arguments": {"query": "action fcurves"}}, 24, port, token
            )
            results["addons"] = rpc(
                "tools/call",
                {"name": "list_addons", "arguments": {"query": "gltf", "include_operators": True}},
                28,
                port,
                token,
            )
            results["addon_detail"] = rpc(
                "tools/call",
                {"name": "inspect_addon", "arguments": {"module": "io_scene_gltf2"}},
                29,
                port,
                token,
            )
            results["addon_call"] = rpc(
                "tools/call",
                {
                    "name": "call_addon_operator",
                    "arguments": {"operator": "object.select_all", "arguments": {"action": "DESELECT"}},
                },
                30,
                port,
                token,
            )
            results["camera"] = rpc(
                "tools/call",
                {
                    "name": "place_camera",
                    "arguments": {
                        "name": "FeatureCam",
                        "location": [3.2, -3.2, 2.4],
                        "look_at": [0, 0, 0.25],
                        "lens_mm": 45,
                    },
                },
                3,
                port,
                token,
            )
            results["render"] = rpc(
                "tools/call",
                {
                    "name": "render_scene_image",
                    "arguments": {"engine": "eevee", "samples": 8, "width": 640, "height": 480},
                },
                4,
                port,
                token,
            )
            meta = results["render"].get("structuredContent", {})
            results["render_image_part"] = any(
                part.get("type") == "image" for part in results["render"].get("content", [])
            )
            results["preset"] = rpc(
                "tools/call",
                {
                    "name": "render_viewport",
                    "arguments": {
                        "view": "three_quarter",
                        "frame_objects": ["Crate", "Ground"],
                        "quality": "final",
                        "width": 512,
                        "height": 384,
                        "engine": "eevee",
                    },
                },
                25,
                port,
                token,
            )
            results["preset_image_part"] = any(
                part.get("type") == "image" for part in results["preset"].get("content", [])
            )
            results["inspection"] = rpc(
                "tools/call",
                {
                    "name": "inspect_scene",
                    "arguments": {
                        "views": ["three_quarter", "front"],
                        "frames": [1],
                        "focus_objects": ["Crate", "Ground"],
                        "purpose": "final_lighting",
                        "width": 256,
                        "height": 256,
                        "samples": 4,
                    },
                },
                26,
                port,
                token,
            )
            results["inspection_image_part"] = any(
                part.get("type") == "image" for part in results["inspection"].get("content", [])
            )
            inspection_meta = results["inspection"].get("structuredContent", {})
            if inspection_meta.get("path"):
                results["inspection_view"] = rpc(
                    "tools/call",
                    {"name": "view_image", "arguments": {"path": inspection_meta["path"]}},
                    27,
                    port,
                    token,
                )
            if meta.get("path"):
                results["view"] = rpc(
                    "tools/call", {"name": "view_image", "arguments": {"path": meta["path"]}}, 5, port, token
                )
            results["geometry"] = rpc(
                "tools/call",
                {
                    "name": "inspect_geometry",
                    "arguments": {
                        "checks": [
                            {
                                "id": "rest",
                                "source": "Crate",
                                "target": "Ground",
                                "relationship": "rests_on",
                                "tolerance_m": 0.01,
                            },
                            {
                                "id": "contact",
                                "source": "Crate",
                                "target": "Ground",
                                "relationship": "contact",
                                "tolerance_m": 0.01,
                            },
                            {
                                "id": "clearance_should_fail",
                                "source": "Crate",
                                "target": "Ground",
                                "relationship": "clearance",
                                "distance_m": 0.1,
                                "tolerance_m": 0.005,
                            },
                        ]
                    },
                },
                6,
                port,
                token,
            )
            results["details"] = rpc(
                "tools/call",
                {"name": "get_object_details", "arguments": {"object_names": ["Crate", "Ground"]}},
                7,
                port,
                token,
            )
            results["overview_ids"] = rpc(
                "tools/call", {"name": "scene_overview", "arguments": {}}, 43, port, token
            )
            results["alias"] = rpc(
                "tools/call",
                {"name": "execute_bpy_script", "arguments": {"script": "result = {'alias': True}", "label": "read-only alias", "read_only": True}},
                44,
                port,
                token,
            )
            pose_code = (
                "import bpy\n"
                "rig = bpy.data.objects['FeatureRig']\n"
                "bone = rig.pose.bones['root']\n"
                "bone.rotation_mode = 'XYZ'\n"
                "bone.rotation_euler[0] += 0.15\n"
                "print('pose rotated')\n"
            )
            results["pose_diff"] = rpc(
                "tools/call",
                {"name": "execute_bpy_script", "arguments": {"code": pose_code, "label": "pose step", "diff_scope": ["FeatureRig"]}},
                46,
                port,
                token,
            )
            results["capabilities"] = rpc(
                "tools/call",
                {"name": "get_capabilities", "arguments": {"session_id": "blender"}},
                31,
                port,
                token,
            )
            results["observe"] = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "blender",
                        "view": {
                            "kind": "scene_camera",
                            "camera_id": "FeatureCam",
                            "resolution": {"width": 512, "height": 384},
                        },
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["Crate", "Ground"]},
                    },
                },
                32,
                port,
                token,
            )
            observation = payload(results["observe"])
            observation_id = observation.get("observation_id")
            results["observation_id"] = observation_id
            results["observe_compact"] = {
                "inline_snapshot": "snapshot" in observation,
                "summary": bool(observation.get("snapshot_summary")),
                "uri": bool(observation.get("snapshot_uri")),
                "data_chars": len(json.dumps(observation, ensure_ascii=False)),
            }
            armatures = (results["overview_ids"].get("structuredContent") or {}).get("armatures") or []
            rig_uid = next((item.get("session_uid") for item in armatures if item.get("name") == "FeatureRig"), None)
            results["rig_uid"] = rig_uid
            results["inspect_rig"] = rpc(
                "tools/call",
                {
                    "name": "inspect_rig",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "rig_id": str(rig_uid),
                        "states": ["rest", "evaluated_pose"],
                        "fields": ["bones"],
                        "mesh_ids": ["Crate"],
                    },
                },
                45,
                port,
                token,
            )
            results["plan_views"] = rpc(
                "tools/call",
                {
                    "name": "plan_next_view",
                    "arguments": {
                        "observation": observation_ref(observation_id),
                        "task_criteria": criterion(),
                        "target_scope": {"object_ids": ["Crate"]},
                        "allowed_modes": ["orbit", "detail_crop"],
                    },
                },
                47,
                port,
                token,
            )
            center_x, center_y = observation.get("width", 512) // 2, observation.get("height", 384) // 2
            results["pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(results.get("observation_id")),
                        "image_artifact_id": f"artifact-{results.get('observation_id')}-source",
                        "pixel": {"x": center_x, "y": center_y, "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                33,
                port,
                token,
            )
            results["crop"] = rpc(
                "tools/call",
                {
                    "name": "crop_observation",
                    "arguments": {
                        "observation_id": results.get("observation_id"),
                        "source_image_artifact_id": f"artifact-{results.get('observation_id')}-source",
                        "rectangle": {"x": center_x - 40, "y": center_y - 40, "width": 80, "height": 80},
                        "coordinate_space": "source_pixels",
                        "resampling": "none",
                        "delivery": DELIVERY,
                    },
                },
                34,
                port,
                token,
            )
            crop_id = payload(results["crop"]).get("observation_id")
            results["crop_oob"] = rpc(
                "tools/call",
                {
                    "name": "crop_observation",
                    "arguments": {
                        "observation_id": observation_id,
                        "source_image_artifact_id": f"artifact-{observation_id}-source",
                        "rectangle": {"x": 500, "y": 370, "width": 50, "height": 50},
                        "coordinate_space": "source_pixels",
                        "resampling": "none",
                        "delivery": {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"},
                    },
                },
                48,
                port,
                token,
            )
            core_camera = ((payload(results["observe"]).get("observations") or [{}])[0].get("camera") or {})
            results["intrinsics_fx"] = ((core_camera.get("intrinsics") or {}).get("matrix") or [[0]])[0][0]
            results["pick_crop"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(crop_id),
                        "image_artifact_id": f"artifact-{crop_id}-delivered",
                        "pixel": {"x": 40, "y": 40, "coordinate_space": "display_pixels"},
                        "pixel_transform_id": f"transform-{crop_id}",
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                35,
                port,
                token,
            )
            results["vision_move"] = rpc(
                "tools/call",
                {
                    "name": "execute_bpy_script",
                    "arguments": {
                        "code": "import bpy\ncrate = bpy.data.objects['Crate']\ncrate.location.x += 0.02\nprint('moved for vision')\n"
                    },
                },
                36,
                port,
                token,
            )
            results["observe_after"] = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "blender",
                        "view": {
                            "kind": "scene_camera",
                            "camera_id": "FeatureCam",
                            "resolution": {"width": 512, "height": 384},
                        },
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["Crate", "Ground"]},
                    },
                },
                37,
                port,
                token,
            )
            after_id = payload(results["observe_after"]).get("observation_id")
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
                        "allowed_changes": ["transform"],
                        "protected_properties": [],
                        "task_criteria": criterion(),
                    },
                },
                38,
                port,
                token,
            )
            results["stale"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(results.get("observation_id")),
                        "image_artifact_id": f"artifact-{results.get('observation_id')}-source",
                        "pixel": {"x": center_x, "y": center_y, "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                39,
                port,
                token,
            )
            results["neutral"] = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "blender",
                        "view": {
                            "kind": "diagnostic",
                            "projection": "perspective",
                            "resolution": {"width": 256, "height": 256},
                        },
                        "channels": ["rgb", "depth"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["Crate", "Ground"]},
                    },
                },
                40,
                port,
                token,
            )
            results["object_id"] = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "blender",
                        "view": {
                            "kind": "diagnostic",
                            "projection": "perspective",
                            "resolution": {"width": 256, "height": 256},
                        },
                        "channels": ["object_id", "geometric_normal"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["Crate", "Ground"]},
                    },
                },
                41,
                port,
                token,
            )
            results["observations"] = rpc(
                "tools/call", {"name": "list_observations", "arguments": {"limit": 10}}, 42, port, token
            )
            out = Path(tempfile.gettempdir()) / "blender_ai_bridge_features"
            out.mkdir(parents=True, exist_ok=True)
            results["fbx"] = rpc(
                "tools/call",
                {
                    "name": "export_scene",
                    "arguments": {
                        "format": "fbx",
                        "target_scope": "named",
                        "object_names": ["Crate", "Ground"],
                        "filepath": str(out / "feature.fbx"),
                    },
                },
                8,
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
            print("FEATURES_FAIL")
            print(failure["traceback"])
            return 1
        if not results.get("done"):
            print("FEATURES_FAIL: timeout")
            return 1
        checks = results["geometry"]["structuredContent"]["checks"]
        by_id = {item["id"]: item for item in checks}
        ok = (
            results["render"]["isError"] is False
            and results["render_image_part"]
            and results.get("view", {}).get("isError") is False
            and "Crate" in results["move"]["structuredContent"].get("objects_modified", [])
            and results["api_operator"]["structuredContent"].get("kind") == "operator"
            and results["api_operator"]["structuredContent"].get("property_count", 0) > 0
            and results["api_type"]["structuredContent"].get("kind") == "type"
            and bool(results["api_query"]["structuredContent"].get("results"))
            and results["addons"]["structuredContent"].get("count", 0) >= 1
            and results["addon_detail"]["structuredContent"].get("operator_count", 0) > 0
            and "FINISHED" in results["addon_call"]["structuredContent"].get("result", [])
            and results["preset"]["isError"] is False
            and results["preset_image_part"]
            and results["inspection"]["isError"] is False
            and results["inspection_image_part"]
            and results["inspection"]["structuredContent"].get("stale") is False
            and len(results["inspection"]["structuredContent"].get("shots", [])) == 2
            and results["inspection"].get("structuredContent", {}).get("scene_revision_before")
            == results["inspection"].get("structuredContent", {}).get("scene_revision_after")
            and results.get("inspection_view", {}).get("isError") is False
            and results["capabilities"]["isError"] is False
            and "engines" not in results["capabilities"].get("structuredContent", {})
            and bool(payload(results["capabilities"]).get("engines"))
            and results["observe"]["isError"] is False
            and bool(results.get("observation_id"))
            and results["pick"]["isError"] is False
            and bool(payload(results["pick"]).get("hit"))
            and results["crop"]["isError"] is False
            and payload(results["crop"]).get("width") == 80
            and results["pick_crop"]["isError"] is False
            and bool(payload(results["pick_crop"]).get("hit"))
            and results["compare"]["isError"] is False
            and payload(results["compare"]).get("changed_pixels", 0) > 0
            and results["stale"]["isError"] is True
            and error_code(results["stale"]) == "STALE_OBSERVATION"
            and results["neutral"]["isError"] is False
            and results["object_id"]["isError"] is False
            and "Crate" in payload(results["object_id"]).get("object_colors", {})
            and "geometric_normal" in payload(results["object_id"]).get("missing_channels", [])
            and results["observations"]["structuredContent"].get("count", 0) >= 3
            and payload(results["inspect_rig"]).get("bone_count") == 1
            and results["alias"]["structuredContent"].get("success") is True
            and results["alias"]["structuredContent"].get("undo_pushed") is False
            and results["alias"]["structuredContent"].get("read_only") is True
            and results["observe_compact"]["inline_snapshot"] is False
            and results["observe_compact"]["summary"] is True
            and results["observe_compact"]["uri"] is True
            and results["observe_compact"]["data_chars"] < 200000
            and results["pose_diff"]["structuredContent"].get("objects_modified") == ["FeatureRig"]
            and "pose" in (results["pose_diff"]["structuredContent"].get("objects_modified_fields", {}).get("FeatureRig") or [])
            and results["pose_diff"]["structuredContent"].get("diff_scope") == ["FeatureRig"]
            and results["intrinsics_fx"] > 500
            and error_code(results["crop_oob"]) == "OUT_OF_BOUNDS"
            and all(item.get("observation_id") for item in (results["observations"]["structuredContent"].get("observations") or []))
            and all(
                item.get("view") in {"front", "back", "left", "right", "top", "bottom", "three_quarter", "hero"}
                for item in (payload(results["plan_views"]).get("suggestions") or [])
                if item.get("view")
            )
            and any(item.get("name") == "Нейри · Риг · кандидат" for item in (results["overview_ids"]["structuredContent"].get("roots") or []))
            and bool(results["rig_uid"])
            and by_id["rest"]["passes"]
            and by_id["contact"]["passes"]
            and by_id["clearance_should_fail"]["passes"] is False
            and results["fbx"]["isError"] is False
            and Path(results["fbx"]["structuredContent"]["path"]).is_file()
        )
        summary = {
            "render_mode": results["render"]["structuredContent"].get("render_mode"),
            "render_size": [
                results["render"]["structuredContent"].get("width"),
                results["render"]["structuredContent"].get("height"),
            ],
            "preset_view": results["preset"]["structuredContent"].get("view"),
            "inspection_sheet": results["inspection"]["structuredContent"].get("sheet_size"),
            "inspection_revision": results["inspection"]["structuredContent"].get("scene_revision_after"),
            "vision_engines": payload(results["capabilities"]).get("engines"),
            "observation_id": results.get("observation_id"),
            "picked_object": payload(results["pick"]).get("hit", {}).get("object"),
            "picked_uv": payload(results["pick"]).get("hit", {}).get("uv"),
            "compare_changed_pixels": payload(results["compare"]).get("changed_pixels"),
            "stale_code": error_code(results["stale"]),
            "neutral_missing": payload(results["neutral"]).get("missing_channels"),
            "object_id_crate_color": payload(results["object_id"]).get("object_colors", {}).get("Crate"),
            "object_id_missing": payload(results["object_id"]).get("missing_channels"),
            "observation_count": results["observations"]["structuredContent"].get("count"),
            "rig_uid": results["rig_uid"],
            "inspect_rig_bones": payload(results["inspect_rig"]).get("bone_count"),
            "alias_read_only": results["alias"]["structuredContent"].get("read_only"),
            "observe_compact": results["observe_compact"],
            "pose_diff": results["pose_diff"]["structuredContent"].get("objects_modified_fields"),
            "intrinsics_fx": results["intrinsics_fx"],
            "crop_oob": error_code(results["crop_oob"]),
            "plan_views": payload(results["plan_views"]).get("suggestions"),
            "cyrillic_root": any(item.get("name") == "Нейри · Риг · кандидат" for item in (results["overview_ids"]["structuredContent"].get("roots") or [])),
            "undo_pushed": results["move"]["structuredContent"].get("undo_pushed"),
            "modified_after_vertex_move": results["move"]["structuredContent"].get("objects_modified"),
            "api_operator_properties": results["api_operator"]["structuredContent"].get("property_count"),
            "api_type_functions": results["api_type"]["structuredContent"].get("function_count"),
            "api_query_results": results["api_query"]["structuredContent"].get("count"),
            "addon_count": results["addons"]["structuredContent"].get("count"),
            "addon_operator_count": results["addon_detail"]["structuredContent"].get("operator_count"),
            "addon_call_result": results["addon_call"]["structuredContent"].get("result"),
            "geometry": {key: {"passes": value["passes"], "min_distance_m": value.get("min_distance_m")} for key, value in by_id.items()},
            "fbx_size": results["fbx"]["structuredContent"].get("size_bytes"),
            "objects": len(results["details"]["structuredContent"].get("objects", [])),
        }
        print(json.dumps(summary, indent=2))
        print("FEATURES_OK" if ok else "FEATURES_FAIL: assertions")
        return 0 if ok else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: GPL-3.0-or-later
"""R1 acceptance: revision coverage, frozen snapshot picks and state restore."""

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

DELIVERY = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}


def payload(result):
    return (result.get("structuredContent") or {}).get("data") or {}


def error_code(result):
    env = result.get("structuredContent") or {}
    errors = env.get("errors") or []
    return errors[0].get("code") if errors else env.get("code")


def observation_ref(observation_id, access_mode="live_if_unchanged"):
    return {"observation_id": observation_id, "access_mode": access_mode}


SETUP = (
    "import bpy\n"
    "bpy.ops.object.select_all(action='SELECT')\n"
    "bpy.ops.object.delete(use_global=False)\n"
    "bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0.5))\n"
    "cube = bpy.context.active_object\n"
    "cube.name = 'R1Cube'\n"
    "mesh = cube.data\n"
    "if not mesh.uv_layers:\n"
    "    mesh.uv_layers.new(name='UVMap')\n"
    "bpy.ops.object.camera_add(location=(3, -3, 2.4))\n"
    "camera = bpy.context.active_object\n"
    "camera.name = 'R1Camera'\n"
    "bpy.context.scene.camera = camera\n"
    "bpy.ops.object.light_add(type='SUN', location=(2, -2, 4))\n"
    "light = bpy.context.active_object\n"
    "light.name = 'R1Light'\n"
    "world = bpy.context.scene.world or bpy.data.worlds.new('R1World')\n"
    "bpy.context.scene.world = world\n"
    "world.use_nodes = True\n"
    "background = world.node_tree.nodes.get('Background')\n"
    "if background:\n"
    "    background.inputs[0].default_value = (0.05, 0.08, 0.12, 1.0)\n"
    "    background.inputs[1].default_value = 1.0\n"
    "material = bpy.data.materials.new('R1Material')\n"
    "material.use_nodes = True\n"
    "cube.data.materials.append(material)\n"
    "arm_data = bpy.data.armatures.new('R1RigData')\n"
    "rig = bpy.data.objects.new('R1Rig', arm_data)\n"
    "bpy.context.scene.collection.objects.link(rig)\n"
    "bpy.context.view_layer.objects.active = rig\n"
    "bpy.ops.object.mode_set(mode='EDIT')\n"
    "bone = arm_data.edit_bones.new('root')\n"
    "bone.head = (0, 0, 0)\n"
    "bone.tail = (0, 0, 0.5)\n"
    "bpy.ops.object.mode_set(mode='OBJECT')\n"
    "arm_data.pose_position = 'POSE'\n"
    "bpy.context.view_layer.objects.active = cube\n"
    "bpy.ops.object.select_all(action='DESELECT')\n"
    "cube.select_set(True)\n"
    "bpy.context.scene.frame_set(1)\n"
    "result = {'cube': cube.name, 'camera': camera.name, 'rig': rig.name}\n"
)


PERSPECTIVE_PROJECT = """import bpy
from mathutils import Vector
from bpy_extras.object_utils import world_to_camera_view
scene = bpy.context.scene
camera = bpy.data.objects['R1Aim']
co = world_to_camera_view(scene, camera, Vector((0.0, 0.0, 0.5)))
result = {'pixel': [co.x * 256.0, (1.0 - co.y) * 256.0], 'ndc': [co.x, co.y, co.z]}
"""

ORTHO_SETUP = """import bpy
camera = bpy.data.objects['R1Aim']
camera.data.type = 'ORTHO'
camera.data.ortho_scale = 2.5
result = {'type': camera.data.type}
"""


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
            results["setup"] = rpc(
                "tools/call", {"name": "execute_bpy_script", "arguments": {"code": SETUP}}, 1, port, token
            )
            results["capabilities"] = rpc(
                "tools/call",
                {"name": "get_capabilities", "arguments": {"session_id": "r1"}},
                2,
                port,
                token,
            )

            def revision(request_id):
                result = rpc(
                    "tools/call",
                    {"name": "get_capabilities", "arguments": {"session_id": "r1"}},
                    request_id,
                    port,
                    token,
                )
                return payload(result).get("scene_revision")

            def mutate(code, request_id):
                result = rpc(
                    "tools/call",
                    {
                        "name": "execute_bpy_script",
                        "arguments": {"code": code, "label": "r1", "read_only": False},
                    },
                    request_id,
                    port,
                    token,
                )
                if result.get("isError"):
                    raise RuntimeError(result)
                return revision(request_id + 100)

            results["revision_before"] = revision(3)
            results["revision_vertex"] = mutate(
                "import bpy\nmesh = bpy.data.objects['R1Cube'].data\nmesh.vertices[0].co.x += 0.01\nresult = {'ok': True}\n",
                4,
            )
            results["revision_uv"] = mutate(
                "import bpy\nmesh = bpy.data.objects['R1Cube'].data\nmesh.uv_layers.active.data[0].uv.x += 0.01\nresult = {'ok': True}\n",
                5,
            )
            results["revision_light"] = mutate(
                "import bpy\nbpy.data.objects['R1Light'].data.energy += 1.0\nresult = {'ok': True}\n",
                6,
            )
            results["revision_world"] = mutate(
                "import bpy\nworld = bpy.context.scene.world\nbg = world.node_tree.nodes.get('Background')\nbg.inputs[1].default_value += 0.5\nresult = {'ok': True}\n",
                7,
            )
            results["revision_frame"] = mutate(
                "import bpy\nbpy.context.scene.frame_set(2)\nresult = {'ok': True}\n",
                8,
            )
            results["revision_pose"] = mutate(
                "import bpy\nrig = bpy.data.objects['R1Rig']\nrig.pose.bones['root'].rotation_mode = 'XYZ'\nrig.pose.bones['root'].rotation_euler[0] += 0.1\nresult = {'ok': True}\n",
                9,
            )
            results["revision_subframe"] = mutate(
                "import bpy\nbpy.context.scene.frame_set(2, subframe=0.5)\nresult = {'ok': True}\n",
                16,
            )

            results["state_before"] = rpc(
                "tools/call",
                {
                    "name": "execute_bpy_script",
                    "arguments": {
                        "code": (
                            "import bpy\n"
                            "scene = bpy.context.scene\n"
                            "vl = bpy.context.view_layer\n"
                            "result = {\n"
                            "  'camera': scene.camera.name if scene.camera else None,\n"
                            "  'frame': scene.frame_current,\n"
                            "  'active': vl.objects.active.name if vl.objects.active else None,\n"
                            "  'selected': sorted(o.name for o in vl.objects if o.select_get()),\n"
                            "  'engine': scene.render.engine,\n"
                            "}\n"
                        ),
                        "read_only": True,
                    },
                },
                10,
                port,
                token,
            )
            view = {
                "kind": "diagnostic",
                "projection": "perspective",
                "resolution": {"width": 256, "height": 256},
            }
            observe = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "r1",
                        "view": view,
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["R1Cube"]},
                    },
                },
                11,
                port,
                token,
            )
            results["observe"] = observe
            results["state_after"] = rpc(
                "tools/call",
                {
                    "name": "execute_bpy_script",
                    "arguments": {
                        "code": (
                            "import bpy\n"
                            "scene = bpy.context.scene\n"
                            "vl = bpy.context.view_layer\n"
                            "result = {\n"
                            "  'camera': scene.camera.name if scene.camera else None,\n"
                            "  'frame': scene.frame_current,\n"
                            "  'active': vl.objects.active.name if vl.objects.active else None,\n"
                            "  'selected': sorted(o.name for o in vl.objects if o.select_get()),\n"
                            "  'engine': scene.render.engine,\n"
                            "}\n"
                        ),
                        "read_only": True,
                    },
                },
                12,
                port,
                token,
            )

            immutable = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "r1",
                        "view": view,
                        "channels": ["rgb"],
                        "consistency": "immutable_snapshot",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["R1Cube"]},
                    },
                },
                13,
                port,
                token,
            )
            base_id = payload(results["observe"]).get("observation_id")
            results["capture"] = rpc(
                "tools/call",
                {
                    "name": "capture_views",
                    "arguments": {
                        "observation": observation_ref(base_id),
                        "views": [
                            {
                                "kind": "diagnostic",
                                "projection": "perspective",
                                "resolution": {"width": 256, "height": 256},
                            }
                        ],
                        "channels": ["rgb"],
                        "delivery": DELIVERY,
                        "allow_render_fallback": True,
                        "frames": [{"frame": 1, "subframe": 0.0}],
                    },
                },
                17,
                port,
                token,
            )
            results["display_pick_identity"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(base_id),
                        "image_artifact_id": f"artifact-{base_id}-delivered",
                        "pixel": {"x": 128, "y": 128, "coordinate_space": "display_pixels"},
                        "pixel_transform_id": f"transform-{base_id}",
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                20,
                port,
                token,
            )
            results["display_crop_source"] = rpc(
                "tools/call",
                {
                    "name": "crop_observation",
                    "arguments": {
                        "observation_id": base_id,
                        "source_image_artifact_id": f"artifact-{base_id}-source",
                        "rectangle": {"x": 64, "y": 64, "width": 128, "height": 128},
                        "coordinate_space": "source_pixels",
                        "resampling": "none",
                        "delivery": DELIVERY,
                    },
                },
                21,
                port,
                token,
            )
            crop_id = payload(results["display_crop_source"]).get("observation_id")
            results["crop_id"] = crop_id
            results["crop_source_pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(crop_id),
                        "image_artifact_id": f"artifact-{crop_id}-source",
                        "pixel": {"x": 96, "y": 96, "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                22,
                port,
                token,
            )
            results["crop_display_pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(crop_id),
                        "image_artifact_id": f"artifact-{crop_id}-delivered",
                        "pixel": {"x": 32, "y": 32, "coordinate_space": "display_pixels"},
                        "pixel_transform_id": f"transform-{crop_id}",
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                23,
                port,
                token,
            )
            results["display_crop"] = rpc(
                "tools/call",
                {
                    "name": "crop_observation",
                    "arguments": {
                        "observation_id": crop_id,
                        "source_image_artifact_id": f"artifact-{crop_id}-source",
                        "rectangle": {"x": 16, "y": 16, "width": 32, "height": 32},
                        "coordinate_space": "display_pixels",
                        "display_transform_id": f"transform-{crop_id}",
                        "resampling": "none",
                        "delivery": DELIVERY,
                    },
                },
                24,
                port,
                token,
            )
            results["display_wrong_transform"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(crop_id),
                        "image_artifact_id": f"artifact-{crop_id}-delivered",
                        "pixel": {"x": 32, "y": 32, "coordinate_space": "display_pixels"},
                        "pixel_transform_id": f"transform-{base_id}",
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                25,
                port,
                token,
            )
            results["display_wrong_artifact"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(crop_id),
                        "image_artifact_id": f"artifact-{crop_id}-source",
                        "pixel": {"x": 32, "y": 32, "coordinate_space": "display_pixels"},
                        "pixel_transform_id": f"transform-{crop_id}",
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                26,
                port,
                token,
            )
            results["aim_camera"] = rpc(
                "tools/call",
                {
                    "name": "place_camera",
                    "arguments": {
                        "name": "R1Aim",
                        "location": [3.0, -3.0, 2.4],
                        "look_at": [0.0, 0.0, 0.5],
                        "lens_mm": 50.0,
                    },
                },
                27,
                port,
                token,
            )
            results["persp_observe"] = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "r1",
                        "view": {
                            "kind": "scene_camera",
                            "camera_id": "R1Aim",
                            "resolution": {"width": 256, "height": 256},
                        },
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["R1Cube"]},
                    },
                },
                28,
                port,
                token,
            )
            results["persp_project"] = rpc(
                "tools/call",
                {
                    "name": "execute_bpy_script",
                    "arguments": {
                        "code": PERSPECTIVE_PROJECT,
                        "read_only": True,
                    },
                },
                29,
                port,
                token,
            )
            persp_pixel = ((results["persp_project"].get("structuredContent") or {}).get("result") or {}).get("pixel") or [0, 0]
            results["persp_pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(payload(results["persp_observe"]).get("observation_id")),
                        "image_artifact_id": f"artifact-{payload(results['persp_observe']).get('observation_id')}-source",
                        "pixel": {"x": persp_pixel[0], "y": persp_pixel[1], "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                30,
                port,
                token,
            )
            results["ortho_setup"] = rpc(
                "tools/call",
                {
                    "name": "execute_bpy_script",
                    "arguments": {
                        "code": ORTHO_SETUP,
                        "label": "ortho camera",
                    },
                },
                31,
                port,
                token,
            )
            results["ortho_observe"] = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "r1",
                        "view": {
                            "kind": "scene_camera",
                            "camera_id": "R1Aim",
                            "resolution": {"width": 256, "height": 256},
                        },
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["R1Cube"]},
                    },
                },
                32,
                port,
                token,
            )
            results["ortho_project"] = rpc(
                "tools/call",
                {
                    "name": "execute_bpy_script",
                    "arguments": {
                        "code": PERSPECTIVE_PROJECT,
                        "read_only": True,
                    },
                },
                33,
                port,
                token,
            )
            ortho_pixel = ((results["ortho_project"].get("structuredContent") or {}).get("result") or {}).get("pixel") or [0, 0]
            results["ortho_pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(payload(results["ortho_observe"]).get("observation_id")),
                        "image_artifact_id": f"artifact-{payload(results['ortho_observe']).get('observation_id')}-source",
                        "pixel": {"x": ortho_pixel[0], "y": ortho_pixel[1], "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                34,
                port,
                token,
            )
            results["revision_camera"] = mutate(
                "import bpy\nbpy.data.objects['R1Camera'].location.x += 0.15\nresult = {'ok': True}\n",
                18,
            )
            results["stale_camera"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(base_id),
                        "image_artifact_id": f"artifact-{base_id}-source",
                        "pixel": {"x": 128, "y": 128, "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                19,
                port,
                token,
            )
            results["immutable"] = immutable
            immutable_id = payload(immutable).get("observation_id")
            results["immutable_id"] = immutable_id
            results["immutable_mutate"] = mutate(
                "import bpy\nbpy.data.objects['R1Cube'].location.z += 2.0\nresult = {'moved': True}\n",
                35,
            )
            results["immutable_pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": {
                        "observation": observation_ref(immutable_id, "immutable_snapshot"),
                        "image_artifact_id": f"artifact-{immutable_id}-source",
                        "pixel": {"x": 128, "y": 128, "coordinate_space": "source_pixels"},
                        "layer_policy": "first_visible",
                        "include_uv_overlap_impact": True,
                    },
                },
                14,
                port,
                token,
            )
            results["immutable_restore"] = mutate(
                "import bpy\nbpy.data.objects['R1Cube'].location.z -= 2.0\nresult = {'restored': True}\n",
                36,
            )
            results["immutable_inspect"] = rpc(
                "tools/call",
                {
                    "name": "inspect_object",
                    "arguments": {
                        "observation": observation_ref(immutable_id, "immutable_snapshot"),
                        "object_id": "R1Cube",
                        "fields": ["geometry"],
                        "geometry_state": "both",
                    },
                },
                15,
                port,
                token,
            )
            results["done"] = True
        except Exception as exc:
            failure["error"] = f"{type(exc).__name__}: {exc}"
            failure["traceback"] = traceback.format_exc()

    blender_ai_bridge.register()
    try:
        server.start()
        thread = threading.Thread(target=client, daemon=True)
        thread.start()
        deadline = time.time() + 240
        while not results.get("done") and not failure and time.time() < deadline:
            execution.pump_once()
            time.sleep(0.01)
        thread.join(timeout=2)
        if failure:
            print(failure["error"])
            print(failure["traceback"])
            print("R1_FAIL: exception")
            return 1
        if not results.get("done"):
            print("R1_FAIL: timeout")
            return 1

        revisions = [
            results["revision_before"],
            results["revision_vertex"],
            results["revision_uv"],
            results["revision_light"],
            results["revision_world"],
            results["revision_frame"],
            results["revision_pose"],
            results["revision_subframe"],
            results["revision_camera"],
        ]
        before = payload(results["state_before"])
        after = payload(results["state_after"])
        restore = payload(results["observe"]).get("restore") or {}
        immutable = payload(results["immutable"])
        immutable_pick = payload(results["immutable_pick"])
        immutable_hit = immutable_pick.get("hit") or {}
        checks = {
            "revision_chain": all(revisions[index] != revisions[index - 1] for index in range(1, len(revisions))),
            "immutable_complete": (results["immutable"].get("structuredContent") or {}).get("status") == "complete",
            "immutable_frozen": (
                immutable.get("snapshot_geometry") is True
                and immutable.get("geometry_snapshot_triangles", 0) > 0
            ),
            "immutable_pick_frozen": (
                immutable_hit.get("object") == "R1Cube"
                and immutable_pick.get("frozen") is True
                and immutable_pick.get("stale") is True
                and abs((immutable_hit.get("location") or [0, 0, 99])[2]) < 1.5
            ),
            "immutable_pick_uv": bool(immutable_hit.get("uv")),
            "immutable_inspect_refused": error_code(results["immutable_inspect"]) == "SNAPSHOT_GEOMETRY_UNAVAILABLE",
            "restore_ok": restore.get("ok") is True,
            "restore_camera": before.get("camera") == after.get("camera"),
            "restore_frame": before.get("frame") == after.get("frame"),
            "restore_subframe": before.get("subframe") == after.get("subframe"),
            "restore_active": before.get("active") == after.get("active"),
            "restore_selected": before.get("selected") == after.get("selected"),
            "restore_engine": before.get("engine") == after.get("engine"),
            "capture_restore_ok": (payload(results["capture"]).get("restore") or {}).get("ok") is True,
            "stale_camera": error_code(results["stale_camera"]) == "STALE_OBSERVATION",
            "display_identity_hit": bool((payload(results["display_pick_identity"]).get("hit") or {}).get("object")),
            "display_crop_source_rectangle": payload(results["display_crop"]).get("source_rectangle") == [80, 80, 112, 112],
            "source_pick_crop_hit": bool((payload(results["crop_source_pick"]).get("hit") or {}).get("object")),
            "display_pick_crop_hit": bool((payload(results["crop_display_pick"]).get("hit") or {}).get("object")),
            "display_source_match": (payload(results["crop_source_pick"]).get("hit") or {}).get("object") == (payload(results["crop_display_pick"]).get("hit") or {}).get("object"),
            "display_wrong_transform": error_code(results["display_wrong_transform"]) == "INVALID_INPUT",
            "display_wrong_artifact": error_code(results["display_wrong_artifact"]) == "INVALID_INPUT",
            "perspective_known_point": bool((payload(results["persp_pick"]).get("hit") or {}).get("object")),
            "ortho_known_point": bool((payload(results["ortho_pick"]).get("hit") or {}).get("object")),
        }
        print(json.dumps({"revisions": revisions, "before": before, "after": after, "restore": restore, "checks": checks}, ensure_ascii=False, indent=2))
        print("R1_OK" if all(checks.values()) else "R1_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

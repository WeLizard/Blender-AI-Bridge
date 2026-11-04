# SPDX-License-Identifier: GPL-3.0-or-later
"""R2 acceptance: instance/triangle/barycentric/UV/material/all-intersections pick."""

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


SETUP = """import bpy, math

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)

bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0.5))
cube = bpy.context.active_object
cube.name = 'R2Cube'
mesh = cube.data
if not mesh.uv_layers:
    mesh.uv_layers.new(name='UVMap')
detail = mesh.uv_layers.new(name='Detail')
for loop in mesh.loops:
    detail.data[loop.index].uv = (0.25, 0.75)
mesh.uv_layers.active_index = 0

material_a = bpy.data.materials.new('R2MatA')
material_b = bpy.data.materials.new('R2MatB')
mesh.materials.append(material_a)
mesh.materials.append(material_b)
for index, polygon in enumerate(mesh.polygons):
    polygon.material_index = index % 2

bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 2, 0.5))
blocker = bpy.context.active_object
blocker.name = 'R2Blocker'
bevel = blocker.modifiers.new('R2Bevel', 'BEVEL')
bevel.width = 0.05
bevel.segments = 2

source = bpy.data.collections.new('R2Collection')
bpy.context.scene.collection.children.link(source)
source.objects.link(cube)
bpy.ops.object.empty_add(type='PLAIN_AXES', location=(3, 0, 0.5))
instancer = bpy.context.active_object
instancer.name = 'R2Instancer'
instancer.instance_type = 'COLLECTION'
instancer.instance_collection = source

bpy.ops.object.camera_add(location=(0, -5, 0.5))
camera = bpy.context.active_object
camera.name = 'R2Cam'
camera.rotation_euler = (math.radians(90), 0, 0)
bpy.context.scene.camera = camera

bpy.ops.object.empty_add(location=(3, 0, 0.5))
target = bpy.context.active_object
target.name = 'R2InstTarget'
bpy.ops.object.camera_add(location=(6, -4, 2.4))
instcam = bpy.context.active_object
instcam.name = 'R2InstCam'
track = instcam.constraints.new('TRACK_TO')
track.target = target
track.track_axis = 'TRACK_NEGATIVE_Z'
track.up_axis = 'UP_Y'

bpy.ops.object.light_add(type='SUN', location=(2, -2, 4))
bpy.context.active_object.data.energy = 3.0
world = bpy.context.scene.world or bpy.data.worlds.new('R2World')
bpy.context.scene.world = world
world.use_nodes = True
background = world.node_tree.nodes.get('Background')
if background:
    background.inputs[0].default_value = (0.05, 0.08, 0.12, 1.0)
    background.inputs[1].default_value = 1.0
result = {'cube': cube.name, 'blocker': blocker.name, 'instancer': instancer.name}
"""


def pick_args(observation_id, artifact, pixel, **extra):
    args = {
        "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
        "image_artifact_id": artifact,
        "pixel": {"x": pixel[0], "y": pixel[1], "coordinate_space": "source_pixels"},
        "layer_policy": "first_visible",
        "include_uv_overlap_impact": True,
    }
    args.update(extra)
    return args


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
                {"name": "get_capabilities", "arguments": {"session_id": "r2"}},
                2,
                port,
                token,
            )
            observe = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "r2",
                        "view": {
                            "kind": "scene_camera",
                            "camera_id": "R2Cam",
                            "resolution": {"width": 320, "height": 320},
                        },
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["R2Cube", "R2Blocker"]},
                    },
                },
                3,
                port,
                token,
            )
            results["observe"] = observe
            observation_id = payload(observe).get("observation_id")
            artifact = f"artifact-{observation_id}-source"
            results["all_hits"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": pick_args(
                        observation_id,
                        artifact,
                        (160, 160),
                        layer_policy="all_intersections",
                    ),
                },
                4,
                port,
                token,
            )
            results["detail_uv"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": pick_args(
                        observation_id,
                        artifact,
                        (160, 160),
                        uv_set_id="Detail",
                    ),
                },
                5,
                port,
                token,
            )
            results["missing_uv"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": pick_args(
                        observation_id,
                        artifact,
                        (160, 160),
                        uv_set_id="Missing",
                    ),
                },
                6,
                port,
                token,
            )
            results["selected_blocker"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": pick_args(
                        observation_id,
                        artifact,
                        (160, 160),
                        layer_policy="selected_objects_only",
                        object_ids=["R2Blocker"],
                    ),
                },
                7,
                port,
                token,
            )
            results["miss"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": pick_args(observation_id, artifact, (2, 2)),
                },
                8,
                port,
                token,
            )
            instance_observe = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "r2",
                        "view": {
                            "kind": "scene_camera",
                            "camera_id": "R2InstCam",
                            "resolution": {"width": 320, "height": 320},
                        },
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["R2Cube"]},
                    },
                },
                9,
                port,
                token,
            )
            results["instance_observe"] = instance_observe
            instance_id = payload(instance_observe).get("observation_id")
            results["instance_pick"] = rpc(
                "tools/call",
                {
                    "name": "pick_surface",
                    "arguments": pick_args(
                        instance_id,
                        f"artifact-{instance_id}-source",
                        (160, 160),
                    ),
                },
                10,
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
            print("R2_FAIL: exception")
            return 1
        if not results.get("done"):
            print("R2_FAIL: timeout")
            return 1

        all_hits = payload(results["all_hits"])
        hits = all_hits.get("hits") or []
        first = hits[0] if hits else {}
        second = hits[1] if len(hits) > 1 else {}
        detail = payload(results["detail_uv"])
        selected = payload(results["selected_blocker"])
        instance = payload(results["instance_pick"])
        instance_info = (instance.get("hit") or {}).get("instance") or {}
        checks = {
            "all_hits_count": len(hits) >= 2,
            "all_hits_sorted": len(hits) >= 2 and hits[0].get("distance", 0) <= hits[1].get("distance", 0),
            "first_object": first.get("object") == "R2Cube",
            "second_object": second.get("object") == "R2Blocker",
            "triangle": isinstance(first.get("triangle_index"), int),
            "barycentric": bool(first.get("barycentric")) and abs(sum(first.get("barycentric") or []) - 1.0) < 1e-5,
            "source_face_exact": (first.get("source_face_mapping") or {}).get("status") == "exact",
            "material": bool((first.get("material") or {}).get("name")),
            "uv_sets": {"UVMap", "Detail"}.issubset(set(first.get("uv_sets") or [])),
            "detail_uv": ((detail.get("hit") or {}).get("uv") or {}).get("uv_set_id") == "Detail",
            "missing_uv": error_code(results["missing_uv"]) == "UV_UNAVAILABLE",
            "selected_blocker": (selected.get("hit") or {}).get("object") == "R2Blocker",
            "selected_evaluated": (selected.get("hit") or {}).get("mapping_quality") == "evaluated",
            "selected_source_unavailable": ((selected.get("hit") or {}).get("source_face_mapping") or {}).get("status") == "unavailable",
            "miss": error_code(results["miss"]) == "NO_SURFACE_HIT",
            "instance": instance_info.get("is_instance") is True,
            "instance_id": str(instance_info.get("instance_id") or "").startswith("instance-"),
            "instance_persistent": bool(instance_info.get("persistent_id")),
        }
        print(
            json.dumps(
                {
                    "hits": [
                        {
                            "object": item.get("object"),
                            "distance": item.get("distance"),
                            "mapping": item.get("mapping_quality"),
                            "instance": (item.get("instance") or {}).get("instance_id"),
                        }
                        for item in hits
                    ],
                    "first": {
                        key: first.get(key)
                        for key in ("object", "triangle_index", "barycentric", "material", "source_face_mapping", "uv_sets")
                    },
                    "instance": instance_info,
                    "instance_observe_error": error_code(results["instance_observe"]),
                    "instance_pick_error": error_code(results["instance_pick"]),
                    "instance_observation": payload(results["instance_observe"]).get("observation_id"),
                    "checks": checks,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        print("R2_OK" if all(checks.values()) else "R2_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

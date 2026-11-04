# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end ComfyUI analyses through the bridge: MoGe depth/normals and SAM3."""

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
from blender_ai_bridge.tools import comfy_bridge  # noqa: E402

DELIVERY = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
VIEW = {"kind": "scene_camera", "camera_id": "ComfyCamera", "resolution": {"width": 320, "height": 240}}


def rpc(method, params=None, request_id=1, port=None, token=None, timeout=300):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}).encode("utf-8")
        connection.request(
            "POST",
            "/rpc",
            body=body,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        data = response.read()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: {data[:500]!r}")
        payload = json.loads(data)
        if "error" in payload:
            raise RuntimeError(payload["error"])
        return payload["result"]
    finally:
        connection.close()


def payload(result):
    return (result.get("structuredContent") or {}).get("data") or {}


def error_code(result):
    structured = result.get("structuredContent") or {}
    errors = structured.get("errors") or []
    return errors[0].get("code") if errors else structured.get("code")


def image_parts(result):
    return [part for part in result.get("content") or [] if part.get("type") == "image"]


SETUP = (
    "import bpy, math\n"
    "bpy.ops.object.select_all(action='SELECT')\n"
    "bpy.ops.object.delete(use_global=False)\n"
    "bpy.ops.mesh.primitive_plane_add(size=4.0, location=(0, 0, 0))\n"
    "plane = bpy.context.active_object\n"
    "plane.name = 'ComfyGround'\n"
    "bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0.5))\n"
    "cube = bpy.context.active_object\n"
    "cube.name = 'ComfyCube'\n"
    "bpy.ops.object.empty_add(location=(0, 0, 0.5))\n"
    "target = bpy.context.active_object\n"
    "target.name = 'ComfyTarget'\n"
    "bpy.ops.object.camera_add(location=(3.2, -3.2, 2.4))\n"
    "camera = bpy.context.active_object\n"
    "camera.name = 'ComfyCamera'\n"
    "track = camera.constraints.new('TRACK_TO')\n"
    "track.target = target\n"
    "track.track_axis = 'TRACK_NEGATIVE_Z'\n"
    "track.up_axis = 'UP_Y'\n"
    "bpy.context.scene.camera = camera\n"
    "bpy.ops.object.light_add(type='SUN', location=(2, -2, 4))\n"
    "light = bpy.context.active_object\n"
    "light.data.energy = 3.0\n"
    "world = bpy.context.scene.world or bpy.data.worlds.new('ComfyWorld')\n"
    "bpy.context.scene.world = world\n"
    "world.use_nodes = True\n"
    "background = world.node_tree.nodes.get('Background')\n"
    "if background:\n"
    "    background.inputs[0].default_value = (0.05, 0.08, 0.12, 1.0)\n"
    "    background.inputs[1].default_value = 1.0\n"
    "result = {'camera': camera.name, 'cube': cube.name}\n"
)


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
                {"name": "get_capabilities", "arguments": {"session_id": "comfy-test"}},
                8,
                port,
                token,
            )
            observe = rpc(
                "tools/call",
                {
                    "name": "observe_scene",
                    "arguments": {
                        "session_id": "comfy-test",
                        "view": VIEW,
                        "channels": ["rgb"],
                        "consistency": "live_revision_guarded",
                        "allow_partial": True,
                        "delivery": DELIVERY,
                        "scope": {"object_ids": ["ComfyCube"]},
                    },
                },
                2,
                port,
                token,
            )
            results["observe"] = observe
            observation_id = payload(observe).get("observation_id")
            results["observation_id"] = observation_id
            artifact_id = f"artifact-{observation_id}-source"
            results["artifact_id"] = artifact_id

            started = time.perf_counter()
            results["moge"] = rpc(
                "tools/call",
                {
                    "name": "analyze_reference",
                    "arguments": {
                        "image_artifact_id": artifact_id,
                        "analyses": ["depth", "normals"],
                        "model_ids": ["moge"],
                        "requested_use": "task_evidence",
                        "delivery": DELIVERY,
                    },
                },
                3,
                port,
                token,
            )
            results["moge_seconds"] = round(time.perf_counter() - started, 1)

            started = time.perf_counter()
            results["sam3"] = rpc(
                "tools/call",
                {
                    "name": "segment_reference",
                    "arguments": {
                        "image_artifact_id": artifact_id,
                        "prompt": "cube",
                        "model_ids": ["sam3"],
                        "delivery": DELIVERY,
                    },
                },
                4,
                port,
                token,
            )
            results["sam3_seconds"] = round(time.perf_counter() - started, 1)

            results["bad_analysis"] = rpc(
                "tools/call",
                {
                    "name": "analyze_reference",
                    "arguments": {
                        "image_artifact_id": artifact_id,
                        "analyses": ["intrinsics"],
                        "model_ids": ["moge"],
                        "requested_use": "visual_hypothesis",
                        "delivery": DELIVERY,
                    },
                },
                5,
                port,
                token,
            )
            results["missing_prompt"] = rpc(
                "tools/call",
                {
                    "name": "analyze_reference",
                    "arguments": {
                        "image_artifact_id": artifact_id,
                        "analyses": ["segmentation"],
                        "model_ids": ["sam3"],
                        "requested_use": "visual_hypothesis",
                        "delivery": DELIVERY,
                    },
                },
                6,
                port,
                token,
            )
            results["bad_artifact"] = rpc(
                "tools/call",
                {
                    "name": "analyze_reference",
                    "arguments": {
                        "image_artifact_id": "artifact-doesnotexist-source",
                        "analyses": ["depth"],
                        "model_ids": ["moge"],
                        "requested_use": "visual_hypothesis",
                        "delivery": DELIVERY,
                    },
                },
                7,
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
        deadline = time.time() + 600
        while not results.get("done") and not failure and time.time() < deadline:
            execution.pump_once()
            time.sleep(0.01)
        thread.join(timeout=2)
        if failure:
            print(failure["error"])
            print(failure["traceback"])
            print("COMFY_FAIL: exception")
            return 1
        if not results.get("done"):
            print("COMFY_FAIL: timeout")
            return 1
        moge = payload(results["moge"])
        sam3 = payload(results["sam3"])
        observation_id = results["observation_id"]
        predictions = moge.get("predictions") or []
        kinds = [item.get("kind") for item in predictions]
        moge_images = image_parts(results["moge"])
        sam3_images = image_parts(results["sam3"])
        depth = next((item for item in predictions if item.get("kind") == "depth"), {})
        normals = next((item for item in predictions if item.get("kind") == "normals"), {})
        segment = (sam3.get("predictions") or [{}])[0]
        checks = {
            "observation": bool(observation_id),
            "moge_status_partial": (results["moge"].get("structuredContent") or {}).get("status") == "partial",
            "moge_provenance": (results["moge"].get("structuredContent") or {}).get("provenance") == "model_estimated",
            "moge_kinds": kinds == ["depth", "normals"],
            "depth_relative": depth.get("scale_status") == "relative" and depth.get("units") is None,
            "normals_estimated": normals.get("surface_definition") == "model_estimated",
            "moge_shas": all(len(item.get("sha256") or "") == 64 for item in predictions),
            "moge_files": all(Path(item.get("path") or "").is_file() for item in predictions),
            "moge_images": len(moge_images) == 2,
            "moge_job": any(job.get("kind") == "moge" for job in moge.get("jobs") or []),
            "moge_observation_link": any(
                core.get("observation_id") == observation_id for core in moge.get("observations") or []
            ),
            "moge_registry": bool((moge.get("registry") or {}).get("artifacts")),
            "moge_warning": any("relative" in warning for warning in moge.get("warnings") or []),
            "sam3_kind": segment.get("kind") == "segmentation" and segment.get("prompt") == "cube",
            "sam3_sha": len(segment.get("sha256") or "") == 64,
            "sam3_image": len(sam3_images) == 1,
            "sam3_job": any(job.get("kind") == "sam3" for job in sam3.get("jobs") or []),
            "bad_analysis": error_code(results["bad_analysis"]) == "MODEL_UNAVAILABLE",
            "missing_prompt": error_code(results["missing_prompt"]) == "INVALID_INPUT",
            "bad_artifact": error_code(results["bad_artifact"]) == "ARTIFACT_UNAVAILABLE",
        }
        summary = {
            "observation": observation_id,
            "moge_seconds": results["moge_seconds"],
            "sam3_seconds": results["sam3_seconds"],
            "depth": {key: depth.get(key) for key in ("model", "sha256", "size_bytes", "scale_status")},
            "normals": {key: normals.get(key) for key in ("model", "sha256", "size_bytes", "surface_definition")},
            "segmentation": {key: segment.get(key) for key in ("model", "sha256", "prompt")},
            "moge_images": len(moge_images),
            "sam3_images": len(sam3_images),
            "jobs": [moge.get("jobs"), sam3.get("jobs")],
            "comfy_url": comfy_bridge.BASE_URL,
            "checks": checks,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        ok = all(checks.values())
        print("COMFY_OK" if ok else "COMFY_FAIL: assertions")
        return 0 if ok else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

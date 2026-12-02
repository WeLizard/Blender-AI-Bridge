# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for render_diagnostic_pass: native diagnostic vision passes."""

import json
import sys
import threading
import time
import traceback
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import execution, server  # noqa: E402

sys.path.insert(0, str(PROJECT / "tests"))
from smoke_blender import rpc, http_json  # noqa: E402

PASSES = ["clay", "matcap", "wireframe", "uv_checker", "material_id", "normal", "ao", "depth"]


def pixel_stats(path):
    import numpy as np
    img = bpy.data.images.load(str(path))
    px = np.array(img.pixels[:]).reshape(-1, 4)[:, :3]
    quant = (px * 31).astype(int)
    distinct = len(np.unique(quant[:, 0] * 1024 + quant[:, 1] * 32 + quant[:, 2]))
    bpy.data.images.remove(img)
    return float(px.mean()), float(px.std()), distinct


def snapshot():
    scene = bpy.context.scene
    vl = bpy.context.view_layer
    sh = scene.display.shading
    tree = getattr(scene, "compositing_node_group", None) or getattr(scene, "node_tree", None)
    return {
        "engine": scene.render.engine,
        "res": (scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage),
        "filepath": scene.render.filepath,
        "file_format": scene.render.image_settings.file_format,
        "film_transparent": scene.render.film_transparent,
        "view_transform": scene.view_settings.view_transform,
        "look": scene.view_settings.look,
        "shading": (sh.light, sh.color_type, tuple(sh.single_color), sh.render_pass),
        "use_nodes": scene.use_nodes,
        "use_compositing": scene.render.use_compositing,
        "samples": scene.cycles.samples,
        "comp_tree": tree.name if tree else None,
        "comp_nodes": len(tree.nodes) if tree else 0,
        "passes": tuple(
            getattr(vl, name)
            for name in ("use_pass_normal", "use_pass_mist", "use_pass_ambient_occlusion", "use_pass_cryptomatte_material")
            if hasattr(vl, name)
        ),
        "material_override": vl.material_override.name if vl.material_override else None,
        "mist": (
            scene.world.mist_settings.use_mist,
            scene.world.mist_settings.intensity,
            scene.world.mist_settings.start,
            scene.world.mist_settings.depth,
            scene.world.mist_settings.falloff,
        ) if scene.world else None,
        "camera": scene.camera.name if scene.camera else None,
        "objects": tuple(sorted(o.name for o in scene.objects)),
        "materials": tuple(sorted(m.name for m in bpy.data.materials)),
        "modifiers": tuple((o.name, tuple(m.name for m in o.modifiers)) for o in scene.objects),
    }


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 0))
    cube = bpy.context.active_object
    cube.name = "DiagCube"
    mat_a = bpy.data.materials.new("DiagA")
    mat_a.diffuse_color = (0.8, 0.05, 0.05, 1)
    mat_b = bpy.data.materials.new("DiagB")
    mat_b.diffuse_color = (0.05, 0.05, 0.8, 1)
    cube.data.materials.append(mat_a)
    cube.data.materials.append(mat_b)
    for poly in cube.data.polygons[3:]:
        poly.material_index = 1
    cam_data = bpy.data.cameras.new("DiagCam")
    cam = bpy.data.objects.new("DiagCam", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    cam.location = (4, -4, 3)
    cam.rotation_euler = (cam.location * -1).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam
    bpy.context.scene.world = bpy.data.worlds.new("DiagWorld")

    holder = {}
    failure = {}

    def client():
        try:
            for _ in range(100):
                if server.STATE["port"]:
                    break
                time.sleep(0.05)
            port = server.STATE["port"]
            token = server.STATE["token"]
            ctx = rpc("tools/call", {"name": "observe_write_context", "arguments": {}}, 1, port, token)
            ctx_data = ctx.get("structuredContent") or ctx.get("data") or {}
            status, acquired = http_json(
                "POST", "/rpc",
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "write_lease_acquire",
                            "arguments": {
                                "scene_id": ctx_data.get("scene_id"),
                                "expected_revision": ctx_data.get("revision"),
                                "ttl_seconds": 3600,
                            },
                            "_meta": {"blender_ai_bridge/acquire_nonce": "diag-test-nonce-0001"}}},
                token=token, port=port,
            )
            lease_ctx = (acquired.get("_bridge_private") or {}).get("write_context") or {}
            holder["result"] = rpc(
                "tools/call",
                {"name": "render_diagnostic_pass",
                 "arguments": {"passes": PASSES, "width": 128, "height": 128},
                 "_meta": {"blender_ai_bridge/write_context": lease_ctx}},
                3, port, token,
            )
            holder["done"] = True
        except Exception as exc:
            failure["error"] = f"{type(exc).__name__}: {exc}"
            failure["traceback"] = traceback.format_exc()

    blender_ai_bridge.register()
    try:
        server.start()
        before = snapshot()
        thread = threading.Thread(target=client, daemon=True)
        thread.start()
        deadline = time.time() + 300
        while not holder.get("done") and not failure and time.time() < deadline:
            execution.pump_once()
            time.sleep(0.01)
        thread.join(timeout=2)
        after = snapshot()
        if failure:
            print(failure["error"])
            print(failure["traceback"])
            print("DIAGNOSTIC_FAIL: exception")
            return 1
        result = holder.get("result") or {}
        data = result.get("structuredContent") or {}
        if result.get("isError"):
            print("TOOL_ERROR " + json.dumps(data, default=str)[:1500])
            for c in result.get("content", []):
                if c.get("type") == "text":
                    print(c["text"][:1500])
        checks = {}
        checks["tool_success"] = not result.get("isError")
        entries = {item.get("pass"): item for item in data.get("passes", [])}
        checks["all_passes_returned"] = set(entries) == set(PASSES)
        checks["images_written"] = all(
            entries.get(name, {}).get("path") and Path(entries[name]["path"]).is_file()
            and entries[name].get("width") == 128
            for name in PASSES
        )
        checks["provenance_native"] = all(
            entries.get(name, {}).get("provenance") == "native_diagnostic" for name in PASSES
        )
        images = [c for c in result.get("content", []) if c.get("type") == "image"]
        checks["image_content"] = len(images) == len(PASSES)
        if set(entries) == set(PASSES):
            normal_mean, _normal_std, normal_distinct = pixel_stats(entries["normal"]["path"])
            checks["normal_is_not_beauty"] = normal_distinct >= 6 and 0.05 < normal_mean < 0.6
            import numpy as np
            nimg = bpy.data.images.load(str(entries["normal"]["path"]))
            npx = np.array(nimg.pixels[:]).reshape(128, 128, 4)
            bpy.data.images.remove(nimg)
            checks["normal_negative_face_visible"] = float(npx[58, 35, :3].max()) > 0.15
            ao_mean, _ao_std, _ao_distinct = pixel_stats(entries["ao"]["path"])
            checks["ao_white_on_isolated_cube"] = ao_mean > 0.5
            depth_mean, _depth_std, depth_distinct = pixel_stats(entries["depth"]["path"])
            depth_detail = entries["depth"].get("detail") or {}
            checks["depth_gradient_normalized"] = depth_distinct >= 4 and 0.05 < depth_mean < 0.95
            checks["depth_metric_bounds_reported"] = (
                depth_detail.get("depth_max_m", 0) > depth_detail.get("depth_min_m", 0) > 0
            )
        checks["state_restored"] = before == after
        if before != after:
            diff = {k: (before[k], after[k]) for k in before if before[k] != after[k]}
            print("STATE_DIFF " + json.dumps(diff, default=str))
        # a scene with its own (empty) compositor and sequencer on: Workbench passes still write their
        # file, also right after a compositor pass, and the scene settings come back
        from blender_ai_bridge.tools import diagnostic
        scene = bpy.context.scene
        empty = bpy.data.node_groups.new("SceneComp", "CompositorNodeTree")
        scene.compositing_node_group = empty
        scene.render.use_compositing = True
        scene.render.use_sequencer = True
        try:
            direct = diagnostic.render_diagnostic_pass(["clay", "depth", "matcap"], 96, 96)["structuredContent"]
            written = all(Path(item["path"]).is_file() for item in direct["passes"]) and len(direct["passes"]) == 3
        except Exception as exc:  # the old behaviour: FileNotFoundError, no PNG written
            written = False
            print("SCENE_COMPOSITOR_ERROR " + str(exc))
        checks["scene_compositor_does_not_swallow_render"] = (
            written and scene.compositing_node_group == empty and scene.render.use_compositing
            and scene.render.use_sequencer
        )
        print(json.dumps({"checks": checks}, indent=2))
        print("DIAGNOSTIC_OK" if all(checks.values()) else "DIAGNOSTIC_FAIL")
        return 0 if all(checks.values()) else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())
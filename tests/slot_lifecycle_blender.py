"""Owned native image bundles, TTL under busy main thread, crash isolation, watchdog."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
import bpy
from blender_ai_bridge import client_context, server
from blender_ai_bridge.tools import call_tool, slots, slot_config
from blender_ai_bridge.tools.candidate_store import sha
from blender_ai_bridge.mcp_server import forward

ROOT = Path(os.environ["S2_TEST_ROOT"])
checks = {}
config = dict(slot_config.DEFAULTS, watchdog_seconds=5)
path = slot_config.config_path()
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(config))


def call(name, **arguments):
    response = call_tool(name, arguments)
    body = response.get("structuredContent", {})
    if response.get("isError"):
        raise AssertionError(body)
    return body.get("data", body)


def ready(identifier):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        record = slots.MANAGER.db.read(identifier)
        if record["state"] == "ready":
            return record
        if record["state"] in {"failed", "crashed"}:
            raise AssertionError(record)
        time.sleep(0.03)
    raise AssertionError(record)


def settled(identifier):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        record = slots.MANAGER.db.read(identifier)
        if record["state"] in {"closed", "crashed", "failed"}:
            return record
        time.sleep(0.03)
    raise AssertionError(record)


def rpc(record, name, arguments):
    discovery = json.loads(
        (server.DISCOVERY_DIR / (str(record["pid"]) + ".json")).read_text()
    )
    return forward(
        discovery,
        {
            "jsonrpc": "2.0",
            "id": "native-lifecycle",
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": arguments,
                "_meta": {
                    "blender_ai_bridge/client": {
                        "client_key": "lifecycle-owner",
                        "name": "S2Lifecycle",
                        "version": "1",
                    }
                },
            },
        },
    )


bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
bpy.ops.mesh.primitive_cube_add()
cube = bpy.context.object
cube.name = "ImageCube"
image = bpy.data.images.new("OriginalImage", width=2, height=2)
image.filepath_raw = str(ROOT / "author-image.png")
image.file_format = "PNG"
image.save()
bpy.data.images.remove(image)
image = bpy.data.images.load(str(ROOT / "author-image.png"))
image.name = "UnpackedSource"
material = bpy.data.materials.new("ImageMaterial")
material.use_nodes = True
node = material.node_tree.nodes.new("ShaderNodeTexImage")
node.image = image
cube.data.materials.append(material)
author = ROOT / "author.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(author), check_existing=False)
original_sha = sha(author)
image_sha = sha(ROOT / "author-image.png")
cube.location.z = 2
bpy.context.view_layer.update()
identity = (
    bpy.data.filepath,
    bool(bpy.data.is_dirty),
    image.filepath,
    bool(image.packed_file),
    list(cube.location),
)
server.start()
dummy = subprocess.Popen(
    [os.environ["S2_TEST_PYTHON"], "-c", "import time; time.sleep(120)"],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    creationflags=0x08000000 if os.name == "nt" else 0,
)
actor = client_context.validate("lifecycle-owner", "S2Lifecycle", "1")
try:
    with client_context.scope(actor):
        copied = call("save_scene_copy", operation_key="bundle")
        copyrecord = slots.MANAGER.read_copy(copied["copy_id"])
        manifest = copyrecord["lineage"]["dependencies"]
        checks["frozen_external_image_manifest"] = (
            len(manifest["images"]) == 1
            and manifest["images"][0]["sha256"] == image_sha
        )
        checks["live_image_paths_packing_dirty_unchanged"] = (
            identity
            == (
                bpy.data.filepath,
                bool(bpy.data.is_dirty),
                image.filepath,
                bool(image.packed_file),
                list(cube.location),
            )
            and sha(author) == original_sha
        )
        # Change our own external test file after bundle capture; the child must use frozen bytes.
        with (ROOT / "author-image.png").open("ab") as handle:
            handle.write(b"S2-frozen-source-test")
        identifier = call(
            "slot_open", source=copied["source"], operation_key="image-slot"
        )["slot"]["slot_id"]
        record = ready(identifier)
        private = slots.MANAGER.db.directory(identifier)
        frozen = private / manifest["images"][0]["file"]
        checks["child_uses_frozen_image_bytes"] = (
            sha(frozen) == image_sha and sha(ROOT / "author-image.png") != image_sha
        )
        inspection = rpc(record, "inspect_material", {"material_id": "ImageMaterial"})
        checks["child_material_readable"] = not inspection.get("isError")
        refused = call_tool("cleanup_scene_copy", {"copy_id": copied["copy_id"]})
        checks["copy_cleanup_active_consumer_refused"] = bool(refused.get("isError"))
        call("slot_heartbeat", slot_id=identifier, ttl_minutes=0.01)

        def busy_main(*unused):
            time.sleep(1.2)

        bpy.app.handlers.render_pre.append(busy_main)
        try:
            result = call_tool(
                "render_viewport",
                {
                    "width": 64,
                    "height": 64,
                    "view": "three_quarter",
                    "quality": "final",
                    "engine": "BLENDER_EEVEE",
                },
            )
            checks["parent_gpu_render_completed"] = not result.get("isError")
            if result.get("isError"):
                print("PARENT_RENDER_ERROR "+json.dumps(result),flush=True)
            checks["ttl_reaped_while_parent_main_render_busy"] = (
                identifier not in slots.MANAGER.active
            )
        finally:
            bpy.app.handlers.render_pre.remove(busy_main)
        checks["ttl_closed_only_owned_slot"] = (
            settled(identifier)["state"] == "closed" and dummy.poll() is None
        )
        # The finished child's own finalized blend carries packed image dependencies.
        with bpy.data.libraries.load(str(private / "working.blend"), link=False) as (
            available,
            loaded,
        ):
            loaded.materials = ["ImageMaterial"]
        loaded_image = next(
            n.image
            for n in loaded.materials[0].node_tree.nodes
            if n.type == "TEX_IMAGE"
        )
        checks["child_image_packed"] = bool(
            loaded_image.packed_file or loaded_image.packed_files
        )
        a = call("slot_open", source=copied["source"], operation_key="crash-a")["slot"][
            "slot_id"
        ]
        b = call("slot_open", source=copied["source"], operation_key="crash-b")["slot"][
            "slot_id"
        ]
        ready(a)
        peer = ready(b)
        slots.MANAGER.active[a]["process"].kill()
        checks["one_crash_preserves_peer_and_foreign"] = (
            settled(a)["state"] == "crashed"
            and not rpc(peer, "scene_overview", {}).get("isError")
            and dummy.poll() is None
        )
        # Parent control loss: the child's own non-bpy watchdog exits without PID adoption.
        slots.MANAGER.authority.close()
        checks["orphan_watchdog_self_exits"] = settled(b)["state"] == "crashed"
        checks["all_owned_slot_handles_released"] = (
            not slots.MANAGER.active and slots.MANAGER.authority.lease is None
        )
        checks["copy_cleanup_after_consumers"] = call(
            "cleanup_scene_copy", copy_id=copied["copy_id"]
        )["cleaned"]
        checks["published_author_file_unchanged"] = sha(author) == original_sha
    print("SLOT_LIFECYCLE_NATIVE " + json.dumps(checks, sort_keys=True), flush=True)
    (ROOT / "checks.json").write_text(json.dumps(checks, indent=2))
    assert all(checks.values()), checks
finally:
    slots.shutdown()
    server.stop()
    dummy.terminate()
    dummy.wait(timeout=5)
checks["all_control_threads_stopped"] = not any(
    t.name.startswith("bridge-slot-") for t in threading.enumerate()
)
assert checks["all_control_threads_stopped"]
print("SLOT_LIFECYCLE_NATIVE_OK " + json.dumps(checks), flush=True)

"""Native S2: one owned synthetic parent, four independently editable copies."""

import json
import os
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
import bpy
from blender_ai_bridge import client_context, server
from blender_ai_bridge.tools import call_tool, slots
from blender_ai_bridge.tools.candidate_store import sha
from blender_ai_bridge.mcp_server import forward

assert bpy.app.background and os.environ.get("BLENDER_AI_BRIDGE_SLOT_ROOT")
ROOT = Path(os.environ["BLENDER_AI_BRIDGE_SLOT_ROOT"]).parent
checks = {}


def call(name, **arguments):
    response = call_tool(name, arguments)
    body = response.get("structuredContent", {})
    if response.get("isError"):
        raise AssertionError(body)
    return body.get("data", body)


def rpc(record, name, arguments):
    return forward(
        record,
        {
            "jsonrpc": "2.0",
            "id": "native",
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": arguments,
                "_meta": {
                    "blender_ai_bridge/client": {
                        "client_key": "native-owner",
                        "name": "S2Native",
                        "version": "1",
                    }
                },
            },
        },
    )


def wait_ready(ids):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        records = [slots.MANAGER.db.read(i) for i in ids]
        if all(r["state"] == "ready" for r in records):
            return records
        if any(r["state"] in {"failed", "crashed"} for r in records):
            raise AssertionError(records)
        time.sleep(0.05)
    raise AssertionError(records)


def discovery(record):
    return json.loads(
        (server.DISCOVERY_DIR / (str(record["pid"]) + ".json")).read_text()
    )


# Rich native data, including unsaved mutation, without touching owner files.
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
bpy.ops.mesh.primitive_cube_add()
cube = bpy.context.object
cube.name = "SlotCube"
cube.shape_key_add(name="Basis")
cube.shape_key_add(name="Smile")
cube.data.shape_keys.key_blocks["Smile"].data[0].co.z += 0.2
material = bpy.data.materials.new("SlotMaterial")
material.use_nodes = True
cube.data.materials.append(material)
image = bpy.data.images.new("SlotPacked", width=2, height=2)
image.pack()
node = material.node_tree.nodes.new("ShaderNodeTexImage")
node.image = image

bpy.ops.object.armature_add()
armature = bpy.context.object
armature.name = "SlotArmature"
armature.keyframe_insert(data_path="location", frame=1)
armature.location.x = 1
armature.keyframe_insert(data_path="location", frame=2)
cube.location.x = 3.25
bpy.context.view_layer.update()
source = (
    bpy.data.filepath,
    bool(bpy.data.is_dirty),
    list(cube.location),
    len(bpy.data.objects),
)
server.start()
actor = client_context.validate("native-owner", "S2Native", "1")
try:
    with client_context.scope(actor):
        copied = call("save_scene_copy", operation_key="source-copy")
        identifiers = []
        for index in range(4):
            identifiers.append(
                call(
                    "slot_open",
                    source=copied["source"],
                    operation_key="four-" + str(index),
                    label="native-" + str(index),
                )["slot"]["slot_id"]
            )
        records = wait_ready(identifiers)
        checks["four_distinct_processes_ports_instances"] = all(
            len({r[key] for r in records}) == 4
            for key in ("pid", "port", "instance_id")
        )
        checks["source_unsaved_unchanged"] = (
            source
            == (
                bpy.data.filepath,
                bool(bpy.data.is_dirty),
                list(cube.location),
                len(bpy.data.objects),
            )
            and not bpy.data.filepath
        )
        child = discovery(records[0])
        result = rpc(
            child, "slot_transform", {"object_name": "SlotCube", "location": [9, 8, 7]}
        )
        checks["typed_edit_one_child"] = not result.get("isError") and result[
            "structuredContent"
        ]["data"]["location"] == [9, 8, 7]
        checks["parent_unchanged_after_edit"] = list(cube.location) == source[2]
        other = rpc(
            discovery(records[1]), "get_object_details", {"object_names": ["SlotCube"]}
        )
        checks["other_slot_unchanged"] = str(source[2][0]) in json.dumps(other)
        for name, args in (
            (
                "execute_bpy_script",
                {"code": "raise RuntimeError('must not run')", "read_only": True},
            ),
            ("submit_render_job", {}),
            ("slot_open", {"operation_key": "nested"}),
        ):
            result = rpc(child, name, args)
            checks["forbidden_" + name] = bool(result.get("isError"))
        output = ROOT / "published.blend"
        first = rpc(
            child,
            "slot_publish",
            {
                "objects": ["SlotCube"],
                "output_path": str(output),
                "operation_key": "publish-one",
            },
        )
        checks["published_new_file"] = not first.get("isError") and output.is_file()
        if output.is_file():
            digest = sha(output)
            second = rpc(
                child,
                "slot_publish",
                {
                    "objects": ["SlotCube"],
                    "output_path": str(output),
                    "operation_key": "publish-one",
                },
            )
            checks["publication_replay"] = (
                not second.get("isError") and sha(output) == digest
            )
            collision = rpc(
                child,
                "slot_publish",
                {
                    "objects": ["SlotCube"],
                    "output_path": str(output),
                    "operation_key": "other-op",
                },
            )
            checks["publication_existing_refused"] = (
                bool(collision.get("isError")) and sha(output) == digest
            )
            with bpy.data.libraries.load(str(output), link=False) as (
                available,
                loaded,
            ):
                checks["publication_selection_appendable"] = (
                    available.objects == ["SlotCube"]
                    and "SlotMaterial" in available.materials
                    and "SlotPacked" in available.images
                )
        # Actual two-slot FIFO tasks; status/cancel bypass each child's busy Blender thread.
        view = {
            "generated_camera": {
                "projection": "ORTHO",
                "target": [3.25, 0, 0],
                "direction": [4, -6, 3],
                "ortho_scale": 8,
            }
        }
        spec = {
            "views": [view for unused in range(18)],
            "width": 64,
            "height": 64,
            "samples": 1,
            "engine": "BLENDER_EEVEE",
            "lighting_preset": "studio",
        }
        a = rpc(
            discovery(records[1]), "render_views", {**spec, "operation_key": "render-a"}
        )
        assert not a.get("isError"), a
        a_id = a["structuredContent"]["data"]["job"]["job_id"]
        b = rpc(
            discovery(records[2]), "render_views", {**spec, "operation_key": "render-b"}
        )
        assert not b.get("isError"), b
        b_id = b["structuredContent"]["data"]["job"]["job_id"]
        # Third queued job is cancelled without creating any images.
        c = rpc(
            discovery(records[3]), "render_views", {**spec, "operation_key": "render-c"}
        )
        assert not c.get("isError"), c
        c_id = c["structuredContent"]["data"]["job"]["job_id"]
        cancelled = rpc(discovery(records[3]), "slot_job_cancel", {"job_id": c_id})
        checks["queued_cancel_terminal_without_render"] = (
            not cancelled.get("isError")
            and cancelled["structuredContent"]["data"]["job"]["state"] == "cancelled"
        )
        start = time.monotonic()
        status = rpc(discovery(records[1]), "slot_job_status", {"job_id": a_id})
        checks["status_fast_while_rendering"] = (
            time.monotonic() - start < 2 and not status.get("isError")
        )
        cancellation = rpc(discovery(records[1]), "slot_job_cancel", {"job_id": a_id})
        checks["running_cancel_requested"] = not cancellation.get(
            "isError"
        ) and cancellation["structuredContent"]["data"]["job"]["state"] in {
            "cancelling",
            "cancelled",
        }
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            aj = slots.MANAGER.read_job(a_id)
            bj = slots.MANAGER.read_job(b_id)
            if aj["state"] in {"cancelled", "completed", "failed"} and bj["state"] in {
                "cancelled",
                "completed",
                "failed",
            }:
                break
            time.sleep(0.05)
        checks["second_render_completed"] = bj["state"] == "completed"
        checks["fifo_gpu_no_overlap"] = bj.get("started_at", 0) >= aj.get(
            "finished_at", float("inf")
        )
        checks["contact_sheet_manifest_18"] = (
            bj.get("result", {}).get("completed") == 18
            and len(bj.get("result", {}).get("contact_sheet", {}).get("cells", []))
            == 18
        )
        if bj["state"] != "completed":
            print("JOB_B_FAILURE " + json.dumps(bj), flush=True)
        checks["cancelled_partial_not_complete"] = (
            aj["state"] == "cancelled"
            and aj.get("result", {}).get("status") != "completed"
        )
        cleaned = rpc(discovery(records[2]), "slot_job_cleanup", {"job_id": b_id})
        checks["terminal_job_cleanup"] = not cleaned.get(
            "isError"
        ) and slots.MANAGER.read_job(b_id).get("cleaned")
        for identifier in identifiers:
            call("slot_close", slot_id=identifier, operation_key="close-" + identifier)
        deadline = time.monotonic() + 15
        while slots.MANAGER.active and time.monotonic() < deadline:
            time.sleep(0.05)
        checks["all_children_reaped"] = (
            not slots.MANAGER.active and slots.MANAGER.authority.lease is None
        )
        # Saved native snapshot independently contains complex source datablocks.
        with bpy.data.libraries.load(
            str(slots.MANAGER.db.directory(identifiers[0]) / "source.blend"), link=False
        ) as (available, loaded):
            checks["native_armature_keys_material_image_action"] = all(
                (
                    "SlotArmature" in available.objects,
                    "SlotMaterial" in available.materials,
                    "SlotPacked" in available.images,
                    bool(available.actions),
                )
            )
    print("AGENT_SLOTS_NATIVE " + json.dumps(checks, sort_keys=True), flush=True)
    (ROOT / "native-checks.json").write_text(json.dumps(checks, indent=2))
    assert all(checks.values()), checks
finally:
    slots.shutdown()
    server.stop()
checks["control_and_lifecycle_threads_stopped"] = not any(
    t.name.startswith("bridge-slot-") for t in threading.enumerate()
)
print("AGENT_SLOTS_NATIVE_OK " + json.dumps(checks), flush=True)

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless authored UV artifact acceptance through the authenticated MCP proxy."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import struct
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import bmesh
import bpy

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import blender_ai_bridge
from blender_ai_bridge import execution, mcp_server, server

SIZE = 256
TOOL = "inspect_uv_artifacts"


def create_fixture():
    mesh = bpy.data.meshes.new("BAB34_UV")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (.5, 1, 0), (.5, -1, 0)], [], [(0, 1, 2), (1, 0, 3)])
    mesh.update()
    target = bpy.data.objects.new("BAB34_Authored", mesh)
    bpy.context.scene.collection.objects.link(target)
    target.scale = (2, 3, 1)
    for name, lower_v in (("Equal", .375), ("Unequal", .125)):
        layer = mesh.uv_layers.new(name=name)
        coordinates = [(.25, .5), (.75, .5), (.5, .625), (.5, lower_v)]
        for loop in mesh.loops:
            layer.data[loop.index].uv = coordinates[loop.vertex_index]
    mesh.uv_layers.active = mesh.uv_layers["Equal"]
    # The target starts unselected, with a different mesh active.
    other = bpy.data.objects.new("BAB34_ActiveDecoy", mesh.copy())
    bpy.context.scene.collection.objects.link(other)
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    other.select_set(True)
    bpy.context.view_layer.objects.active = other
    bpy.context.view_layer.update()
    return target


def create_coincident_uv_fixture():
    mesh = bpy.data.meshes.new("BAB34_TwoOverlaidIslands")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0),
                      (3, 0, 0), (5, 0, 0), (3, 2, 0)], [], [(0, 1, 2), (3, 4, 5)])
    mesh.update()
    target = bpy.data.objects.new("BAB34_Disconnected", mesh)
    bpy.context.scene.collection.objects.link(target)
    layer = mesh.uv_layers.new(name="Coincident")
    for index, value in enumerate([(.25, .25), (.75, .25), (.25, .75)] * 2):
        layer.data[index].uv = value
    return target


def snapshot(target):
    mesh = target.data
    layers = {}
    if mesh.is_editmode:
        bm = bmesh.from_edit_mesh(mesh)
        for layer in mesh.uv_layers:
            channel = bm.loops.layers.uv[layer.name]
            layers[layer.name] = [[tuple(loop[channel].uv) for loop in face.loops] for face in bm.faces]
    else:
        layers = {layer.name: [tuple(item.uv) for item in layer.data] for layer in mesh.uv_layers}
    active = bpy.context.view_layer.objects.active
    return {"uv_layers": layers,
            "active_uv": mesh.uv_layers.active.name, "active_index": mesh.uv_layers.active_index,
            "selected_objects": sorted(obj.name for obj in bpy.context.selected_objects),
            "active_object": active.name if active else None, "target_mode": target.mode,
            "context_mode": bpy.context.mode, "blend_filepath": bpy.data.filepath,
            "image_datablocks": sorted(bpy.data.images.keys())}


def read_rgb_png(blob):
    """Read the actual inline RGB8 PNG and validate its chunks and scanlines."""
    assert blob[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    payload = bytearray()
    texts = {}
    while offset < len(blob):
        length, tag = struct.unpack_from(">I4s", blob, offset)
        start = offset + 8
        data = blob[start:start + length]
        offset = start + length + 4
        assert zlib.crc32(tag + data) == struct.unpack_from(">I", blob, offset - 4)[0]
        if tag == b"IHDR":
            width, height, depth, mode, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            assert (depth, mode, compression, filtering, interlace) == (8, 2, 0, 0, 0)
        elif tag == b"IDAT":
            payload.extend(data)
        elif tag == b"tEXt":
            key, val = data.split(b"\0", 1)
            texts[key.decode()] = val.decode()
    pixels = zlib.decompress(payload)
    stride = 1 + 3 * width
    assert len(pixels) == height * stride and all(value == 0 for value in pixels[::stride])

    def pixel(x, y):
        assert 0 <= x < width and 0 <= y < height
        index = y * stride + x * 3 + 1
        return tuple(pixels[index:index + 3])

    return (width, height), texts, pixel


def checked_artifacts(response):
    assert response["isError"] is False, response.get("structuredContent")
    env = response["structuredContent"]
    assert env["status"] == "complete", env
    data = env["data"]
    assert data["source"] == "authored_mesh"
    assert [item["role"] for item in data["images"]] == ["uv_layout", "relative_area_stretch"]
    assert len(response["content"]) == 3
    decoded = {}
    for entry in data["images"]:
        item = response["content"][entry["content_index"]]
        assert item["mimeType"] == entry["mime_type"] == "image/png" and item["type"] == "image"
        blob = base64.b64decode(item["data"], validate=True)
        assert hashlib.sha256(blob).hexdigest() == entry["sha256"]
        shape, texts, pixel = read_rgb_png(blob)
        assert shape == (entry["width"], entry["height"]) == (SIZE, SIZE)
        assert texts["Title"] == entry["title"]
        decoded[entry["role"]] = (blob, pixel)
    return data, decoded


def at_uv(data, pixel, u, v):
    transform = data["uv_to_pixel"]
    scale = transform["pixels_per_uv_unit"]
    return pixel(math.floor((u - transform["u_left"]) * scale),
                 math.floor((transform["v_top"] - v) * scale))


def run_fixture(output):
    target = create_fixture()
    coincident = create_coincident_uv_fixture()
    decoy = bpy.context.view_layer.objects.active
    results = {}
    snapshots = {}
    evidence = {}
    blender_ai_bridge.register()
    try:
        server.start()
        with tempfile.TemporaryDirectory(prefix="bab34-credential-") as temp, ThreadPoolExecutor(1) as client:
            credential_file = Path(temp) / "reader.json"
            receipt = server.grant_credential(credential_file, "reader")
            credential = json.loads(credential_file.read_text(encoding="utf-8"))
            proxy = mcp_server.Stdio(credential["instance_id"], client_key="fixture-bab34", credential=credential)

            def request(method, params):
                future = client.submit(proxy.forward, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                deadline = time.monotonic() + 20
                while not future.done() and time.monotonic() < deadline:
                    execution.pump_once()
                    time.sleep(.001)
                return future.result(timeout=1)

            def call(arguments):
                return request("tools/call", {"name": TOOL, "arguments": arguments})

            tools = request("tools/list", {})["tools"]
            spec = next(tool for tool in tools if tool["name"] == TOOL)
            results["discovered_read_only"] = spec["annotations"]["readOnlyHint"] is True and receipt["role"] == "reader"
            arguments = {"object_id": target.name, "resolution": SIZE}
            snapshots["object_before"] = snapshot(target)
            equal, eq_images = checked_artifacts(call({**arguments, "uv_set": "Equal"}))
            snapshots["after_equal"] = snapshot(target)
            unequal, images = checked_artifacts(call({**arguments, "uv_set": "Unequal"}))
            snapshots["after_unequal"] = snapshot(target)

            results["explicit_nonactive_layer"] = (equal["uv_layer"] == "Equal" and unequal["uv_layer"] == "Unequal"
                                                   and snapshots["object_before"]["active_uv"] == "Equal")
            results["read_unselected_target"] = (target.name not in snapshots["object_before"]["selected_objects"]
                                                  and snapshots["object_before"]["active_object"] == decoy.name)
            results["object_state_after_each_call"] = (snapshots["object_before"] == snapshots["after_equal"]
                                                      == snapshots["after_unequal"])
            results["two_world_areas"] = [face["world_area"] for face in unequal["faces"]] == [3.0, 3.0]
            results["one_shared_edge_island"] = all(
                len(d["islands"]) == 1 and d["islands"][0]["face_count"] == 2 and d["triangle_count"] == 2
                for d in (equal, unequal))
            results["uv_areas"] = ([f["uv_area"] for f in equal["faces"]] == [1/32, 1/32]
                                  and [f["uv_area"] for f in unequal["faces"]] == [1/32, 3/32])
            results["numeric_ratios"] = ([f["relative_area_stretch"] for f in equal["faces"]] == [1.0, 1.0]
                                         and [f["relative_area_stretch"] for f in unequal["faces"]] == [.5, 1.5])
            neutral = (232, 237, 241)
            pixels = {}
            for label, data, decoded in (("equal", equal, eq_images), ("unequal", unequal, images)):
                heat = decoded["relative_area_stretch"][1]
                lower_sample = .44 if label == "equal" else .28
                pixels[label] = [at_uv(data, heat, .5, .55), at_uv(data, heat, .5, lower_sample)]
            results["actual_heatmap_pixels"] = (pixels["equal"] == [neutral, neutral]
                                               and pixels["unequal"] == [(59, 130, 246), (249, 115, 22)])
            pixels["layout_unequal_tip"] = at_uv(unequal, images["uv_layout"][1], .5, .125)
            pixels["layout_equal_at_unequal_tip"] = at_uv(equal, eq_images["uv_layout"][1], .5, .125)
            results["actual_layout_pixels"] = (pixels["layout_unequal_tip"] == (230, 238, 251)
                                                and pixels["layout_equal_at_unequal_tip"] == (23, 28, 38))
            for role in images:
                results[f"{role}_png_changes_with_layer"] = images[role][0] != eq_images[role][0]

            missing = call({**arguments, "uv_set": "Missing"})
            error = missing["structuredContent"]["errors"][0]
            results["missing_layer_refuses"] = (missing["isError"] is True and error["code"] == "UV_UNAVAILABLE"
                                                 and error["details"]["available"] == ["Equal", "Unequal"])
            omitted = call(arguments)
            omitted_error = omitted["structuredContent"]["errors"][0]
            results["layer_argument_required"] = (omitted["isError"] is True and omitted_error["code"] == "INVALID_INPUT"
                                                   and omitted_error["details"].get("violations"))
            snapshots["after_invalid_layers"] = snapshot(target)
            results["error_preserves_object_state"] = snapshots["after_invalid_layers"] == snapshots["object_before"]

            overlap, overlap_images = checked_artifacts(
                call({"object_id": coincident.name, "resolution": SIZE, "uv_set": "Coincident"}))
            results["coincident_disconnected_faces_stay_separate"] = (
                [face["relative_area_stretch"] for face in overlap["faces"]] == [1.0, 1.0]
                and [face["world_area"] for face in overlap["faces"]] == [.5, 2.0]
                and [island["face_count"] for island in overlap["islands"]] == [1, 1])
            pixels["coincident_overlap"] = at_uv(overlap, overlap_images["relative_area_stretch"][1], .35, .35)
            results["coincident_uv_overlap_color"] = pixels["coincident_overlap"] == (214, 75, 190)

            # Only the fixture initiates Edit Mode. The MCP call must leave it in place.
            decoy.select_set(False)
            target.select_set(True)
            bpy.context.view_layer.objects.active = target
            bpy.ops.object.mode_set(mode="EDIT")
            snapshots["edit_before"] = snapshot(target)
            refused = call({**arguments, "uv_set": "Unequal"})
            snapshots["edit_after"] = snapshot(target)
            error = refused["structuredContent"]["errors"][0]
            results["edit_mode_refuses"] = (refused["isError"] is True and error["code"] == "CAPABILITY_UNAVAILABLE"
                                            and error["details"]["mode"] == "EDIT")
            results["edit_state_unchanged"] = (snapshots["edit_before"] == snapshots["edit_after"]
                                              and snapshots["edit_after"]["context_mode"] == "EDIT_MESH")
            bpy.ops.object.mode_set(mode="OBJECT")

            evidence = {"fixture": {"shared_uv_edge": [[.25, .5], [.75, .5]], "equal_heights": [.125, .125],
                                    "unequal_heights": [.125, .375], "object_scale": [2, 3, 1]},
                        "equal": equal, "unequal": unequal, "coincident": overlap, "sampled_pixels": pixels,
                        "before_and_after": snapshots}
            server.revoke_credential(receipt["principal_id"])
    finally:
        server.stop()
        blender_ai_bridge.unregister()

    results = {name: bool(result) for name, result in results.items()}
    summary = {"blender_version": bpy.app.version_string, "headless": bpy.app.background,
               "transport": "Stdio.forward -> loopback HTTP JSON-RPC tools/call -> registry",
               "checks": results, "passed": sum(results.values()), "total": len(results),
               "registered_addon_tools": len(tools)}
    assert all(results.values()), summary
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
        (output / "uv-layout.png").write_bytes(images["uv_layout"][0])
        (output / "uv-relative-area-stretch.png").write_bytes(images["relative_area_stretch"][0])
        (output / "acceptance.json").write_text(json.dumps({**summary, **evidence}, indent=2) + "\n",
                                                encoding="utf-8")
    print("UV_ARTIFACTS_OK", json.dumps(summary))


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    assert bpy.app.background and not bpy.data.filepath and len(args) <= 1
    run_fixture(Path(args[0]) if args else None)

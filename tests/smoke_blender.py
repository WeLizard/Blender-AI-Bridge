# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless smoke test: run with Blender 5.2 --background --python tests/smoke_blender.py."""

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


def http_json(method, path, payload=None, token=None, port=None):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        connection.request(
            method,
            path,
            body=body,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        data = response.read()
        return response.status, json.loads(data)
    finally:
        connection.close()


def rpc(method, params=None, request_id=1, port=None, token=None):
    status, response = http_json(
        "POST",
        "/rpc",
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        token=token,
        port=port,
    )
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {response}")
    if "error" in response:
        raise RuntimeError(response["error"])
    return response["result"]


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
            if not port:
                raise RuntimeError("Server did not start")
            results["health"] = http_json("GET", "/health", token=token, port=port)[1]
            tools = rpc("tools/list", port=port, token=token)
            results["tool_names"] = [tool["name"] for tool in tools["tools"]]

            code = (
                "import bpy\n"
                "bpy.ops.mesh.primitive_cube_add(size=1.0, location=(2, 0, 0))\n"
                "cube = bpy.context.active_object\n"
                "cube.name = 'BridgeSmokeCube'\n"
                "result = {'cube': cube.name, 'objects': len(bpy.context.scene.objects)}\n"
                "print('created', cube.name)\n"
            )
            results["execute"] = rpc(
                "tools/call",
                {"name": "execute_bpy_script", "arguments": {"code": code}},
                request_id=2,
                port=port,
                token=token,
            )
            results["overview"] = rpc(
                "tools/call", {"name": "scene_overview", "arguments": {}}, request_id=3, port=port, token=token
            )
            out = Path(tempfile.gettempdir()) / "blender_ai_bridge_smoke"
            out.mkdir(parents=True, exist_ok=True)
            glb = out / "smoke.glb"
            results["export"] = rpc(
                "tools/call",
                {
                    "name": "export_scene",
                    "arguments": {"format": "glb", "target_scope": "scene", "filepath": str(glb)},
                },
                request_id=4,
                port=port,
                token=token,
            )
            results["glb_exists"] = glb.is_file()
            results["blocked"] = rpc(
                "tools/call",
                {"name": "execute_bpy_script", "arguments": {"code": "import os"}},
                request_id=5,
                port=port,
                token=token,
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
        deadline = time.time() + 90
        while not results.get("done") and time.time() < deadline:
            execution.pump_once()
            time.sleep(0.01)
        thread.join(timeout=2)
        if failure:
            print("SMOKE_FAIL")
            print(failure["traceback"])
            return 1
        if not results.get("done"):
            print("SMOKE_FAIL: timeout")
            return 1
        print("SMOKE_RESULTS")
        print(json.dumps(results, ensure_ascii=False, indent=2))
        ok = (
            "execute_bpy_script" in results.get("tool_names", [])
            and results["execute"].get("isError") is False
            and results["execute"].get("structuredContent", {}).get("success") is True
            and results["glb_exists"]
            and results["blocked"].get("structuredContent", {}).get("success") is False
        )
        print("SMOKE_OK" if ok else "SMOKE_FAIL: assertions")
        return 0 if ok else 1
    finally:
        server.stop()
        blender_ai_bridge.unregister()


if __name__ == "__main__":
    sys.exit(main())

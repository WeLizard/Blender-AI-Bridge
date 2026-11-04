# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end connection-level scene pinning through the stdio proxy."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
BLENDER = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe")
HOLD = PROJECT / "tests" / "hold_blender.py"
SHIM = PROJECT / "addon" / "blender_ai_bridge" / "mcp_server.py"


def send(process, payload):
    process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
    process.stdin.flush()


def receive(process, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = process.stdout.readline()
        if line:
            return json.loads(line)
        time.sleep(0.01)
    raise TimeoutError("No MCP response")


def main():
    discovery = Path(tempfile.mkdtemp(prefix="bridge-pin-discovery-"))
    env = os.environ.copy()
    env["BLENDER_AI_BRIDGE_DISCOVERY_DIR"] = str(discovery)
    proxies = []
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--python", str(HOLD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
    )
    instance = None
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            line = blender.stdout.readline()
            if not line:
                continue
            if "BRIDGE_READY" in line:
                instance = line.strip().split()[1]
                break
        if not instance:
            raise RuntimeError("Blender bridge did not start")
        time.sleep(0.3)

        proxy = subprocess.Popen(
            [sys.executable, str(SHIM), "--instance", instance],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        proxies.append(proxy)
        checks = {}
        request_id = 0

        def start_proxy():
            process = subprocess.Popen(
                [sys.executable, str(SHIM), "--instance", instance],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )
            proxies.append(process)
            return process

        def call(name, arguments):
            nonlocal request_id
            request_id += 1
            send(proxy, {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
            return receive(proxy)

        try:
            setup = call(
                "execute_bpy_script",
                {
                    "code": (
                        "import bpy\n"
                        "scene = bpy.data.scenes.get('PinScene')\n"
                        "if scene is None:\n"
                        "    scene = bpy.data.scenes.new('PinScene')\n"
                        "if 'PinCube' not in scene.objects:\n"
                        "    mesh = bpy.data.meshes.new('PinCubeMesh')\n"
                        "    mesh.from_pydata([(-1,-1,0),(1,-1,0),(1,1,0),(-1,1,0)], [], [(0,1,2,3)])\n"
                        "    mesh.update()\n"
                        "    obj = bpy.data.objects.new('PinCube', mesh)\n"
                        "    scene.collection.objects.link(obj)\n"
                        "result = {'scene': bpy.context.scene.name, 'pin_scene': scene.name, 'pin_objects': len(scene.objects)}\n"
                    )
                },
            )
            setup_data = setup["result"]["structuredContent"]["result"]
            base_scene = setup_data["scene"]
            checks["setup"] = (
                setup["result"]["isError"] is False
                and setup_data["pin_scene"] == "PinScene"
                and setup_data["pin_objects"] == 1
                and base_scene != "PinScene"
            )

            unpinned = call("scene_overview", {})
            unpinned_data = unpinned["result"]["structuredContent"]
            checks["unpinned"] = not unpinned["result"]["isError"] and unpinned_data.get("scene") == base_scene

            pin = call("bridge_pin_scene", {"scene_name": "PinScene"})
            pin_data = pin["result"]["structuredContent"]
            checks["pin"] = pin["result"]["isError"] is False and pin_data.get("pinned_scene") == "PinScene"

            pinned = call("scene_overview", {})
            pinned_data = pinned["result"]["structuredContent"]
            checks["pinned_scene"] = (
                not pinned["result"]["isError"]
                and pinned_data.get("scene") == "PinScene"
                and pinned_data.get("object_count", 0) == 1
            )

            script = call("execute_bpy_script", {"code": "import bpy\nresult = {'scene': bpy.context.scene.name}\n"})
            checks["pinned_script"] = (
                not script["result"]["isError"]
                and script["result"]["structuredContent"]["result"]["scene"] == "PinScene"
            )

            proxy.terminate()
            try:
                proxy.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proxy.kill()
            proxy = start_proxy()
            persisted = call("scene_overview", {})
            checks["persisted_after_restart"] = (
                not persisted["result"]["isError"]
                and (persisted["result"]["structuredContent"] or {}).get("scene") == "PinScene"
            )

            call("bridge_pin_scene", {"scene_name": "NoSuchScene"})
            missing = call("scene_overview", {})
            missing_envelope = missing["result"].get("structuredContent") or {}
            checks["missing_scene"] = (
                missing["result"]["isError"] is True
                and (missing_envelope.get("errors") or [{}])[0].get("code") == "SCENE_NOT_FOUND"
            )

            release = call("bridge_release_scene", {})
            checks["release"] = release["result"]["isError"] is False and (release["result"]["structuredContent"] or {}).get("pinned_scene") == ""
            restored = call("scene_overview", {})
            checks["restored"] = (
                not restored["result"]["isError"]
                and (restored["result"]["structuredContent"] or {}).get("scene") == base_scene
            )

            send(proxy, {"jsonrpc": "2.0", "id": 99, "method": "tools/list", "params": {}})
            listed = receive(proxy)
            names = [tool["name"] for tool in listed["result"]["tools"]]
            checks["registered"] = "bridge_pin_scene" in names and "bridge_release_scene" in names
        finally:
            for process in proxies:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        print(json.dumps({"checks": checks}, indent=2))
        print("SCENE_PIN_OK" if all(checks.values()) else "SCENE_PIN_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        blender.terminate()
        try:
            blender.wait(timeout=10)
        except subprocess.TimeoutExpired:
            blender.kill()
            blender.wait(timeout=10)
        shutil.rmtree(discovery, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

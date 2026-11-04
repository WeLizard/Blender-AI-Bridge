# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end test: stdio MCP proxy against a headless Blender."""

from __future__ import annotations

import json
import subprocess
import sys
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
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1", "--python", str(HOLD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    instance = None
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            line = blender.stdout.readline()
            if not line:
                continue
            if "BRIDGE_READY" in line:
                parts = line.strip().split()
                instance = parts[1]
                print("Blender bridge:", instance, "port", parts[2])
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
        )
        try:
            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "e2e", "version": "1"},
                    },
                },
            )
            init = receive(proxy)
            assert init["result"]["serverInfo"]["name"] == "blender-ai-bridge", init
            send(proxy, {"jsonrpc": "2.0", "method": "notifications/initialized"})

            send(proxy, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            listed = receive(proxy)
            names = [tool["name"] for tool in listed["result"]["tools"]]
            assert "execute_bpy_script" in names and "scene_overview" in names, names
            print("Tools:", len(names))

            sys.path.insert(0, str(PROJECT / "addon" / "blender_ai_bridge"))
            import mcp_server
            direct = mcp_server.Stdio(instance)
            listed_again = direct.forward({"jsonrpc": "2.0", "id": 101, "method": "tools/list", "params": {}})
            assert any(tool["name"] == "scene_overview" for tool in listed_again["tools"])
            direct.record = dict(direct.record, port=1, token="stale")
            recovered = direct.forward({"jsonrpc": "2.0", "id": 102, "method": "tools/list", "params": {}})
            assert any(tool["name"] == "scene_overview" for tool in recovered["tools"])
            print("Proxy rediscovery: ok")

            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "execute_bpy_script",
                        "arguments": {
                            "code": (
                                "import bpy\n"
                                "bpy.ops.mesh.primitive_uv_sphere_add(radius=0.25, location=(0, 0, 0.25))\n"
                                "result = {'name': bpy.context.active_object.name}\n"
                                "print('mcp e2e ok')\n"
                            )
                        },
                    },
                },
            )
            called = receive(proxy)
            structured = called["result"]["structuredContent"]
            assert called["result"]["isError"] is False, called
            assert structured["success"] is True, structured
            assert structured["result"]["name"].startswith("Sphere"), structured
            print("Call:", structured["result"])

            cyrillic = "Нейри · Риг · кандидат"
            send(
                proxy,
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "execute_bpy_script",
                        "arguments": {
                            "code": (
                                "import bpy\n"
                                "obj = bpy.data.objects.new(" + repr(cyrillic) + ", None)\n"
                                "bpy.context.scene.collection.objects.link(obj)\n"
                                "result = {'name': obj.name}\n"
                            )
                        },
                    },
                },
            )
            created = receive(proxy)
            assert created["result"]["structuredContent"]["success"] is True, created
            assert created["result"]["structuredContent"]["result"]["name"] == cyrillic, created
            send(proxy, {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "scene_overview", "arguments": {}}})
            overview = receive(proxy)
            names = [root["name"] for root in overview["result"]["structuredContent"]["roots"]]
            assert cyrillic in names, names

            send(proxy, {"jsonrpc": "2.0", "id": 4, "method": "ping", "params": {}})
            ping = receive(proxy)
            assert ping["result"] == {}, ping
        finally:
            proxy.terminate()
            try:
                proxy.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proxy.kill()

        modern = subprocess.Popen(
            [sys.executable, str(SHIM), "--instance", instance],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        try:
            meta = {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "e2e-modern", "version": "1"},
            }
            send(
                modern,
                {"jsonrpc": "2.0", "id": 20, "method": "server/discover", "params": {"_meta": meta}},
            )
            discovered = receive(modern)["result"]
            assert discovered["resultType"] == "complete", discovered
            assert "2026-07-28" in discovered["supportedVersions"], discovered
            assert "2025-03-26" in discovered["supportedVersions"], discovered
            assert "tools" in discovered["capabilities"], discovered
            assert discovered["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "blender-ai-bridge", discovered

            send(
                modern,
                {"jsonrpc": "2.0", "id": 21, "method": "tools/list", "params": {"_meta": meta}},
            )
            modern_list = receive(modern)["result"]
            assert modern_list["resultType"] == "complete", modern_list
            assert modern_list["ttlMs"] > 0 and modern_list["cacheScope"] == "private", modern_list
            assert any(tool["name"] == "scene_overview" for tool in modern_list["tools"]), modern_list

            send(
                modern,
                {
                    "jsonrpc": "2.0",
                    "id": 22,
                    "method": "tools/call",
                    "params": {"name": "scene_overview", "arguments": {}, "_meta": meta},
                },
            )
            modern_call = receive(modern)["result"]
            assert modern_call["resultType"] == "complete", modern_call
            assert modern_call["structuredContent"]["roots"], modern_call

            bad_meta = dict(meta)
            bad_meta["io.modelcontextprotocol/protocolVersion"] = "1999-01-01"
            send(
                modern,
                {"jsonrpc": "2.0", "id": 23, "method": "tools/list", "params": {"_meta": bad_meta}},
            )
            unsupported = receive(modern)
            assert unsupported["error"]["code"] == -32022, unsupported
            assert "2026-07-28" in unsupported["error"]["data"]["supported"], unsupported
            print("Modern MCP 2026-07-28: ok")
        finally:
            modern.terminate()
            try:
                modern.wait(timeout=5)
            except subprocess.TimeoutExpired:
                modern.kill()
        print("E2E_OK")
        return 0
    finally:
        blender.terminate()
        try:
            blender.wait(timeout=10)
        except subprocess.TimeoutExpired:
            blender.kill()
        if instance:
            record = Path.home() / ".blender-ai-bridge" / f"{blender.pid}.json"
            record.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())

"""Five real stdio clients against an isolated, factory-only packaged Blender host.

Build the ZIP first. No owner preferences/discovery/scenes are read or changed.
"""
from pathlib import Path
import argparse
import concurrent.futures
import json
import http.client
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
BLENDER = Path(os.environ.get("BLENDER_EXECUTABLE", r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"))


def host():
    import bpy
    root = Path(os.environ["S1_TEST_ROOT"])
    sys.path.insert(0, str(root / "installed"))
    import blender_ai_bridge
    from blender_ai_bridge import execution, server
    from blender_ai_bridge.tools import call_tool
    from blender_ai_bridge.tools.render import _scene_revision
    for i in range(5):
        bpy.data.scenes.new("ClientScene" + str(i))
    mesh = bpy.data.meshes.new("LargeCoordinateFixture")
    mesh.from_pydata([(0, 0, 1e8)], [], [])
    obj = bpy.data.objects.new("LargeCoordinateFixture", mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.scale.z = 1.6e-10
    measured = call_tool("execute_bpy_script", {"code": "import bpy\nresult = bpy.data.objects['LargeCoordinateFixture'].data.vertices[0].co.z", "read_only": True})
    assert not measured.get("isError") and measured.get("structuredContent", {}).get("success"), measured
    assert measured["structuredContent"]["result"] == 1e8, measured
    first = _scene_revision()
    assert not call_tool("list_scenes", {}).get("isError")
    mesh.vertices[0].co.z = 100000008.
    assert _scene_revision() != first
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(mesh)
    blender_ai_bridge.register()
    server.start()
    try:
        (root / "ready.json").write_text(json.dumps({"instance_id": server.STATE["instance_id"], "backend_tools": len(server.registry.TOOLS), "large_coordinate": True}))
        while not (root / "stop").exists():
            execution.pump_once()
            time.sleep(.005)
    finally:
        blender_ai_bridge.unregister()


class Client:
    def __init__(self, shim, instance, key, env):
        args = [sys.executable, str(shim)]
        if instance is not None: args += ["--instance", instance]
        if key is not None: args += ["--client-key", key]
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf8", env=env,
            creationflags=0x08000000 if os.name == "nt" else 0)
        self.messages = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.request_id = 0
        self.rpc("initialize", {"clientInfo": {"name": "SameAgent", "version": "1"}})
    def _read(self):
        for line in self.process.stdout:
            self.messages.put(json.loads(line))
    def rpc(self, method, params):
        self.request_id += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.request_id, "method": method, "params": params}) + "\n")
        self.process.stdin.flush()
        while True:
            message = self.messages.get(timeout=40)
            if message.get("id") != self.request_id: continue
            assert "error" not in message, message
            return message["result"]
    def call(self, name, arguments=None, operation_key=None, allow_error=False):
        params = {"name": name, "arguments": arguments or {}}
        if operation_key: params["_meta"] = {"blender_ai_bridge/operation_key": operation_key}
        result = self.rpc("tools/call", params)
        assert allow_error or not result.get("isError"), result
        body = result.get("structuredContent") or {}
        return body.get("data", body)
    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try: self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate(); self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        for pipe in (self.process.stdout, self.process.stderr): pipe.close()


def main():
    root = PROJECT / ".studio-cache" / ("s1-five-clients-" + uuid.uuid4().hex)
    root.mkdir(parents=True)
    for directory in ("config", "discovery", "installed", "scripts", "datafiles"):
        (root / directory).mkdir()
    archive = PROJECT / "dist/blender_ai_bridge-0.4.83.zip"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(root / "installed/blender_ai_bridge")
    env = dict(os.environ, TEMP=r"F:\Temp", TMP=r"F:\Temp", PYTHONDONTWRITEBYTECODE="1",
        BLENDER_USER_CONFIG=str(root/"config"), BLENDER_USER_SCRIPTS=str(root/"scripts"),
        BLENDER_USER_DATAFILES=str(root/"datafiles"), BLENDER_AI_BRIDGE_DISCOVERY_DIR=str(root/"discovery"),
        BLENDER_AI_BRIDGE_OPERATIONS_LOG=str(root/"operations.jsonl"), S1_TEST_ROOT=str(root))
    env.pop("BLENDER_AI_BRIDGE_CLIENT_KEY", None)
    clients = []
    command = [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1", "--python", str(Path(__file__).resolve()), "--", "--host"]
    assert all(flag in command for flag in ("--background", "--factory-startup", "--disable-autoexec", "--python-exit-code"))
    checks = {}
    with (root / "host.log").open("w", encoding="utf8") as log:
        blender = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=env,
            creationflags=0x08000000 if os.name == "nt" else 0)
        try:
            deadline = time.monotonic() + 40
            while not (root/"ready.json").exists() and time.monotonic() < deadline:
                if blender.poll() is not None: raise RuntimeError((root/"host.log").read_text())
                time.sleep(.05)
            ready = json.loads((root/"ready.json").read_text())
            shim = root / "installed/blender_ai_bridge/mcp_server.py"
            for i in range(5): clients.append(Client(shim, ready["instance_id"], "client-"+str(i), env))
            for i, client in enumerate(clients):
                assert client.call("bridge_pin_scene", {"scene_name": "ClientScene"+str(i)})["persisted"]
                client.call("set_operation_lease", {"lease_id": "same-lease", "label": "Lease"+str(i)})
            rows = clients[0].call("bridge_clients")["clients"]
            checks["five_declared_pins_immediate"] = all(any(row["client_key"] == "client-"+str(i) and row["pinned_scene"] == "ClientScene"+str(i) for row in rows) for i in range(5))
            code = "import bpy\nbpy.context.scene['s1_counter'] = bpy.context.scene.get('s1_counter', 0) + 1\nresult = {'scene': bpy.context.scene.name, 'counter': bpy.context.scene['s1_counter']}"
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(lambda client: client.call("execute_bpy_script", {"code": code}, operation_key="same-key"), clients))
            checks["five_same_key_independent_mutations"] = all(r["result"] == {"scene": "ClientScene"+str(i), "counter": 1} for i, r in enumerate(results))
            replay = clients[0].call("execute_bpy_script", {"code": code}, operation_key="same-key")
            checks["same_client_replays"] = replay["result"]["counter"] == 1
            conflict = clients[0].call("execute_bpy_script", {"code": code+"\nresult = 99"}, operation_key="same-key", allow_error=True)
            checks["changed_payload_conflicts"] = conflict.get("error") == "operation_key_conflict"
            history = clients[0].call("list_operations", {"limit": 200})["operations"]
            checks["five_actor_leases_in_history"] = all(any(row.get("client_key") == "client-"+str(i) and row.get("lease_label") == "Lease"+str(i) and row.get("agent_label") == "SameAgent/1" for row in history) for i in range(5))
            old_rows = list(history)
            clients[0].close()
            clients[0] = Client(shim, None, "client-0", env)
            clients[0].rpc("initialize", {"clientInfo": {"name": "Renamed", "version": "2"}})
            checks["restart_own_pin"] = clients[0].call("list_scenes")["active_scene"] == "ClientScene0"
            checks["restart_replays_old_actor_outcome"] = clients[0].call("execute_bpy_script", {"code": code}, operation_key="same-key")["result"]["counter"] == 1
            fresh = Client(shim, ready["instance_id"], None, env); clients.append(fresh)
            checks["random_does_not_inherit"] = fresh.call("list_scenes")["active_scene"] == "Scene"
            clients[0].call("bridge_release_scene")
            checks["release_only_own_pin"] = all(clients[i].call("list_scenes")["active_scene"] == "ClientScene"+str(i) for i in range(1,5))
            new_rows = clients[1].call("list_operations", {"limit": 200})["operations"]
            checks["history_not_relabelled"] = all(row in new_rows for row in old_rows)
            summary = clients[1].call("operation_history_summary", {})
            checks["same_lease_grouped_by_client"] = all(summary["by_client_lease"]["client-"+str(i)]["same-lease"] >= 1 for i in range(5))
            checks["strict_clients_schema"] = bool(clients[1].rpc("tools/call", {"name": "bridge_clients", "arguments": {"extra": True}}).get("isError"))
            record = json.loads(next((root/"discovery").glob("*.json")).read_text())
            def anonymous_call(name, arguments):
                connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=10)
                try:
                    connection.request("POST", "/rpc", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}), {"Authorization": "Bearer " + record["token"], "Content-Type": "application/json"})
                    return json.loads(connection.getresponse().read())["result"]
                finally: connection.close()
            anonymous_call("set_operation_lease", {"lease_id": "anonymous-lease", "label": "Legacy"})
            raw = anonymous_call("execute_bpy_script", {"code": "result = 7", "read_only": True})
            anonymous_rows = clients[1].call("list_operations", {"limit": 200})["operations"]
            checks["legacy_http_anonymous_independent"] = raw["structuredContent"]["success"] and any(row.get("client_key") == "" and row.get("lease_id") == "anonymous-lease" for row in anonymous_rows)
            checks["identified_lease_not_inherited"] = clients[1].call("operation_history_summary")["active_lease"]["label"] == "Lease1"
            checks["large_coordinate_revision"] = ready["large_coordinate"]
            checks["visible_tools"] = len(clients[1].rpc("tools/list", {})["tools"]) == ready["backend_tools"] + 6
            print("S1_CLIENTS_RESULT " + json.dumps({"checks": checks, "backend_tools": ready["backend_tools"], "visible_tools": ready["backend_tools"]+6}, sort_keys=True))
            assert all(checks.values()), checks
        finally:
            for client in clients: client.close()
            (root/"stop").touch()
            try: blender.wait(timeout=10)
            except subprocess.TimeoutExpired:
                blender.terminate(); blender.wait(timeout=5)
    # Artifacts contain only owned factory data. Keep bounded evidence, remove secrets.
    for path in (root/"discovery").glob("*.json"): path.unlink()
    shutil.rmtree(root/"installed")
    print("S1_CLIENTS_OK", str(root))

if __name__ == "__main__":
    host() if "--host" in sys.argv else main()

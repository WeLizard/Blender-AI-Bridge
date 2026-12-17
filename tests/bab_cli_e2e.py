# SPDX-License-Identifier: GPL-3.0-or-later
"""bab CLI against an isolated background Blender: every command is its own process.

Starts tests/hold_blender.py in a factory-startup background Blender with private
discovery, slot, candidate, operations-log and temp folders, then checks instances,
tools/find/help, a read call, a refused unleased write, a leased write across
separate processes, the scene pin, lease release, and the MCP proxy beside the CLI.
Never touches the owner's running Blender: its discovery folder is not read.
"""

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
BLENDER = Path(os.environ.get("BLENDER_EXE") or r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe")
HOLD = PROJECT / "tests" / "hold_blender.py"
CLI = PROJECT / "addon" / "blender_ai_bridge" / "bab_cli.py"
SHIM = PROJECT / "addon" / "blender_ai_bridge" / "mcp_server.py"
TEMP_ROOT = os.environ.get("BLENDER_AI_BRIDGE_TEST_TEMP") or ("F:\\Temp" if Path("F:\\Temp").is_dir() else None)


def main():
    root = Path(tempfile.mkdtemp(prefix="bab-e2e-", dir=TEMP_ROOT))
    env = {key: value for key, value in os.environ.items() if not key.startswith("BLENDER_AI_BRIDGE_")}
    for name, folder in (("DISCOVERY_DIR", "discovery"), ("SLOT_ROOT", "slots"), ("CANDIDATE_ROOT", "candidates")):
        (root / folder).mkdir()
        env["BLENDER_AI_BRIDGE_" + name] = str(root / folder)
    env["BLENDER_AI_BRIDGE_OPERATIONS_LOG"] = str(root / "operations.jsonl")
    (root / "tmp").mkdir()
    env["TEMP"] = env["TMP"] = str(root / "tmp")
    env["PYTHONIOENCODING"] = "utf-8"
    checks, details = {}, {}
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1", "--python", str(HOLD)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)

    def bab(*args, key="bab-e2e", stdin=None):
        started = time.monotonic()
        process = subprocess.run([sys.executable, str(CLI), *args], input=stdin, capture_output=True, text=True,
                                 encoding="utf-8", env={**env, "BLENDER_AI_BRIDGE_CLIENT_KEY": key}, timeout=300)
        try:
            payload = json.loads(process.stdout) if process.stdout.strip() else None
        except ValueError:
            payload = process.stdout
        details.setdefault("seconds", []).append(round(time.monotonic() - started, 2))
        return process.returncode, payload, process.stderr.strip()

    try:
        instance = None
        deadline = time.time() + 120
        while time.time() < deadline:
            line = blender.stdout.readline()
            if "BRIDGE_READY" in line:
                instance = line.split()[1]
                break
            if not line and blender.poll() is not None:
                break
        if not instance:
            raise RuntimeError("Blender bridge did not start")

        code, listed, _ = bab("instances")
        checks["instances"] = code == 0 and [row["instance_id"] for row in listed["instances"]] == [instance]
        details["blender_version"] = listed["instances"][0].get("blender_version") if checks["instances"] else None

        code, tools, _ = bab("tools")
        checks["tools"] = code == 0 and tools["count"] > 50 and "execute_bpy_script" in tools["tools"]
        details["tool_count"] = tools.get("count") if isinstance(tools, dict) else None
        code, found, _ = bab("find", "lease")
        checks["find"] = code == 0 and "write_lease_acquire" in [row["name"] for row in found["results"]]
        code, brief, _ = bab("help", "execute_bpy_script", "--brief")
        checks["help_brief"] = code == 0 and {"code", "read_only"} <= set(brief["optional"]) and "inputSchema" not in brief
        code, full, _ = bab("help", "scene_overview")
        checks["help_full"] = code == 0 and isinstance(full.get("inputSchema"), dict)

        code, overview, _ = bab("call", "scene_overview")
        base_scene = (overview or {}).get("result", {}).get("scene")
        checks["read_call"] = code == 0 and overview["isError"] is False and bool(base_scene)
        read_script = {"code": "import bpy\nresult = {'scene': bpy.context.scene.name, 'objects': sorted(o.name for o in bpy.data.objects)}\n", "read_only": True}
        code, read, _ = bab("call", "execute_bpy_script", "--args-file", "-", stdin=json.dumps(read_script))
        checks["read_script_without_lease"] = code == 0 and read["result"]["result"]["scene"] == base_scene

        write = {"code": "import bpy\nscene = bpy.data.scenes.get('BabScene') or bpy.data.scenes.new('BabScene')\n"
                         "mesh = bpy.data.meshes.new('BabMesh')\nobj = bpy.data.objects.new('BabObject', mesh)\n"
                         "scene.collection.objects.link(obj)\nresult = {'created': obj.name}\n"}
        code, _, error = bab("call", "execute_bpy_script", json.dumps(write))
        checks["write_without_lease_refused"] = code == 4 and "LEASE_REQUIRED" in error and "bab lease acquire" in error

        code, acquired, error = bab("lease", "acquire", "--ttl", "120")
        checks["lease_acquire"] = code == 0 and acquired["lease_held_locally"] is True
        details["acquire"] = error or None
        state_text = "".join(path.read_text(encoding="utf-8") for path in (root / "discovery" / "cli").glob("*.json"))
        checks["lease_secret_not_printed"] = checks["lease_acquire"] and "lease_token" in state_text and "lease_token" not in json.dumps(acquired)

        code, written, error = bab("call", "execute_bpy_script", json.dumps(write))
        checks["leased_write_new_process"] = code == 0 and written["result"]["result"]["created"] == "BabObject"
        details["write"] = error or None
        code, other, _ = bab("call", "execute_bpy_script", json.dumps(write), key="bab-e2e-other")
        checks["other_key_has_no_lease"] = code == 4
        code, status, _ = bab("lease", "status")
        checks["lease_status"] = code == 0 and status["lease_held_locally"] is True

        code, pinned, _ = bab("pin", "BabScene")
        checks["pin"] = code == 0 and pinned["persisted"] is True
        code, overview, _ = bab("call", "scene_overview")
        checks["pin_survives_process"] = code == 0 and overview["result"].get("scene") == "BabScene"
        code, read, _ = bab("call", "execute_bpy_script", json.dumps(read_script))
        checks["pinned_read_sees_object"] = code == 0 and "BabObject" in read["result"]["result"]["objects"] and read["result"]["result"]["scene"] == "BabScene"
        code, session, _ = bab("session")
        checks["session"] = code == 0 and session["pinned_scene"] == "BabScene" and session["lease_held_locally"] is True
        code, _, _ = bab("unpin")
        code2, overview, _ = bab("call", "scene_overview")
        checks["unpin"] = code == 0 and code2 == 0 and overview["result"].get("scene") == base_scene

        batch = "\n".join(json.dumps(item) for item in (
            {"tool": "scene_overview"},
            {"tool": "execute_bpy_script", "arguments": {"code": "import bpy\nresult = len(bpy.data.objects)\n", "read_only": True}},
        ))
        process = subprocess.run([sys.executable, str(CLI), "batch"], input=batch, capture_output=True, text=True, encoding="utf-8",
                                 env={**env, "BLENDER_AI_BRIDGE_CLIENT_KEY": "bab-e2e"}, timeout=300)
        rows = [json.loads(line) for line in process.stdout.splitlines() if line.strip()]
        checks["batch"] = process.returncode == 0 and len(rows) == 2 and not any(row["isError"] for row in rows)

        code, released, _ = bab("lease", "release")
        checks["lease_release"] = code == 0 and released["lease_held_locally"] is False
        code, _, _ = bab("call", "execute_bpy_script", json.dumps(write))
        checks["write_refused_after_release"] = code == 4

        proxy = subprocess.run([sys.executable, str(SHIM)], input="\n".join(json.dumps(item) for item in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "e2e"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "scene_overview", "arguments": {}}},
        )) + "\n", capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        replies = {item.get("id"): item for item in map(json.loads, proxy.stdout.splitlines())}
        checks["mcp_proxy_beside_cli"] = (
            len(replies[2]["result"]["tools"]) == tools.get("count")
            and replies[3]["result"]["isError"] is False
        )
    finally:
        blender.terminate()
        try:
            blender.wait(timeout=15)
        except subprocess.TimeoutExpired:
            blender.kill()
            blender.wait(timeout=15)
        shutil.rmtree(root, ignore_errors=True)
    details["seconds"] = {"max": max(details.get("seconds") or [0]), "calls": len(details.get("seconds") or [])}
    print(json.dumps({"checks": checks, "details": details}, indent=2))
    ok = bool(checks) and all(checks.values())
    print("BAB_CLI_E2E_OK" if ok else "BAB_CLI_E2E_FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

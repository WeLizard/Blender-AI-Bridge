# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end deferred recent-project open against a headless bridge."""

from __future__ import annotations

import http.client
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
HOLD = PROJECT / "tests" / "project_hold.py"


def request(record, method, path, payload=None, timeout=60):
    connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=timeout)
    try:
        connection.request(
            method,
            path,
            body=json.dumps(payload) if payload is not None else None,
            headers={
                "Authorization": "Bearer " + record["token"],
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def call(record, name, arguments, timeout=60):
    status, response = request(
        record,
        "POST",
        "/rpc",
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        timeout=timeout,
    )
    if status != 200:
        raise RuntimeError(f"HTTP {status} for {name}")
    return response["result"]


def record_for(pid):
    path = Path.home() / ".blender-ai-bridge" / f"{pid}.json"
    deadline = time.time() + 30
    while time.time() < deadline:
        if path.is_file():
            try:
                return path, json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        time.sleep(0.05)
    raise TimeoutError("discovery record was not written")


def wait_health(record, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, health = request(record, "GET", "/health", timeout=2)
            if status == 200 and health.get("instance_id") == record.get("instance_id"):
                return health
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(0.1)
    raise TimeoutError("bridge health did not come up")


def main():
    config_dir = Path(tempfile.mkdtemp(prefix="bridge-config-"))
    operations_log = Path(tempfile.mkdtemp(prefix="bridge-ops-")) / "operations.jsonl"
    env = dict(os.environ)
    env["BLENDER_USER_CONFIG"] = str(config_dir)
    env["BLENDER_AI_BRIDGE_OPERATIONS_LOG"] = str(operations_log)
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--python", str(HOLD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
    )
    record_path = None
    workspace = None
    checks = {}
    try:
        ready = None
        deadline = time.time() + 60
        while time.time() < deadline:
            line = blender.stdout.readline()
            if not line:
                if blender.poll() is not None:
                    raise RuntimeError("Blender exited before READY")
                continue
            if "PROJECT_READY" in line:
                ready = json.loads(line.split(" ", 1)[1])
                break
        if ready is None:
            raise RuntimeError("Blender bridge did not start")
        workspace = Path(ready["workspace"])
        checks["setup"] = (
            ready.get("marker") is True
            and Path(ready.get("filepath") or "").resolve() == Path(ready["current"]).resolve()
        )
        print("PROJECT_READY", ready["port"], Path(ready["source"]).name, Path(ready["current"]).name)

        record_path, record = record_for(blender.pid)
        wait_health(record)

        listed = call(record, "list_recent_projects", {"limit": 20})
        data = listed.get("structuredContent", {}).get("data") or {}
        projects = data.get("projects") or []
        by_path = {str(Path(item.get("path") or "").resolve()): item for item in projects}
        source = str(Path(ready["source"]).resolve())
        current = str(Path(ready["current"]).resolve())
        checks["listing"] = (
            not listed.get("isError")
            and source in by_path
            and current in by_path
            and by_path[current].get("is_current") is True
            and by_path[current].get("current_dirty") is False
        )

        opened = call(
            record,
            "open_recent_project",
            {"project": ready["source"], "unsaved": "refuse", "confirm": True},
        )
        envelope = opened.get("structuredContent") or {}
        open_data = envelope.get("data") or {}
        checks["scheduled"] = (
            not opened.get("isError")
            and envelope.get("status") == "partial"
            and open_data.get("open_scheduled") is True
            and open_data.get("scene_state_changed") is True
            and open_data.get("bridge_restart_expected") is False
            and Path(open_data.get("target") or "").resolve() == Path(ready["source"]).resolve()
        )
        print("PROJECT_SCHEDULED", envelope.get("status"), Path(open_data.get("target") or "").name)

        restored = None
        deadline = time.time() + 30
        last_error = None
        while time.time() < deadline:
            try:
                result = call(
                    record,
                    "execute_bpy_script",
                    {
                        "code": (
                            "import bpy\n"
                            "result = {\n"
                            "  'recent': 'RecentMarker' in bpy.data.objects,\n"
                            "  'current': 'CurrentMarker' in bpy.data.objects,\n"
                            "  'filepath': bpy.data.filepath or None,\n"
                            "  'dirty': bool(bpy.data.is_dirty),\n"
                            "  'objects': len(bpy.context.scene.objects),\n"
                            "}\n"
                        ),
                        "read_only": True,
                    },
                    timeout=10,
                )
                script = (result.get("structuredContent") or {}).get("result") or {}
                if script.get("recent") is True:
                    restored = script
                    break
            except (OSError, http.client.HTTPException, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.25)
        checks["bridge_survived"] = restored is not None
        if restored is None:
            print("PROJECT_FAILED", last_error or "marker did not appear")
        else:
            checks["target_open"] = (
                Path(restored.get("filepath") or "").resolve() == Path(ready["source"]).resolve()
                and restored.get("current") is False
                and restored.get("dirty") is False
                and restored.get("objects", 0) >= 1
            )
            health = wait_health(record, timeout=5)
            checks["same_instance"] = health.get("instance_id") == ready["instance_id"]
            print("PROJECT_VERIFIED", json.dumps(restored, ensure_ascii=False))

        print(json.dumps({"checks": checks}, indent=2))
        print("PROJECT_OPEN_E2E_OK" if all(checks.values()) else "PROJECT_OPEN_E2E_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        try:
            blender.terminate()
            blender.wait(timeout=10)
        except subprocess.TimeoutExpired:
            blender.kill()
            blender.wait(timeout=10)
        if record_path is not None:
            try:
                record_path.unlink()
            except OSError:
                pass
        if workspace is not None:
            shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(config_dir, ignore_errors=True)
        shutil.rmtree(operations_log.parent, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

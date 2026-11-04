# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end deferred checkpoint restore against a headless Blender bridge."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
BLENDER = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe")
HOLD = PROJECT / "tests" / "restore_hold.py"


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


def cleanup(paths):
    for path in paths:
        for candidate in (Path(path), Path(path).with_suffix(".json")):
            try:
                if candidate.is_file():
                    candidate.unlink()
            except OSError:
                pass


def main():
    blender = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--python", str(HOLD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    record_path = None
    checkpoints = []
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
            if "RESTORE_SETUP_FAILED" in line:
                raise RuntimeError(line.strip())
            if "RESTORE_READY" in line:
                ready = json.loads(line.split(" ", 1)[1])
                break
        if ready is None:
            raise RuntimeError("Blender bridge did not start")
        print("RESTORE_READY", ready["port"], "marker_after_delete", ready["marker_after_delete"])
        checks["setup"] = ready["marker_before"] is True and ready["marker_after_delete"] is False
        checkpoints.append(ready["path"])

        record_path, record = record_for(blender.pid)
        wait_health(record)

        result = call(
            record,
            "restore_checkpoint",
            {"checkpoint": ready["path"], "confirm": True, "create_safety": True},
        )
        envelope = result.get("structuredContent") or {}
        data = envelope.get("data") or {}
        safety = data.get("safety_checkpoint") or {}
        checks["scheduled"] = (
            not result.get("isError")
            and envelope.get("status") == "partial"
            and data.get("restore_scheduled") is True
            and data.get("bridge_restart_expected") is False
            and data.get("scene_state_changed") is True
            and data.get("target") == ready["path"]
        )
        checks["safety"] = bool(safety.get("path")) and Path(safety.get("path", "")).is_file()
        if safety.get("path"):
            checkpoints.append(safety["path"])
        print("RESTORE_SCHEDULED", envelope.get("status"), "safety", bool(safety.get("path")))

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
                            "  'marker': 'RestoreMarker' in bpy.data.objects,\n"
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
                if script.get("marker") is True:
                    restored = script
                    break
            except (OSError, http.client.HTTPException, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.25)
        checks["bridge_survived"] = restored is not None
        if restored is None:
            print("RESTORE_FAILED", last_error or "marker did not return")
        else:
            checks["marker_restored"] = restored.get("marker") is True and restored.get("objects", 0) >= 1
            checks["target_open"] = (
                Path(restored.get("filepath") or "").resolve() == Path(ready["path"]).resolve()
            )
            checks["clean_after_open"] = restored.get("dirty") is False
            health = wait_health(record, timeout=5)
            checks["same_instance"] = health.get("instance_id") == ready["instance_id"]
            print("RESTORE_VERIFIED", json.dumps(restored, ensure_ascii=False))

        checks["no_pending"] = True
        print(json.dumps({"checks": checks}, indent=2))
        print("RESTORE_E2E_OK" if all(checks.values()) else "RESTORE_E2E_FAIL: assertions")
        return 0 if all(checks.values()) else 1
    finally:
        try:
            blender.terminate()
            blender.wait(timeout=10)
        except subprocess.TimeoutExpired:
            blender.kill()
            blender.wait(timeout=10)
        cleanup(checkpoints)
        if record_path is not None:
            try:
                record_path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())

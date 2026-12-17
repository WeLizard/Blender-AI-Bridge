# SPDX-License-Identifier: GPL-3.0-or-later
"""bab CLI against a fake bridge: every command is a separate process, as agents use it."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
CLI = PROJECT / "addon" / "blender_ai_bridge" / "bab_cli.py"
TEMP_ROOT = os.environ.get("BLENDER_AI_BRIDGE_TEST_TEMP") or ("F:\\Temp" if Path("F:\\Temp").is_dir() else None)

TOOLS = [
    {"name": "scene_overview", "description": "Read the scene. Lists objects.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "fake_write", "description": "Create one mesh object in the scene.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "size": {"type": "number"}},
                     "required": ["name"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False}},
    {"name": "observe_write_context", "description": "Lease target.", "inputSchema": {"type": "object", "properties": {"scene_id": {"type": "string"}}}},
    {"name": "write_lease_acquire", "description": "Lease.", "inputSchema": {"type": "object", "properties": {"scene_id": {"type": "string"}, "expected_revision": {"type": "string"}, "ttl_seconds": {"type": "number"}}, "required": ["scene_id", "expected_revision"]}},
    {"name": "write_lease_release", "description": "Lease.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "write_lease_status", "description": "Lease.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "broken_tool", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "snapshot", "description": "Returns an image.", "inputSchema": {"type": "object", "properties": {}}},
]
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


class FakeBridge:
    """Health, tools/list and a single exclusive lease with a private token, like the add-on."""

    def __init__(self, instance_id="inst-a"):
        self.instance_id = instance_id
        self.lease = None
        self.calls = []
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _json(self, payload, status=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer token":
                    return self._json({"error": "unauthorized"}, 401)
                if self.path == "/health":
                    return self._json({"instance_id": bridge.instance_id, "scene_name": "Scene", "blender_version": "5.2.0", "tools": len(TOOLS)})
                return self._json({"error": "not found"}, 404)

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                self._json(bridge.rpc(request))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def rpc(self, request):
        rid = request.get("id")
        params = request.get("params") or {}
        meta = params.get("_meta") or {}
        if request.get("method") == "bridge/client_update":
            return {"jsonrpc": "2.0", "id": rid, "result": {"observed": True}}
        if request.get("method") == "tools/list":
            return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        self.calls.append({"name": name, "arguments": arguments, "meta": meta})
        context = meta.get("blender_ai_bridge/write_context") or {}
        holds = bool(self.lease and context.get("lease_token") == self.lease["lease_token"])

        def ok(data, private=None):
            response = {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data, "isError": False}}
            if private:
                response["_bridge_private"] = private
            return response

        if name == "observe_write_context":
            return ok({"data": {"scene_id": "scene-1", "revision": "rev-1"}})
        if name == "write_lease_acquire":
            if self.lease:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "LEASE_HELD"}}
            self.lease = {"lease_id": secrets.token_hex(4), "lease_token": secrets.token_hex(8), "host_epoch": "epoch-1"}
            return ok({"data": {"lease_id": self.lease["lease_id"]}}, {"write_context": dict(self.lease)})
        if name == "write_lease_release":
            if not holds:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "LEASE_INVALID"}}
            self.lease = None
            return ok({"data": {"released": True}})
        if name == "write_lease_status":
            return ok({"data": {"state": "held" if self.lease else "free"}})
        if name == "fake_write":
            if not holds:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "LEASE_REQUIRED"}}
            return ok({"data": {"created": arguments.get("name")}}, {"write_context": dict(self.lease)})
        if name == "broken_tool":
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "boom"}], "isError": True}}
        if name == "snapshot":
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "image", "data": PNG, "mimeType": "image/png"}], "isError": False}}
        return ok({"scene": "Scene", "pinned": meta.get("blender_ai_bridge/pinned_scene"),
                   "client": meta.get("blender_ai_bridge/client")})


class BabCli(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bab-cli-", dir=TEMP_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.discovery = Path(self.temp.name) / "discovery"
        self.discovery.mkdir()
        self.bridge = FakeBridge()
        self.addCleanup(self.bridge.close)
        self.write_record(self.bridge, "epoch-1")
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("BLENDER_AI_BRIDGE_")}
        self.env["BLENDER_AI_BRIDGE_DISCOVERY_DIR"] = str(self.discovery)
        self.env["PYTHONIOENCODING"] = "utf-8"

    def write_record(self, bridge, epoch, name="1.json"):
        (self.discovery / name).write_text(json.dumps({"instance_id": bridge.instance_id, "port": bridge.server.server_port,
                                                       "token": "token", "pid": 1, "host_epoch": epoch}), encoding="utf-8")

    def bab(self, *args, stdin=None, env=None):
        process = subprocess.run([sys.executable, str(CLI), *args], input=stdin, capture_output=True, text=True,
                                 encoding="utf-8", env={**self.env, **(env or {})}, timeout=60)
        try:
            payload = json.loads(process.stdout) if process.stdout.strip() else None
        except ValueError:
            payload = process.stdout
        return process.returncode, payload, process.stderr

    def test_instances_tools_find_and_help(self):
        code, payload, _ = self.bab("instances")
        self.assertEqual(code, 0)
        self.assertEqual([row["instance_id"] for row in payload["instances"]], ["inst-a"])
        code, payload, _ = self.bab("tools")
        self.assertEqual(code, 0)
        self.assertEqual(payload["tools"]["scene_overview"], "Read the scene.")
        self.assertIn("bridge_pin_scene", payload["tools"])
        code, payload, _ = self.bab("find", "mesh", "object")
        self.assertEqual([row["name"] for row in payload["results"]], ["fake_write"])
        self.assertEqual(payload["results"][0]["required"], {"name": "string"})
        code, payload, _ = self.bab("help", "fake_write", "--brief")
        self.assertEqual((code, payload["required"], payload["optional"]), (0, {"name": "string"}, {"size": "number"}))
        self.assertNotIn("inputSchema", payload)
        code, payload, _ = self.bab("help", "fake_write")
        self.assertEqual(payload["inputSchema"]["required"], ["name"])
        code, _, error = self.bab("help", "fake_writ")
        self.assertEqual(code, 2)
        self.assertIn("fake_write", error)

    def test_call_outputs_and_exit_codes(self):
        code, payload, _ = self.bab("call", "scene_overview", '{"limit": 3}')
        self.assertEqual(code, 0)
        self.assertEqual(payload["result"]["scene"], "Scene")
        self.assertNotIn("text", payload, "the text copy of structuredContent is dropped")
        self.assertEqual(payload["result"]["client"]["name"], "bab")
        args = Path(self.temp.name) / "args.json"
        args.write_text('{"limit": 1}', encoding="utf-8")
        self.assertEqual(self.bab("call", "scene_overview", "--args-file", str(args))[0], 0)
        self.assertEqual(self.bab("call", "scene_overview", "--args-file", "-", stdin='{"limit": 2}')[0], 0)
        code, payload, _ = self.bab("call", "broken_tool")
        self.assertEqual((code, payload["isError"], payload["text"]), (1, True, "boom"))
        code, _, error = self.bab("call", "scene_overview", "{not json")
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", error)
        code, payload, _ = self.bab("call", "snapshot")
        self.assertIn("omitted", payload["images"][0])
        self.assertEqual(payload["images"][0]["index"], 0)  # the place in MCP content that a tool's `content_index` names
        images = Path(self.temp.name) / "images"
        code, payload, _ = self.bab("call", "snapshot", "--images", str(images))
        self.assertTrue(Path(payload["images"][0]["path"]).read_bytes().startswith(b"\x89PNG"))
        code, payload, _ = self.bab("call", "snapshot", "--raw")
        self.assertEqual(payload["content"][0]["data"], PNG)

    def test_lease_survives_separate_processes_and_stays_per_client_key(self):
        code, _, error = self.bab("call", "fake_write", '{"name": "Cube"}')
        self.assertEqual(code, 4)
        self.assertIn("bab lease acquire", error)
        code, payload, _ = self.bab("lease", "acquire")
        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["lease_held_locally"])
        self.assertNotIn(self.bridge.lease["lease_token"], json.dumps(payload), "the lease secret is never printed")
        for name in ("Cube", "Sphere"):
            code, payload, _ = self.bab("call", "fake_write", json.dumps({"name": name}))
            self.assertEqual((code, payload["result"]["data"]["created"]), (0, name))
        code, _, _ = self.bab("call", "fake_write", '{"name": "Other"}', "--client-key", "another-agent")
        self.assertEqual(code, 4, "another client key does not inherit the lease")
        code, payload, _ = self.bab("lease", "release")
        self.assertEqual((code, payload["lease_held_locally"]), (0, False))
        self.assertIsNone(self.bridge.lease)
        self.assertEqual(self.bab("call", "fake_write", '{"name": "Late"}')[0], 4)

    def test_restarted_blender_drops_the_stored_lease(self):
        self.assertEqual(self.bab("lease", "acquire")[0], 0)
        self.write_record(self.bridge, "epoch-2")
        code, _, _ = self.bab("call", "fake_write", '{"name": "Cube"}')
        self.assertEqual(code, 4, "a lease stored for another host epoch is not sent")

    def test_pin_and_default_client_key_persist(self):
        self.assertEqual(self.bab("pin", "Layout")[0], 0)
        _, payload, _ = self.bab("call", "scene_overview")
        self.assertEqual(payload["result"]["pinned"], "Layout")
        key = (self.discovery / "cli" / "client-key").read_text(encoding="utf-8").strip()
        self.assertEqual(payload["result"]["client"]["client_key"], key)
        _, session, _ = self.bab("session")
        self.assertEqual((session["client_key"], session["pinned_scene"], session["client_key_source"]), (key, "Layout", "default"))
        self.assertEqual(self.bab("unpin")[0], 0)
        _, payload, _ = self.bab("call", "scene_overview")
        self.assertEqual(payload["result"]["pinned"], "")

    def test_select_targets_one_of_several_instances(self):
        second = FakeBridge("inst-b")
        self.addCleanup(second.close)
        self.write_record(second, "epoch-b", "2.json")
        code, _, error = self.bab("call", "scene_overview")
        self.assertEqual(code, 3)
        self.assertIn("inst-a", error)
        self.assertEqual(self.bab("call", "scene_overview", "--instance", "inst-b")[0], 0)
        self.assertEqual(second.calls[-1]["name"], "scene_overview")
        self.assertEqual(self.bab("select", "inst-b")[0], 0)
        self.assertEqual(self.bab("call", "scene_overview")[0], 0)
        self.assertEqual(len(second.calls), 2)
        self.assertEqual(self.bab("release")[0], 0)
        self.assertEqual(self.bab("call", "scene_overview")[0], 3)

    def test_batch_runs_in_one_session(self):
        lines = "\n".join(json.dumps(item) for item in (
            {"tool": "observe_write_context"},
            {"tool": "write_lease_acquire", "arguments": {"scene_id": "scene-1", "expected_revision": "rev-1"}},
            {"tool": "fake_write", "arguments": {"name": "A"}},
            {"tool": "broken_tool"},
            {"tool": "write_lease_release"},
        ))
        process = subprocess.run([sys.executable, str(CLI), "batch"], input=lines, capture_output=True, text=True, env=self.env, timeout=60)
        rows = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(process.returncode, 1)
        self.assertEqual([row["tool"] for row in rows], ["observe_write_context", "write_lease_acquire", "fake_write", "broken_tool"])
        process = subprocess.run([sys.executable, str(CLI), "batch", "--keep-going", "--compact"], input=lines.replace('"A"', '"B"'),
                                 capture_output=True, text=True, env=self.env, timeout=60)
        rows = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(len(rows), 5)
        # The first batch stopped with the lease held; this batch's acquire reports LEASE_HELD and continues.
        self.assertTrue(rows[1]["isError"])


if __name__ == "__main__":
    unittest.main()

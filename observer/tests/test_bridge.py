"""Executable tests: real TCP + CLI/MCP processes, explicitly synthetic backend."""
from __future__ import annotations
import copy
import io
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from baib.core import (BridgeError, MAX_REQUEST, ObserverService, PROTOCOL,
                       json_bytes, parse_json)
from baib.gateway import MCPServer
from baib.transport import (Client, PollServer, connection_data, load_connection,
                            remove_connection, write_connection)

TOKEN = "T" * 43


class FixtureBackend:
    kind = "test-fixture-not-Blender"

    def __init__(self):
        self.rows = [{"name": "Нэйри test mesh", "type": "MESH", "mesh": {"vertices": 3},
                      "shape_keys": ["Basis", "Blink"], "modifiers": [{"type": "ARMATURE"}]},
                     {"name": "Test Rig", "type": "ARMATURE", "bones": ["root", "head"]}]
        self.calls = 0

    def capture(self):
        self.calls += 1
        return {"scene": {"name": "Synthetic fixture", "frame": 1}, "objects": self.rows}

    def addons(self):
        return {"scope": "fixture_only", "addons": []}


class RunningHost:
    """Fake backend only: polling on one dedicated owner thread is valid here."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.ready, self.stopped = threading.Event(), threading.Event()
        self.errors = []
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        if not self.ready.wait(3):
            raise RuntimeError("Test host failed to start")
        if self.errors:
            raise self.errors[0]

    def run(self):
        server = path = payload = None
        try:
            self.service = ObserverService(FixtureBackend(), TOKEN)
            server = PollServer(self.service, timeout=0.4)
            self.data = connection_data(self.service, server, TOKEN)
            path, payload = write_connection(self.directory, self.data)
            self.path = path
            self.ready.set()
            while not self.stopped.is_set():
                server.poll()
                time.sleep(0.002)
        except BaseException as exc:
            self.errors.append(exc)
            self.ready.set()
        finally:
            if server:
                server.close()
            if path:
                remove_connection(path, payload)

    def close(self):
        self.stopped.set()
        self.thread.join(3)
        if self.thread.is_alive():
            raise RuntimeError("Test host did not stop")
        if self.errors:
            raise self.errors[0]


class ProtocolTests(unittest.TestCase):
    def test_reject_duplicate_keys(self):
        with self.assertRaises(BridgeError): parse_json(b'{"x":1,"x":2}')

    def test_reject_nonfinite(self):
        for raw in (b'{"x":NaN}', b'{"x":Infinity}', b'{"x":1e999}'):
            with self.subTest(raw=raw), self.assertRaises(BridgeError): parse_json(raw)

    def test_reject_recursive_and_deep_payload(self):
        cycle = []; cycle.append(cycle)
        with self.assertRaises(BridgeError): json_bytes(cycle)
        x = {}
        for _ in range(30): x = {"child": x}
        with self.assertRaises(BridgeError): json_bytes(x)

    def test_reject_oversize_and_nonjson(self):
        for value in ({"x": "A" * MAX_REQUEST}, {"x": object()}, {1: "x"}, {"x": 2**200}):
            with self.subTest(value=type(value)), self.assertRaises(BridgeError): json_bytes(value, MAX_REQUEST)

    def test_unicode_roundtrip(self):
        x = {"name": "Нэйри 🦎", "x": [None, True, False, -1, 0.5]}
        self.assertEqual(parse_json(json_bytes(x)), x)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.backend = FixtureBackend()
        self.now = 0.0
        self.service = ObserverService(self.backend, TOKEN, clock=lambda: self.now, ttl=5, max_snapshots=2)

    def request(self, tool, args=None, **changes):
        request = {"protocol": PROTOCOL, "id": "one", "token": TOKEN,
                   "host_id": self.service.host_id, "tool": tool, "arguments": args or {}}
        request.update(changes)
        return self.service.handle(request)

    def snapshot(self):
        return self.request("scene.snapshot")["result"]["snapshot_id"]

    def test_health_and_registry_are_observer_only(self):
        result = self.request("bridge.health")["result"]
        self.assertFalse(result["write_supported"])
        self.assertEqual(result["backend"], "test-fixture-not-Blender")
        tools = self.request("tool.list")["result"]["tools"]
        self.assertEqual(len(tools), 11)
        self.assertTrue(all(t["effects"] == ["read"] for t in tools))

    def test_auth_before_backend(self):
        for token in ("wrong", None, "Т" * 43):
            self.assertEqual(self.request("scene.snapshot", token=token)["error"]["code"], "UNAUTHORIZED")
        self.assertEqual(self.backend.calls, 0)

    def test_host_and_version_guard(self):
        self.assertEqual(self.request("scene.snapshot", host_id="wrong")["error"]["code"], "HOST_MISMATCH")
        self.assertEqual(self.request("scene.snapshot", protocol="old")["error"]["code"], "VERSION")
        self.assertEqual(self.backend.calls, 0)

    def test_no_client_principal_mode_approval_or_python(self):
        for key in ("principal_id", "mode", "approval_token", "code"):
            self.assertEqual(self.request("scene.snapshot", **{key: "owner"})["error"]["code"], "SCHEMA")
        for tool in ("execute", "exec", "mesh.delete", "candidate.translate"):
            self.assertEqual(self.request(tool)["error"]["code"], "UNKNOWN_TOOL")
        self.assertEqual(self.backend.calls, 0)

    def test_snapshot_never_mutates_backend(self):
        original = copy.deepcopy(self.backend.rows)
        self.snapshot()
        self.assertEqual(self.backend.rows, original)

    def test_immutable_snapshot_across_changes(self):
        sid = self.snapshot()
        self.backend.rows[0]["name"] = "Modified later"
        first = self.request("snapshot.page", {"snapshot_id": sid, "limit": 1})["result"]
        self.assertEqual(first["items"][0]["name"], "Нэйри test mesh")
        self.assertEqual(first["next_offset"], 1)
        second = self.request("snapshot.page", {"snapshot_id": sid, "offset": 1})["result"]
        self.assertEqual(second["items"][0]["name"], "Test Rig")
        self.assertTrue(second["historical"])

    def test_details_reference_is_scoped(self):
        sid, other = self.snapshot(), self.snapshot()
        ref = self.request("snapshot.page", {"snapshot_id": sid})["result"]["items"][0]["object_ref"]
        detail = self.request("snapshot.object", {"snapshot_id": sid, "object_ref": ref})["result"]
        self.assertEqual(detail["object"]["shape_keys"], ["Basis", "Blink"])
        self.assertEqual(self.request("snapshot.object", {"snapshot_id": other, "object_ref": ref})["error"]["code"], "OBJECT_NOT_FOUND")

    def test_ttl_and_lru(self):
        first = self.snapshot(); self.snapshot(); self.snapshot()
        self.assertEqual(self.request("snapshot.page", {"snapshot_id": first})["error"]["code"], "SNAPSHOT_EXPIRED")
        sid = self.snapshot(); self.now = 5
        self.assertEqual(self.request("snapshot.page", {"snapshot_id": sid})["error"]["code"], "SNAPSHOT_EXPIRED")

    def test_invalidation_changes_epoch(self):
        sid = self.snapshot(); old = self.service.epoch
        self.service.invalidate()
        self.assertNotEqual(old, self.service.epoch)
        self.assertFalse(self.request("snapshot.page", {"snapshot_id": sid})["ok"])

    def test_invalid_pagination(self):
        sid = self.snapshot()
        for params in ({"limit": True}, {"offset": -1}, {"limit": 101}, {"extra": 0}):
            self.assertFalse(self.request("snapshot.page", {"snapshot_id": sid, **params})["ok"])

    def test_handler_failure_is_redacted(self):
        def fail(): raise RuntimeError("secret-token=/home/user/private")
        self.backend.capture = fail
        reply = self.request("scene.snapshot")
        self.assertEqual(reply["error"]["code"], "HOST_ERROR")
        self.assertNotIn("secret-token", json.dumps(reply))

    def test_failed_capture_does_not_publish(self):
        self.backend.rows[0]["bad"] = float("nan")
        self.assertFalse(self.request("scene.snapshot")["ok"])
        self.assertEqual(len(self.service._snapshots), 0)

    def test_no_credentials_in_result(self):
        self.assertNotIn(TOKEN, json.dumps(self.request("bridge.health")))

    def test_wrong_thread_rejected(self):
        errors = []
        def call():
            try: self.request("bridge.health")
            except BridgeError as exc: errors.append(exc.code)
        thread = threading.Thread(target=call); thread.start(); thread.join()
        self.assertEqual(errors, ["THREAD"])


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.host = RunningHost(self.tmp.name)
        self.client = Client.from_file(self.host.path, timeout=2)

    def tearDown(self):
        self.host.close(); self.tmp.cleanup()

    def test_real_tcp_roundtrip(self):
        sid = self.client.call("scene.snapshot")["snapshot_id"]
        page = self.client.call("snapshot.page", {"snapshot_id": sid})
        obj = self.client.call("snapshot.object", {"snapshot_id": sid, "object_ref": page["items"][0]["object_ref"]})
        self.assertEqual(obj["object"]["mesh"]["vertices"], 3)

    def test_rejected_remote_call(self):
        with self.assertRaises(BridgeError) as error: self.client.call("execute", {"code": "pass"})
        self.assertEqual(error.exception.code, "UNKNOWN_TOOL")

    def test_wrong_token_over_network(self):
        client = Client(dict(self.host.data, token="wrong"), timeout=2)
        with self.assertRaises(BridgeError) as error: client.call("scene.snapshot")
        self.assertEqual(error.exception.code, "UNAUTHORIZED")

    def test_malformed_frame_does_not_kill_server(self):
        for raw in (b'{"x":1,"x":2}\n', b'A' * (MAX_REQUEST + 1), b'{}\n{}\n'):
            with socket.create_connection(("127.0.0.1", self.host.data["port"]), 2) as conn:
                try: conn.sendall(raw); conn.recv(1)
                except ConnectionResetError: pass
        self.assertEqual(self.client.call("bridge.health")["mode"], "observer")

    def test_partial_packet(self):
        req = {"protocol": PROTOCOL, "host_id": self.host.data["host_id"], "token": TOKEN,
               "id": "fragment", "tool": "bridge.health", "arguments": {}}
        raw = json_bytes(req) + b'\n'
        with socket.create_connection(("127.0.0.1", self.host.data["port"]), 2) as conn:
            conn.sendall(raw[:20]); time.sleep(.02); conn.sendall(raw[20:])
            reply = json.loads(conn.makefile('rb').readline())
        self.assertTrue(reply['ok'])

    def test_partial_client_times_out(self):
        with socket.create_connection(("127.0.0.1", self.host.data["port"]), 2) as conn:
            conn.sendall(b'{')
            time.sleep(.5)
            self.assertEqual(conn.recv(1), b'')
        self.assertTrue(self.client.call("bridge.health"))

    def test_cli_process_real_connection(self):
        run = subprocess.run([sys.executable, "-m", "baib", "--connection", str(self.host.path),
                              "call", "bridge.health"], capture_output=True, timeout=5)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["backend"], "test-fixture-not-Blender")

    def test_connection_permissions_and_no_external_endpoint(self):
        data = load_connection(self.host.path)
        data["address"] = "example.org"
        path, payload = write_connection(Path(self.tmp.name)/"bad", data)
        with self.assertRaises(BridgeError): load_connection(path)
        if os.name != 'nt':
            os.chmod(self.host.path, 0o644)
            with self.assertRaises(BridgeError): load_connection(self.host.path)
            os.chmod(self.host.path, 0o600)

    def test_cleanup_preserves_replaced_file(self):
        path = Path(self.tmp.name)/"owned.json"
        path.write_bytes(b'changed')
        remove_connection(path, b'original')
        self.assertTrue(path.exists())
        remove_connection(path, b'changed')
        self.assertFalse(path.exists())

    def _mcp_process(self):
        process = subprocess.Popen([sys.executable, '-m', 'baib', '--connection', str(self.host.path), 'mcp'],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lines = queue.Queue()
        reader = threading.Thread(target=lambda: [lines.put(line) for line in iter(process.stdout.readline, b'')], daemon=True)
        reader.start()
        def cleanup():
            process.stdin.close()
            try: process.wait(2)
            except subprocess.TimeoutExpired: process.kill(); process.wait()
            reader.join(2)
            process.stdout.close(); process.stderr.close()
        self.addCleanup(cleanup)
        def request(value, reply=True):
            process.stdin.write(json_bytes(value) + b'\n'); process.stdin.flush()
            if reply:
                return json.loads(lines.get(timeout=4))
        return request

    def test_two_real_mcp_gateway_processes_one_host(self):
        first, second = self._mcp_process(), self._mcp_process()
        for client in (first, second):
            response = client({'jsonrpc':'2.0','id':1,'method':'initialize',
                               'params':{'protocolVersion':'2025-11-25','capabilities':{},
                                         'clientInfo':{'name':'test-harness','version':'1'}}})
            self.assertEqual(response['result']['protocolVersion'], '2025-11-25')
            client({'jsonrpc':'2.0','method':'notifications/initialized'}, False)
            listed = client({'jsonrpc':'2.0','id':2,'method':'tools/list'})
            self.assertEqual(len(listed['result']['tools']), 11)
        shot = first({'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'scene_snapshot'}})
        sid = shot['result']['structuredContent']['snapshot_id']
        pages = []
        for client in (first, second):
            reply = client({'jsonrpc':'2.0','id':4,'method':'tools/call',
                            'params':{'name':'snapshot_page','arguments':{'snapshot_id':sid}}})
            self.assertFalse(reply['result']['isError'])
            pages.append(reply['result']['structuredContent'])
        self.assertEqual(pages[0], pages[1])
        rejected = second({'jsonrpc':'2.0','id':5,'method':'tools/call','params':{'name':'execute_python'}})
        self.assertEqual(rejected['error']['code'], -32602)


class MCPTests(unittest.TestCase):
    def test_initialize_required_and_unknown_method(self):
        server = MCPServer(None)
        self.assertIn('error', server.handle({'jsonrpc':'2.0','id':1,'method':'tools/list'}))
        init = {'jsonrpc':'2.0','id':2,'method':'initialize',
                'params':{'protocolVersion':'future','capabilities':{},'clientInfo':{}}}
        self.assertEqual(server.handle(init)['result']['protocolVersion'], '2025-11-25')
        server.handle({'jsonrpc':'2.0','method':'notifications/initialized'})
        self.assertEqual(server.handle({'jsonrpc':'2.0','id':3,'method':'unavailable'})['error']['code'], -32601)

    def test_stdio_invalid_json_and_notifications(self):
        server = MCPServer(None)
        source = io.BytesIO(b'bad\n{"jsonrpc":"2.0","method":"notifications/ignored"}\n')
        sink = io.BytesIO(); server.serve(source, sink)
        self.assertEqual(len(sink.getvalue().splitlines()), 1)
        self.assertEqual(json.loads(sink.getvalue())['error']['code'], -32700)

    def test_stdio_oversized_is_bounded(self):
        sink=io.BytesIO(); MCPServer(None).serve(io.BytesIO(b'x'*(MAX_REQUEST+10)), sink)
        self.assertEqual(json.loads(sink.getvalue())['error']['code'], -32600)


if __name__ == '__main__':
    unittest.main()

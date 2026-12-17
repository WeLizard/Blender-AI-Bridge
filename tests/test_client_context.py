"""Client identity isolation regressions without bpy."""
import importlib.util
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge"
def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

class ContextTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT / "client_context.py").is_file(), "S1 context implementation missing")
        self.context = load("client_context")
    def test_frozen_creator_survives_lease_change_and_exception(self):
        c = self.context
        a = c.validate("a", "Original", "1")
        with c.scope(a):
            c.set_lease("first", "before")
            with self.assertRaises(RuntimeError):
                with c.scope(a, freeze=True):
                    c.set_lease("second", "after")
                    self.assertEqual(c.snapshot()["lease_id"], "first")
                    raise RuntimeError("test")
            self.assertEqual(c.snapshot()["lease_id"], "second")
        self.assertEqual(c.snapshot()["client_key"], "")

    def test_pins_concurrent_namespaces_and_honest_write_failure(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        proxy = load("mcp_server")
        with tempfile.TemporaryDirectory() as tmp:
            proxy.core.DISCOVERY_DIR = pathlib.Path(tmp)
            clients = [proxy.Stdio("instance", client_key=str(i)) for i in range(5)]
            with ThreadPoolExecutor(max_workers=5) as pool:
                self.assertTrue(all(pool.map(lambda item: item[1]._save_pin_for("instance", "Scene"+str(item[0])), enumerate(clients))))
            for i in range(5):
                self.assertEqual(proxy.Stdio("instance", client_key=str(i)).pinned_scene, "Scene"+str(i))
            with patch.object(proxy.core.os, "replace", side_effect=OSError("fixture failure")):
                self.assertFalse(clients[0]._save_pin_for("instance", "Changed"))
            self.assertEqual(proxy.Stdio("instance", client_key="0").pinned_scene, "Scene0")
            self.assertEqual(list((proxy.core.DISCOVERY_DIR / "pins-v2").glob("*.tmp")), [])
            random = proxy.Stdio("instance")
            self.assertFalse(random._save_pin_for("instance", "NeverPersist"))

    def test_first_call_without_instance_restores_pin_before_forwarding(self):
        spec = importlib.util.spec_from_file_location("proxy_fixture", ROOT.parents[1] / "tests/proxy_instances.py")
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        server = fixture.start_fake("instance", "Scene")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        proxy = load("mcp_server")
        import json
        with tempfile.TemporaryDirectory() as tmp:
            proxy.core.DISCOVERY_DIR = pathlib.Path(tmp)
            (proxy.core.DISCOVERY_DIR / "123.json").write_text(json.dumps({"port": server.server_port, "token": "fixture", "instance_id": "instance"}))
            proxy.Stdio(client_key="stable")._save_pin_for("instance", "RestoredScene")
            client = proxy.Stdio(client_key="stable")
            result = client.forward({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "fake_tool"}})
            self.assertEqual(result["structuredContent"]["meta"]["blender_ai_bridge/pinned_scene"], "RestoredScene")

    def test_proxy_overrides_forged_identity_and_forwards_descriptive_label(self):
        import contextlib
        import io
        spec = importlib.util.spec_from_file_location("proxy_fixture", ROOT.parents[1] / "tests/proxy_instances.py")
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        server = fixture.start_fake("instance", "Scene")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        proxy = load("mcp_server")
        client = proxy.Stdio(client_key="real")
        client.record = {"port": server.server_port, "token": "fixture", "instance_id": "instance"}
        client.pin_loaded = True
        with contextlib.redirect_stdout(io.StringIO()):
            client.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "Agent", "version": "1"}}})
        result = client.forward({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "fake_tool", "_meta": {"blender_ai_bridge/client": {"client_key": "forged"}}}})
        actor = result["structuredContent"]["meta"]["blender_ai_bridge/client"]
        self.assertEqual(actor, {"client_key": "real", "name": "Agent", "version": "1"})

    def test_durable_operation_keys_are_client_scoped(self):
        spec = importlib.util.spec_from_file_location("client_store", ROOT / "tools/candidate_store.py")
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)
        with tempfile.TemporaryDirectory() as tmp:
            db = store.Store(tmp)
            a, _ = db.reserve("translate", "same", {"value": 1}, client_key="a")
            b, _ = db.reserve("translate", "same", {"value": 2}, client_key="b")
            self.assertNotEqual(a["job_id"], b["job_id"])
            again, fresh = db.reserve("translate", "same", {"value": 1}, client_key="a")
            self.assertFalse(fresh)
            self.assertEqual(again["job_id"], a["job_id"])
            with self.assertRaises(ValueError):
                db.reserve("translate", "same", {"value": 2}, client_key="a")

    def test_anonymous_registry_lease_matches_legacy_scope(self):
        c = self.context
        c.observe(c.validate())
        with c.scope(c.validate()):
            c.set_lease("legacy", "Legacy")
        row = next(row for row in c.clients() if row["client_key"] == "")
        self.assertEqual((row["lease_id"], row["lease_label"]), ("legacy", "Legacy"))
        with c.scope(c.validate("identified")):
            self.assertEqual(c.lease(), {"lease_id": "", "label": ""})

    def test_lease_and_actor_snapshot_do_not_leak(self):
        c = self.context
        a = c.validate("agent-a", "Same", "1")
        b = c.validate("agent-b", "Same", "1")
        with c.scope(a):
            c.set_lease("shared", "A")
            captured = c.snapshot()
        with c.scope(b):
            c.set_lease("shared", "B")
            self.assertEqual(c.snapshot()["lease_label"], "B")
        self.assertEqual(captured["lease_label"], "A")
        self.assertEqual(c.snapshot()["client_key"], "")
        self.assertEqual(c.snapshot()["lease_id"], "")
        with c.scope(a):
            self.assertEqual(c.snapshot()["lease_label"], "A")
    def test_bad_identity_is_rejected_and_registry_is_bounded(self):
        c = self.context
        for bad in ("x\ny", "x"*129, 42):
            with self.assertRaises(ValueError): c.validate(bad)
        c.MAX_CLIENTS = 2
        c.observe(c.validate("a"), "A")
        c.observe(c.validate("b"), "B")
        with self.assertRaises(ValueError): c.observe(c.validate("c"), "C")
        self.assertEqual({r["client_key"] for r in c.clients()}, {"a", "b"})
    def test_pins_are_stable_only_scoped_and_legacy_ignored(self):
        proxy = load("mcp_server")
        with tempfile.TemporaryDirectory() as tmp:
            proxy.core.DISCOVERY_DIR = pathlib.Path(tmp)
            (proxy.core.DISCOVERY_DIR / "pins.json").write_text('{"inst":{"scene":"Foreign"}}')
            a = proxy.Stdio("inst", client_key="a")
            b = proxy.Stdio("inst", client_key="b")
            self.assertEqual(a.pinned_scene, "")
            self.assertTrue(a._save_pin_for("inst", "SceneA"))
            self.assertTrue(b._save_pin_for("inst", "SceneB"))
            self.assertEqual(proxy.Stdio("inst", client_key="a").pinned_scene, "SceneA")
            self.assertEqual(proxy.Stdio("inst", client_key="b").pinned_scene, "SceneB")
            self.assertEqual(proxy.Stdio("inst").pinned_scene, "")
            a._save_pin_for("inst", "")
            self.assertEqual(proxy.Stdio("inst", client_key="b").pinned_scene, "SceneB")

if __name__ == "__main__": unittest.main()

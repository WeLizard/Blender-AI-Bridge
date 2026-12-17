"""Fake HTTP tests for selected-instance discovery latency and cache bounds."""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from types import SimpleNamespace


PROJECT = Path(__file__).resolve().parents[1]
MODULE = PROJECT / "addon/blender_ai_bridge/bridge_client.py"
SPEC = importlib.util.spec_from_file_location("bridge_discovery_latency", MODULE)
proxy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proxy)


class DiscoveryLatency(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bridge-discovery-", dir="F:\\Temp")
        self.previous_dir = proxy.DISCOVERY_DIR
        self.previous_cache = dict(proxy._HEALTH_CACHE)
        self.previous_request = proxy.local_request
        self.previous_time = proxy.time
        proxy.DISCOVERY_DIR = Path(self.temp.name)
        proxy._HEALTH_CACHE.clear()
        self.calls = []
        self.servers = []
        self.threads = []
        self.expected_tokens = {}
        self.responses = {}
        self.health_payloads = {}
        self.delays = {}
        ports = {}
        self.workers = []
        self.unresponsive = set()
        self.release_unresponsive = threading.Event()
        for instance_id in ("selected", "dead-a", "dead-b"):
            owner = self
            def make_handler(bound_id):
                class Handler(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        return
                    def do_GET(self):
                        owner.calls.append(bound_id)
                        owner.workers.append(threading.current_thread())
                        presented = self.headers.get("Authorization")
                        valid_tokens = {"Bearer " + token for token in owner.expected_tokens.values()}
                        requested_id = next((key for key, token in owner.expected_tokens.items()
                                             if presented == "Bearer " + token), None)
                        if presented not in valid_tokens:
                            status, payload = 401, {"error": "unauthorized"}
                        else:
                            if bound_id in owner.unresponsive:
                                owner.release_unresponsive.wait(2.2)
                            else:
                                time.sleep(owner.delays.get(bound_id, 0.04))
                            payload = owner.health_payloads.get(
                                requested_id,
                                {"instance_id": owner.responses[bound_id], "session_id": "session-1", "scene_name": "Scene"},
                            )
                            status = 200
                        body = json.dumps(payload).encode()
                        self.send_response(status)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        try:
                            self.wfile.write(body)
                        except OSError:
                            # Expected after an intentional client timeout.
                            pass
                return Handler
            Handler = make_handler(instance_id)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
            self.servers.append(server)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            self.threads.append(thread)
            thread.start()
            ports[instance_id] = server.server_address[1]
            self.expected_tokens[instance_id] = "token-" + instance_id
            self.responses[instance_id] = instance_id
            self.delays[instance_id] = 0.04
        for instance_id in ("selected", "dead-a", "dead-b"):
            (proxy.DISCOVERY_DIR / f"{instance_id}.json").write_text(json.dumps({
                "instance_id": instance_id, "token": self.expected_tokens[instance_id], "port": ports[instance_id],
            }), encoding="utf-8")

    def tearDown(self):
        self.release_unresponsive.set()
        proxy.DISCOVERY_DIR = self.previous_dir
        proxy.local_request = self.previous_request
        proxy.time = self.previous_time
        proxy._HEALTH_CACHE.clear()
        proxy._HEALTH_CACHE.update(self.previous_cache)
        for server in self.servers:
            server.shutdown()
            server.server_close()
        for thread in self.threads:
            thread.join(timeout=1)
        for thread in self.workers:
            thread.join(timeout=1)
        self.assertFalse(any(thread.is_alive() for thread in self.threads + self.workers))
        self.temp.cleanup()

    def test_selected_path_filters_before_health_and_uses_short_cache(self):
        started = time.perf_counter()
        result = proxy.discover("selected")
        selected_elapsed = time.perf_counter() - started
        self.assertEqual(result["instance_id"], "selected")
        self.assertEqual(self.calls, ["selected"])

        # Same identity/stat/token/header tuple can use the short bounded cache.
        self.calls.clear()
        cached = proxy.discover("selected")
        self.assertEqual(cached["instance_id"], "selected")
        self.assertEqual(self.calls, [])

        # A changed token invalidates the entry, so a restarted/replaced record
        # cannot inherit old health evidence.
        record_path = proxy.DISCOVERY_DIR / "selected.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["token"] = "replacement-token"
        self.expected_tokens["selected"] = "replacement-token"
        time.sleep(0.002)
        record_path.write_text(json.dumps(record), encoding="utf-8")
        proxy.discover("selected")
        self.assertEqual(self.calls, ["selected"])

        # Baseline reference: the former discover(instance_id) scanned every
        # record before applying the identity filter.
        self.calls.clear()
        proxy._HEALTH_CACHE.clear()
        started = time.perf_counter()
        baseline = proxy.discover_all()
        baseline = [item for item in baseline if item["instance_id"] == "selected"]
        baseline_elapsed = time.perf_counter() - started
        self.assertEqual([item["instance_id"] for item in baseline], ["selected"])
        self.assertGreater(len(self.calls), 1)
        self.assertLess(selected_elapsed, baseline_elapsed)
        print("discovery latency: selected=%.4f s (%d health probe), baseline-auto=%.4f s (%d probes)" % (
            selected_elapsed, 1, baseline_elapsed, len(self.calls),
        ))

    def test_old_vs_new_selected_and_auto_latency_on_same_fixture(self):
        self.unresponsive.add("dead-a")
        self.responses["dead-b"] = "wrong-instance"
        original_request = proxy.local_request
        def old_discover(instance_id=None):
            candidates = []
            for path in sorted(proxy.DISCOVERY_DIR.glob("*.json")):
                if path.name == "pins.json":
                    continue
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    status, data = original_request(record, "GET", "/health", timeout=2)
                    health = json.loads(data)
                    if status == 200 and health.get("instance_id") == record.get("instance_id"):
                        candidates.append({**record, **health})
                except (OSError, ValueError, TimeoutError):
                    continue
            if instance_id:
                candidates = [item for item in candidates if item.get("instance_id") == instance_id]
            return candidates

        # Same three files (one live selected, one wrong-instance endpoint,
        # one unresponsive)
        # and the same output gate for each old/new mode pair.
        started = time.perf_counter()
        old_selected = old_discover("selected")
        old_selected_time = time.perf_counter() - started
        self.assertEqual([item["instance_id"] for item in old_selected], ["selected"])

        proxy._HEALTH_CACHE.clear()
        started = time.perf_counter()
        new_selected = proxy.discover("selected")
        new_selected_time = time.perf_counter() - started
        self.assertEqual(new_selected["instance_id"], "selected")

        started = time.perf_counter()
        old_auto = old_discover()
        old_auto_time = time.perf_counter() - started
        self.assertEqual({item["instance_id"] for item in old_auto}, {"selected"})

        proxy._HEALTH_CACHE.clear()
        started = time.perf_counter()
        new_auto = proxy.discover()
        new_auto_time = time.perf_counter() - started
        self.assertEqual(new_auto["instance_id"], "selected")
        print("discovery latency (same fixture): old-selected=%.3fs new-selected=%.3fs; old-auto=%.3fs new-auto=%.3fs" % (
            old_selected_time, new_selected_time, old_auto_time, new_auto_time,
        ))
        self.assertLess(new_selected_time, old_selected_time)
        self.assertLess(new_auto_time, old_auto_time)

    def test_auth_or_health_failure_is_not_cached(self):
        attempts = []
        def unauthorized(record, method, path, headers=None, timeout=0):
            attempts.append(record["instance_id"])
            return 401, b'{"instance_id":"selected"}'
        proxy.local_request = unauthorized
        self.assertEqual(proxy.discover_all(instance_id="selected"), [])
        self.assertEqual(proxy.discover_all(instance_id="selected"), [])
        self.assertEqual(attempts, ["selected", "selected"])

    def test_unreachable_negative_cache_expires_recovers_and_varies_by_headers(self):
        original_request = proxy.local_request
        attempts = []
        def intermittently_unreachable(record, method, path, headers=None, timeout=0):
            attempts.append((record["instance_id"], json.dumps(headers or {}, sort_keys=True)))
            if record["instance_id"].startswith("dead"):
                raise TimeoutError("fake transport timeout")
            return original_request(record, method, path, headers=headers, timeout=timeout)
        proxy.local_request = intermittently_unreachable

        self.assertEqual([item["instance_id"] for item in proxy.discover_all()], ["selected"])
        first_count = len(attempts)
        self.assertEqual(first_count, 3)
        attempts.clear()
        self.assertEqual([item["instance_id"] for item in proxy.discover_all()], ["selected"])
        self.assertEqual(attempts, [])

        # Header identity changes the cache key, while an auth response never
        # populates the negative cache (covered above).
        self.assertEqual([item["instance_id"] for item in proxy.discover_all(headers={"X-Client": "two"})], ["selected"])
        self.assertEqual(len(attempts), 3)
        attempts.clear()
        real_time = proxy.time
        clock = [time.monotonic()]
        proxy.time = SimpleNamespace(monotonic=lambda: clock[0])
        # A typical ~1.6s call gap remains within the negative cache TTL.
        clock[0] += 1.6
        attempts.clear()
        self.assertEqual([item["instance_id"] for item in proxy.discover_all(headers={"X-Client": "two"})], ["selected"])
        self.assertEqual(attempts, [("selected", '{"X-Client": "two"}')])
        clock[0] += proxy.HEALTH_FAILURE_CACHE_SECONDS + 0.05
        attempts.clear()
        self.assertEqual([item["instance_id"] for item in proxy.discover_all(headers={"X-Client": "two"})], ["selected"])
        self.assertEqual({item[0] for item in attempts}, {"selected", "dead-a", "dead-b"})

        # After cooldown, the same records may become healthy again.
        proxy.local_request = original_request
        proxy._HEALTH_CACHE.clear()
        self.assertEqual(len(proxy.discover_all()), 3)
        proxy.time = real_time

    def test_replaced_record_reused_port_and_header_identity_revalidate(self):
        headers_a = {"X-Client": "a"}
        headers_b = {"X-Client": "b"}
        proxy.discover("selected", headers=headers_a)
        self.calls.clear()
        proxy.discover("selected", headers=headers_b)
        self.assertEqual(self.calls, ["selected"])

        path = proxy.DISCOVERY_DIR / "selected.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        old_stat = path.stat()
        selected_port = record["port"]
        dead_port = json.loads((proxy.DISCOVERY_DIR / "dead-b.json").read_text(encoding="utf-8"))["port"]
        record["port"] = dead_port
        path.write_text(json.dumps(record), encoding="utf-8")
        os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        self.calls.clear()
        with self.assertRaisesRegex(RuntimeError, "selected.*not running"):
            proxy.discover("selected", headers=headers_b)
        self.assertEqual(self.calls, ["dead-b"])

        record["port"] = selected_port
        record["instance_id"] = "replacement"
        record["token"] = "replacement-token"
        self.expected_tokens["replacement"] = "replacement-token"
        path.write_text(json.dumps(record), encoding="utf-8")
        os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        with self.assertRaisesRegex(RuntimeError, "replacement.*not running"):
            proxy.discover("replacement")
        self.responses["selected"] = "replacement"  # a new bridge now answers on the same port
        self.assertEqual(proxy.discover("replacement")["instance_id"], "replacement")

    def test_malformed_neighbor_records_and_health_payloads_are_skipped(self):
        self.responses["dead-a"] = "wrong-a"
        self.responses["dead-b"] = "wrong-b"
        (proxy.DISCOVERY_DIR / "bad-null.json").write_text("null", encoding="utf-8")
        (proxy.DISCOVERY_DIR / "bad-session.json").write_text(json.dumps({
            "instance_id": "bad-session", "token": "token-bad-session",
            "port": self.servers[0].server_address[1], "session_id": [],
        }), encoding="utf-8")
        for instance_id, payload in (("bad-health-list", []), ("bad-health-null", None)):
            self.expected_tokens[instance_id] = "token-" + instance_id
            self.health_payloads[instance_id] = payload
            (proxy.DISCOVERY_DIR / f"{instance_id}.json").write_text(json.dumps({
                "instance_id": instance_id, "token": self.expected_tokens[instance_id],
                "port": self.servers[0].server_address[1],
            }), encoding="utf-8")

        self.assertEqual(proxy.discover()["instance_id"], "selected")
        listed = proxy.discover_all()
        self.assertEqual([record["instance_id"] for record in listed], ["selected"])
        self.assertNotIn("bad-session", self.calls)

    def test_explicit_selected_health_keeps_two_second_probe_timeout(self):
        self.delays["selected"] = 0.5
        started = time.perf_counter()
        self.assertEqual(proxy.discover("selected")["instance_id"], "selected")
        self.assertGreaterEqual(time.perf_counter() - started, 0.45)

    def test_auto_timeout_does_not_poison_explicit_selected_probe(self):
        self.delays["selected"] = 0.5
        self.responses["dead-a"] = "wrong-a"
        self.responses["dead-b"] = "wrong-b"
        with self.assertRaisesRegex(RuntimeError, "not running"):
            proxy.discover()
        self.assertEqual(self.calls, ["dead-a", "dead-b", "selected"])

        # Same record, token, port, stat and headers: only the probe budget is
        # different, so the explicit request must run its normal 2s check.
        self.calls.clear()
        selected = proxy.discover("selected")
        self.assertEqual(selected["instance_id"], "selected")
        self.assertEqual(self.calls, ["selected"])

    def test_health_cache_cap_and_warm_cycles_are_bounded(self):
        previous_request = proxy.local_request
        def healthy(record, method, path, headers=None, timeout=0):
            return 200, json.dumps({"instance_id": record["instance_id"]}).encode()
        proxy.local_request = healthy
        try:
            for index in range(130):
                record = {"instance_id": f"cache-{index}", "token": f"t-{index}", "port": 1}
                (proxy.DISCOVERY_DIR / f"cache-{index}.json").write_text(json.dumps(record), encoding="utf-8")
            for _ in range(3):
                proxy.discover_all()
                self.assertLessEqual(len(proxy._HEALTH_CACHE), proxy.HEALTH_CACHE_MAX)
            proxy._HEALTH_CACHE.clear()
            for _ in range(20):
                proxy.discover_all(instance_id="selected")
                self.assertLessEqual(len(proxy._HEALTH_CACHE), proxy.HEALTH_CACHE_MAX)
        finally:
            proxy.local_request = previous_request


if __name__ == "__main__":
    unittest.main()

"""A running Blender call stays observable while the main thread is busy."""

import http.client
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))

from blender_ai_bridge import execution, server


def request(method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.STATE["port"], timeout=3)
    try:
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers={
            "Authorization": "Bearer " + server.STATE["token"],
            "Content-Type": "application/json",
        })
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def main():
    server.start()
    server.STATE["request_timeout"] = 0.05
    original = server.registry.call_tool
    entered = threading.Event()
    outcomes = []
    calls = []
    rpc_payload = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "test_slow", "arguments": {"value": 7},
            "_meta": {"blender_ai_bridge/operation_key": "one-slow-test"},
        },
    }

    def slow(name, arguments):
        calls.append(name)
        entered.set()
        time.sleep(0.25)
        return server.registry._text({"called": name, "value": arguments["value"]})

    def client():
        response = request("POST", "/rpc", rpc_payload)
        outcomes.append(response)
        call_id = response[1]["result"]["structuredContent"]["call_id"]
        outcomes.append(request("GET", "/calls/" + call_id))

    server.registry.call_tool = slow
    try:
        worker = threading.Thread(target=client)
        worker.start()
        deadline = time.monotonic() + 2
        while not execution.pending_count() and time.monotonic() < deadline:
            time.sleep(0.001)
        assert execution.pending_count(), "client did not enqueue"
        execution.pump_once()
        worker.join(2)
        assert not worker.is_alive(), "HTTP client blocked behind the main thread"
        assert entered.is_set()
        timeout = outcomes[0][1]["result"]["structuredContent"]
        assert timeout["status"] == "running" and timeout["effects"] == "unknown", timeout
        assert outcomes[1][0] == 200 and outcomes[1][1]["status"] == "running", outcomes[1]
        call_id = timeout["call_id"]
        terminal = request("GET", "/calls/" + call_id)[1]
        assert terminal["status"] == "succeeded" and terminal["result"]["structuredContent"]["value"] == 7, terminal
        retry = request("POST", "/rpc", rpc_payload)[1]["result"]["structuredContent"]
        assert retry["value"] == 7 and calls == ["test_slow"], (retry, calls)
        print("EXECUTION_SERVER_OK " + json.dumps({"timeout": timeout["status"], "during": outcomes[1][1]["status"], "after": terminal["status"], "executions": len(calls)}))
    finally:
        server.registry.call_tool = original
        server.stop()
        execution.clear()


if __name__ == "__main__":
    main()

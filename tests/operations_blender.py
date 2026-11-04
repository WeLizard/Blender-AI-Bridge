# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local operation history."""

import json
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import CONTRACT_TOOLS, TOOLS, call_tool  # noqa: E402
from blender_ai_bridge.tools import operations  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    log_dir = Path(tempfile.mkdtemp(prefix="bridge-operations-test-"))
    operations.LOG_PATH = log_dir / "operations.jsonl"

    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

    def cube(name, location):
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
        obj = bpy.context.active_object
        obj.name = name
        return obj

    first = cube("OpsA", (0, 0, 0))
    second = cube("OpsB", (2, 0, 0))
    home = {"OpsA": list(first.location), "OpsB": list(second.location)}

    checks = {}
    checks["registered"] = {
        "list_operations",
        "get_operation",
        "operations_for_object",
        "operation_history_summary",
    } <= set(TOOLS) and {
        "list_operations",
        "get_operation",
        "operations_for_object",
        "operation_history_summary",
    } <= CONTRACT_TOOLS
    checks["empty_log"] = not operations.LOG_PATH.exists()

    move_result, move_env = call(
        "move_groups",
        {"groups": [{"name": "Pair", "object_ids": ["OpsA", "OpsB"]}], "offset": [0, 1, 0]},
    )
    move_data = move_env.get("data") or {}
    records, total = operations._read()
    checks["move"] = not move_result.get("isError") and move_env.get("status") == "complete"
    checks["move_logged"] = total == 1 and len(records) == 1
    record = records[0] if records else {}
    checks["record_fields"] = (
        record.get("tool") == "move_groups"
        and record.get("status") == "complete"
        and record.get("request_id") == move_env.get("request_id")
        and record.get("operation_id")
        and isinstance(record.get("elapsed_ms"), (int, float))
        and record.get("scene_revision") == move_data.get("scene_revision_after")
        and record.get("error") is None
    )
    checks["record_objects"] = record.get("objects") == ["OpsA", "OpsB"]
    checks["record_arguments"] = (
        record.get("arguments", {}).get("offset") == [0.0, 1.0, 0.0]
        and record.get("arguments", {}).get("groups") == [
            {"name": "Pair", "object_ids": ["OpsA", "OpsB"]}
        ]
    )

    call("inspect_spatial_constraints", {"object_ids": ["OpsA", "OpsB"]})
    checks["readonly_not_logged"] = operations._read()[1] == 1

    call("execute_bpy_script", {"code": "result = 1\n", "read_only": True})
    checks["read_only_script_logged"] = operations._read()[1] == 2
    # Keep the remaining history/filter assertions focused on their original fixture.
    operations._write_records([record])

    marker = "OPERATION_HISTORY_SECRET_MARKER"
    script_result, script_env = call(
        "execute_bpy_script",
        {"code": "result = " + repr(marker) + "\nprint(result)\n", "label": "ops test"},
    )
    records, total = operations._read()
    script_record = records[-1] if records else {}
    raw_log = operations.LOG_PATH.read_text(encoding="utf-8")
    checks["script"] = not script_result.get("isError") and script_env.get("success") is True
    checks["script_logged"] = total == 2 and script_record.get("tool") == "execute_bpy_script"
    checks["script_redacted"] = (
        isinstance(script_record.get("arguments", {}).get("code"), dict)
        and script_record["arguments"]["code"].get("length") > 0
        and marker not in raw_log
        and "print(result)" not in raw_log
    )

    stale_result, stale = call(
        "move_groups",
        {
            "groups": [{"name": "Pair", "object_ids": ["OpsA"]}],
            "offset": [1, 0, 0],
            "expected_scene_revision": "bogus",
        },
    )
    records, total = operations._read()
    error_record = records[-1] if records else {}
    checks["error"] = stale_result.get("isError") is True and code(stale) == "STALE_OBSERVATION"
    checks["error_logged"] = (
        total == 3
        and error_record.get("tool") == "move_groups"
        and error_record.get("status") == "error"
        and error_record.get("error", {}).get("code") == "STALE_OBSERVATION"
        and error_record.get("objects") == []
    )

    list_result, listed = call("list_operations", {"limit": 10})
    list_data = listed.get("data") or {}
    listed_operations = list_data.get("operations") or []
    checks["list"] = (
        not list_result.get("isError")
        and listed.get("status") == "complete"
        and list_data.get("count") == 3
        and list_data.get("total") == 3
        and list_data.get("filtered") == 3
        and list_data.get("truncated") is False
        and [item.get("tool") for item in listed_operations]
        == ["move_groups", "execute_bpy_script", "move_groups"]
    )
    checks["list_newest_first"] = listed_operations[0].get("status") == "error"

    _, by_tool = call("list_operations", {"tool": "move_groups"})
    checks["filter_tool"] = (by_tool.get("data") or {}).get("filtered") == 2

    _, by_object = call("list_operations", {"object_id": "OpsA"})
    object_records = (by_object.get("data") or {}).get("operations") or []
    checks["filter_object"] = (
        (by_object.get("data") or {}).get("filtered") == 1
        and all("OpsA" in (item.get("objects") or []) for item in object_records)
    )

    _, by_object_tool = call("operations_for_object", {"object_id": "OpsB"})
    checks["operations_for_object"] = (by_object_tool.get("data") or {}).get("filtered") == 1

    _, by_status = call("list_operations", {"status": "complete"})
    checks["filter_status"] = (by_status.get("data") or {}).get("filtered") == 2

    _, limited = call("list_operations", {"limit": 1})
    limited_data = limited.get("data") or {}
    checks["limit"] = (
        limited_data.get("count") == 1
        and limited_data.get("filtered") == 3
        and limited_data.get("truncated") is True
    )

    get_result, fetched = call("get_operation", {"operation_id": record.get("operation_id")})
    checks["get"] = (
        not get_result.get("isError")
        and (fetched.get("data") or {}).get("operation", {}).get("operation_id")
        == record.get("operation_id")
    )

    missing_result, missing = call("get_operation", {"operation_id": "no-such-operation"})
    checks["get_missing"] = (
        missing_result.get("isError") is True and code(missing) == "OPERATION_NOT_FOUND"
    )

    summary_result, summary = call("operation_history_summary", {"limit": 200})
    summary_data = summary.get("data") or {}
    checks["summary"] = (
        not summary_result.get("isError")
        and summary_data.get("scanned") == 3
        and summary_data.get("total") == 3
        and summary_data.get("by_tool") == {"execute_bpy_script": 1, "move_groups": 2}
        and summary_data.get("by_status") == {"complete": 2, "error": 1}
        and summary_data.get("object_count") == 2
        and (summary_data.get("oldest") or {}).get("operation_id") == record.get("operation_id")
        and (summary_data.get("latest") or {}).get("status") == "error"
    )

    lease_result, lease_env = call("set_operation_lease", {"lease_id": "rig-pass-1", "label": "Rig pass"})
    checks["set_lease"] = (
        not lease_result.get("isError")
        and (lease_env.get("data") or {}).get("current") == {"lease_id": "rig-pass-1", "label": "Rig pass"}
    )
    call("move_groups", {"groups": [{"name": "Pair", "object_ids": ["OpsA", "OpsB"]}], "offset": [-1, 0, 0]})
    records, total = operations._read()
    leased_record = records[-1] if records else {}
    checks["lease_logged"] = (
        total == 4 and leased_record.get("lease_id") == "rig-pass-1" and leased_record.get("lease_label") == "Rig pass"
    )
    _, leased_list = call("list_operations", {"lease_id": "rig-pass-1"})
    leased_data = leased_list.get("data") or {}
    checks["lease_filter"] = (
        leased_data.get("filtered") == 1
        and all(item.get("lease_id") == "rig-pass-1" for item in leased_data.get("operations") or [])
    )
    clear_lease_result, clear_lease = call("set_operation_lease", {"lease_id": ""})
    checks["clear_lease"] = (
        not clear_lease_result.get("isError")
        and (clear_lease.get("data") or {}).get("current", {}).get("lease_id") == ""
    )
    call("move_groups", {"groups": [{"name": "Pair", "object_ids": ["OpsA", "OpsB"]}], "offset": [1, 0, 0]})
    _, lease_summary = call("operation_history_summary", {})
    lease_summary_data = lease_summary.get("data") or {}
    checks["lease_summary"] = (
        lease_summary_data.get("by_lease") == {"": 4, "rig-pass-1": 1}
        and lease_summary_data.get("active_lease", {}).get("lease_id") == ""
    )
    bad_lease_result, bad_lease = call("set_operation_lease", {"lease_id": "x" * 65})
    checks["bad_lease"] = bad_lease_result.get("isError") is True and code(bad_lease) == "INVALID_INPUT"

    prune_unconfirmed_result, prune_unconfirmed = call("prune_operations", {"keep_last": 1})
    checks["prune_confirm"] = prune_unconfirmed_result.get("isError") is True and code(prune_unconfirmed) == "CONFIRM_REQUIRED"
    prune_result, pruned = call("prune_operations", {"keep_last": 1, "confirm": True})
    prune_data = pruned.get("data") or {}
    checks["prune"] = (
        not prune_result.get("isError")
        and prune_data.get("total_before") == 5
        and prune_data.get("total_after") == 1
        and prune_data.get("removed") == 4
        and operations._read()[1] == 1
    )
    prune_invalid_result, prune_invalid = call("prune_operations", {"keep_last": 0, "older_than_days": 0, "confirm": True})
    checks["prune_invalid"] = prune_invalid_result.get("isError") is True and code(prune_invalid) == "INVALID_INPUT"
    clear_unconfirmed_result, clear_unconfirmed = call("clear_operations", {})
    checks["clear_confirm"] = clear_unconfirmed_result.get("isError") is True and code(clear_unconfirmed) == "CONFIRM_REQUIRED"
    clear_result, cleared = call("clear_operations", {"confirm": True})
    checks["clear"] = (
        not clear_result.get("isError")
        and (cleared.get("data") or {}).get("removed") == 1
        and not operations.LOG_PATH.is_file()
    )
    call("move_groups", {"groups": [{"name": "Pair", "object_ids": ["OpsA", "OpsB"]}], "offset": [0, 0, 0]})

    total_before_restore = operations._read()[1]
    first.location = home["OpsA"]
    second.location = home["OpsB"]
    checks["direct_restore_not_logged"] = operations._read()[1] == total_before_restore
    checks["restored"] = (
        [round(value, 6) for value in first.location] == [round(value, 6) for value in home["OpsA"]]
        and [round(value, 6) for value in second.location] == [round(value, 6) for value in home["OpsB"]]
    )
    checks["log_outside_live_path"] = (
        operations.LOG_PATH.is_file()
        and str(log_dir) in str(operations.LOG_PATH)
        and all(isinstance(json.loads(line), dict) for line in raw_log.splitlines())
    )

    print(json.dumps({"checks": checks, "records": [
        {key: item.get(key) for key in ("tool", "status", "objects", "arguments", "error")}
        for item in records
    ]}, indent=2))
    print("OPERATIONS_OK" if all(checks.values()) else "OPERATIONS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

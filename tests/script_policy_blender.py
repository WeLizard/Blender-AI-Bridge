# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless regression: script undo policy never implies enforced read-only."""

import json
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool, operations  # noqa: E402


def main():
    operations.LOG_PATH = Path(tempfile.mkdtemp(prefix="bridge-script-policy-")) / "operations.jsonl"
    obj = bpy.data.objects.new("ScriptPolicyProbe", None)
    bpy.context.scene.collection.objects.link(obj)
    cases = [({}, False), ({"no_undo": True}, True), ({"read_only": True}, True),
             ({"read_only": True, "no_undo": True}, True)]
    for index, (flags, skip_undo) in enumerate(cases):
        result = call_tool("execute_bpy_script", {
            "code": "import bpy\nbpy.data.objects['ScriptPolicyProbe'].location.x += 1",
            "diff_scope": ["SomeOtherObject"],
            **flags,
        })
        data = result["structuredContent"]
        assert data["success"] is True, data
        assert obj.location.x == index + 1, "Arbitrary bpy still permits mutation"
        assert data.get("read_only_enforced") is False, data
        assert data.get("read_only") is flags.get("read_only", False), data
        assert data.get("no_undo") is skip_undo, data
        assert data.get("undo_policy") == ("skip" if skip_undo else "checkpoint"), data
        assert not skip_undo or data["undo_pushed"] is False, data
        assert data.get("changes_detected") is True, "Scope must not hide mutation evidence"
        assert data["objects_modified"] == [] and data["out_of_scope"]["modified"] == 1, data
        records, total = operations._read()
        assert total == index + 1, ("All arbitrary Python calls must be logged", total, str(operations.LOG_PATH))
        assert records[-1]["tool"] == "execute_bpy_script", records[-1]

    result = call_tool("execute_bpy_script", {
        "code": "import bpy\nbpy.data.objects['ScriptPolicyProbe'].location.y += 1\nraise ValueError('probe')",
        "no_undo": True,
    })
    assert result["structuredContent"]["success"] is False, result
    assert result["structuredContent"]["changes_detected"] is True, result
    records, total = operations._read()
    assert total == 5 and records[-1]["status"] == "error", records
    assert records[-1]["objects"] == ["ScriptPolicyProbe"], records[-1]
    assert "bpy.data.objects" not in operations.LOG_PATH.read_text(encoding="utf-8")
    print(json.dumps({"cases": len(cases), "records": total, "log_path": str(operations.LOG_PATH)}))
    print("SCRIPT_POLICY_OK")


if __name__ == "__main__":
    main()

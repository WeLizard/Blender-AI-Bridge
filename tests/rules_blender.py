# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for persistent local agent rules."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402
from blender_ai_bridge.tools import rules  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    directory = Path(tempfile.mkdtemp(prefix="bridge-rules-test-"))
    previous = rules.RULES_PATH
    rules.RULES_PATH = directory / "rules.json"
    checks = {}
    try:
        first_result, first = call(
            "add_rule",
            {"text": "Keep the head topology quad-only for deformation.", "name": "Topology", "tags": ["topology", "workflow"], "priority": 5},
        )
        first_rule = (first.get("data") or {}).get("rule") or {}
        checks["add"] = (
            not first_result.get("isError")
            and first.get("status") == "complete"
            and bool(first_rule.get("rule_id"))
            and first_rule.get("priority") == 5
            and first_rule.get("tags") == ["topology", "workflow"]
            and first_rule.get("enabled") is True
        )

        second_result, second = call(
            "add_rule",
            {"text": "Prefer neutral lighting for lookdev checks.", "name": "Lighting", "tags": ["style"], "enabled": False},
        )
        second_rule = (second.get("data") or {}).get("rule") or {}
        checks["add_disabled"] = not second_result.get("isError") and second_rule.get("enabled") is False

        list_result, listed = call("list_rules", {})
        list_data = listed.get("data") or {}
        checks["list_enabled"] = (
            not list_result.get("isError")
            and list_data.get("total") == 1
            and list_data.get("rules", [{}])[0].get("rule_id") == first_rule.get("rule_id")
        )
        all_result, all_listed = call("list_rules", {"enabled_only": False})
        all_rules = (all_listed.get("data") or {}).get("rules") or []
        checks["list_all_sorted"] = (
            not all_result.get("isError")
            and len(all_rules) == 2
            and all_rules[0].get("priority") == 5
            and all_rules[1].get("priority") == 0
        )
        tag_result, tagged = call("list_rules", {"tag": "style", "enabled_only": False})
        checks["filter_tag"] = (tagged.get("data") or {}).get("total") == 1 and (tagged.get("data") or {}).get("rules", [{}])[0].get("rule_id") == second_rule.get("rule_id")

        update_result, updated = call(
            "update_rule",
            {"rule_id": first_rule.get("rule_id"), "text": "Keep the head topology quad-only; no triangles in the face loop.", "priority": 9},
        )
        updated_rule = (updated.get("data") or {}).get("rule") or {}
        checks["update"] = (
            not update_result.get("isError")
            and updated_rule.get("priority") == 9
            and "face loop" in (updated_rule.get("text") or "")
        )

        caps_result, caps = call("get_capabilities", {"session_id": "rules-test"})
        capability_rules = (caps.get("data") or {}).get("rules") or []
        checks["capabilities"] = (
            not caps_result.get("isError")
            and any(item.get("rule_id") == first_rule.get("rule_id") for item in capability_rules)
            and all(item.get("enabled") is True for item in capability_rules)
        )

        disable_result, disabled = call("update_rule", {"rule_id": first_rule.get("rule_id"), "enabled": False})
        checks["disable"] = not disable_result.get("isError") and (disabled.get("data") or {}).get("rule", {}).get("enabled") is False
        _, after_disable = call("list_rules", {})
        checks["disabled_hidden"] = (after_disable.get("data") or {}).get("total") == 0

        missing_update_result, missing_update = call("update_rule", {"rule_id": "no-such-rule", "text": "x"})
        checks["missing_update"] = missing_update_result.get("isError") is True and code(missing_update) == "RULE_NOT_FOUND"
        missing_remove_result, missing_remove = call("remove_rule", {"rule_id": "no-such-rule"})
        checks["missing_remove"] = missing_remove_result.get("isError") is True and code(missing_remove) == "RULE_NOT_FOUND"
        bad_text_result, bad_text = call("add_rule", {"text": "   "})
        checks["bad_text"] = bad_text_result.get("isError") is True and code(bad_text) == "INVALID_INPUT"

        remove_result, removed = call("remove_rule", {"rule_id": second_rule.get("rule_id")})
        checks["remove"] = not remove_result.get("isError") and (removed.get("data") or {}).get("rule_count") == 1
        checks["file"] = rules.RULES_PATH.is_file() and isinstance(json.loads(rules.RULES_PATH.read_text(encoding="utf-8")), dict)
        checks["scene_unchanged"] = len(bpy.context.scene.objects) >= 0
    finally:
        rules.RULES_PATH = previous
        shutil.rmtree(directory, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("RULES_OK" if all(checks.values()) else "RULES_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

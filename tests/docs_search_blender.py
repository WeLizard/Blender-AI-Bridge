# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for bundled documentation search."""

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

from blender_ai_bridge.tools import call_tool  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    checks = {}
    result, envelope = call("search_documentation", {"query": "MCP tasks", "limit": 5})
    data = envelope.get("data") or {}
    matches = data.get("matches") or []
    checks["mcp_tasks"] = (
        not result.get("isError")
        and envelope.get("status") == "complete"
        and data.get("local_only") is True
        and data.get("match_mode") in {"all_terms", "any_term"}
        and Path(str(data.get("docs_root") or "")).is_dir()
        and data.get("total_matches", 0) >= 1
        and bool(matches)
        and any(match.get("file") in {"PARITY.md", "GUIDE.md", "KNOWN_GAPS.md", "PROJECT_README.md"} for match in matches)
        and all(match.get("line", 0) >= 1 and match.get("snippet") and match.get("score", 0) > 0 for match in matches)
    )

    preview_result, preview_envelope = call("search_documentation", {"query": "asset preview", "limit": 5})
    preview_matches = (preview_envelope.get("data") or {}).get("matches") or []
    checks["asset_preview"] = (
        not preview_result.get("isError")
        and bool(preview_matches)
        and any("preview" in (match.get("snippet") or "").casefold() for match in preview_matches)
        and any(match.get("file") in {"PARITY.md", "KNOWN_GAPS.md", "GUIDE.md", "PROJECT_README.md"} for match in preview_matches)
    )

    paint_result, paint_envelope = call("search_documentation", {"query": "paint project", "limit": 5})
    paint_matches = (paint_envelope.get("data") or {}).get("matches") or []
    checks["paint_project"] = (
        not paint_result.get("isError")
        and bool(paint_matches)
        and any("paint" in (match.get("snippet") or "").casefold() and "project" in (match.get("snippet") or "").casefold() for match in paint_matches)
    )

    none_result, none_envelope = call("search_documentation", {"query": "zzzznotfound", "limit": 5})
    checks["no_match"] = (
        not none_result.get("isError")
        and (none_envelope.get("data") or {}).get("total_matches") == 0
        and (none_envelope.get("data") or {}).get("matches") == []
    )

    empty_result, empty = call("search_documentation", {"query": ""})
    checks["empty"] = empty_result.get("isError") is True and code(empty) == "INVALID_INPUT"

    limited_result, limited_envelope = call("search_documentation", {"query": "asset", "limit": 2})
    checks["limit"] = (
        not limited_result.get("isError")
        and (limited_envelope.get("data") or {}).get("count", 99) <= 2
        and len((limited_envelope.get("data") or {}).get("matches") or []) <= 2
    )

    overlong_result, overlong = call("search_documentation", {"query": "x" * 201})
    checks["overlong"] = overlong_result.get("isError") is True and code(overlong) == "INVALID_INPUT"

    print(json.dumps({"checks": checks}, indent=2))
    print("DOCS_SEARCH_OK" if all(checks.values()) else "DOCS_SEARCH_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

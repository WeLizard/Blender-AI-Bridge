# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent local agent rules for this bridge installation.

Rules are plain text instructions. The bridge stores and exposes them; the MCP
client/agent decides when to apply them.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .contract import _error, _request, _result
from .vision_contract import envelope

RULES_PATH = Path.home() / ".blender-ai-bridge" / "rules.json"
MAX_RULES = 500
MAX_TEXT = 4000
MAX_TAGS = 20


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read():
    if not RULES_PATH.is_file():
        return []
    try:
        data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rules = data.get("rules") if isinstance(data, dict) else None
    return rules if isinstance(rules, list) else []


def _write(rules):
    RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = RULES_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"version": 1, "rules": rules}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, RULES_PATH)


def _tags(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("tags must be an array of strings")
    tags = []
    for item in value:
        tag = str(item).strip()[:40]
        if tag and tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise ValueError(f"at most {MAX_TAGS} tags are allowed")
    return tags


def _text(value):
    text = str(value or "").strip()
    if not text:
        raise ValueError("text is required")
    if len(text) > MAX_TEXT:
        raise ValueError(f"text is limited to {MAX_TEXT} characters")
    return text


def _public(rule, include_text=True):
    entry = {
        "rule_id": rule.get("rule_id"),
        "name": rule.get("name"),
        "tags": list(rule.get("tags") or []),
        "priority": int(rule.get("priority") or 0),
        "enabled": bool(rule.get("enabled", True)),
        "created_at": rule.get("created_at"),
        "updated_at": rule.get("updated_at"),
    }
    if include_text:
        entry["text"] = rule.get("text")
    return entry


def add_rule(text, name="", tags=None, priority=0, enabled=True):
    request_id = _request()
    try:
        rule_text = _text(text)
        rule_tags = _tags(tags)
        priority = max(-100, min(int(priority), 100))
    except (TypeError, ValueError) as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    rules = _read()
    if len(rules) >= MAX_RULES:
        return _error("CAPABILITY_UNAVAILABLE", f"Rule store is limited to {MAX_RULES} rules", {"count": len(rules)}, request_id)
    now = _now()
    rule = {
        "rule_id": uuid.uuid4().hex[:12],
        "name": str(name or "").strip()[:80] or rule_text[:48],
        "text": rule_text,
        "tags": rule_tags,
        "priority": priority,
        "enabled": bool(enabled),
        "created_at": now,
        "updated_at": now,
    }
    rules.append(rule)
    try:
        _write(rules)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write rules: {type(exc).__name__}: {exc}", {}, request_id)
    return _result(envelope(request_id, "complete", {"rule": _public(rule), "rule_count": len(rules), "path": str(RULES_PATH)}, []))


def list_rules(limit=50, tag="", enabled_only=True):
    request_id = _request()
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        return _error("INVALID_INPUT", "limit must be an integer", {}, request_id)
    tag = str(tag or "").strip()
    rules = [
        rule for rule in _read()
        if (not enabled_only or rule.get("enabled", True)) and (not tag or tag in (rule.get("tags") or []))
    ]
    rules.sort(key=lambda rule: (-int(rule.get("priority") or 0), rule.get("created_at") or ""))
    data = {
        "count": len(rules[:limit]),
        "total": len(rules),
        "truncated": len(rules) > limit,
        "rules": [_public(rule) for rule in rules[:limit]],
        "path": str(RULES_PATH),
        "note": "Local stored instructions; the client agent decides when to apply them.",
    }
    return _result(envelope(request_id, "complete", data, []))


def update_rule(rule_id, text=None, name=None, tags=None, priority=None, enabled=None):
    request_id = _request()
    rules = _read()
    rule = next((item for item in rules if item.get("rule_id") == str(rule_id)), None)
    if rule is None:
        return _error("RULE_NOT_FOUND", f"Rule '{rule_id}' not found", {}, request_id)
    if text is None and name is None and tags is None and priority is None and enabled is None:
        return _error("INVALID_INPUT", "Provide text, name, tags, priority or enabled", {}, request_id)
    if text is not None:
        try:
            rule["text"] = _text(text)
        except ValueError as exc:
            return _error("INVALID_INPUT", str(exc), {}, request_id)
    if name is not None:
        rule["name"] = str(name or "").strip()[:80] or rule.get("name") or rule["text"][:48]
    if tags is not None:
        try:
            rule["tags"] = _tags(tags)
        except ValueError as exc:
            return _error("INVALID_INPUT", str(exc), {}, request_id)
    if priority is not None:
        try:
            rule["priority"] = max(-100, min(int(priority), 100))
        except (TypeError, ValueError):
            return _error("INVALID_INPUT", "priority must be an integer", {}, request_id)
    if enabled is not None:
        rule["enabled"] = bool(enabled)
    rule["updated_at"] = _now()
    try:
        _write(rules)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write rules: {type(exc).__name__}: {exc}", {}, request_id)
    return _result(envelope(request_id, "complete", {"rule": _public(rule), "rule_count": len(rules), "path": str(RULES_PATH)}, []))


def remove_rule(rule_id):
    request_id = _request()
    rules = _read()
    remaining = [item for item in rules if item.get("rule_id") != str(rule_id)]
    if len(remaining) == len(rules):
        return _error("RULE_NOT_FOUND", f"Rule '{rule_id}' not found", {}, request_id)
    rule = next(item for item in rules if item.get("rule_id") == str(rule_id))
    try:
        _write(remaining)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write rules: {type(exc).__name__}: {exc}", {}, request_id)
    return _result(envelope(request_id, "complete", {"removed": _public(rule), "rule_count": len(remaining), "path": str(RULES_PATH)}, []))


def active_rules(limit=20):
    rules = [rule for rule in _read() if rule.get("enabled", True)]
    rules.sort(key=lambda rule: (-int(rule.get("priority") or 0), rule.get("created_at") or ""))
    return [_public(rule) for rule in rules[: max(1, min(int(limit), 100))]]


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "add_rule": {
        "fn": add_rule,
        "description": "Add a persistent local agent rule (plain text instruction) with optional tags, priority and enabled state. Stored in the bridge config folder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT},
                "name": {"type": "string", "default": ""},
                "tags": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_TAGS, "default": []},
                "priority": {"type": "integer", "minimum": -100, "maximum": 100, "default": 0},
                "enabled": {"type": "boolean", "default": True},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "list_rules": {
        "fn": list_rules,
        "description": "List persistent local agent rules, highest priority first, filtered by tag and enabled state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "tag": {"type": "string", "default": ""},
                "enabled_only": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "update_rule": {
        "fn": update_rule,
        "description": "Update a persistent local agent rule's text, name, tags, priority or enabled state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rule_id": {"type": "string", "minLength": 1},
                "text": {"type": ["string", "null"], "maxLength": MAX_TEXT},
                "name": {"type": ["string", "null"]},
                "tags": {"type": ["array", "null"], "items": {"type": "string"}, "maxItems": MAX_TAGS},
                "priority": {"type": ["integer", "null"], "minimum": -100, "maximum": 100},
                "enabled": {"type": ["boolean", "null"]},
            },
            "required": ["rule_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "remove_rule": {
        "fn": remove_rule,
        "description": "Remove a persistent local agent rule by id.",
        "inputSchema": {
            "type": "object",
            "properties": {"rule_id": {"type": "string", "minLength": 1}},
            "required": ["rule_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
}

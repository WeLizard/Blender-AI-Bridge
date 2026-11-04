# SPDX-License-Identifier: GPL-3.0-or-later
"""Small JSON Schema subset validator for tool arguments (standard library only)."""

from __future__ import annotations

import json
import math


def _is_type(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and (not isinstance(value, float) or math.isfinite(value)))
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _matches(value, schema):
    if not isinstance(value, dict):
        return False
    if any(key not in value for key in schema.get("required", [])):
        return False
    for key, rule in (schema.get("properties") or {}).items():
        if key not in value:
            continue
        if "const" in rule and value[key] != rule["const"]:
            return False
        if "enum" in rule and value[key] not in rule["enum"]:
            return False
        if isinstance(value[key], dict) and ("properties" in rule or "required" in rule):
            if not _matches(value[key], rule):
                return False
    return True


def validate(value, schema, path="", errors=None):
    errors = errors if errors is not None else []
    if not isinstance(schema, dict):
        return errors

    expected = schema.get("type")
    if expected is not None:
        options = expected if isinstance(expected, list) else [expected]
        if not any(_is_type(value, option) for option in options):
            errors.append({"path": path or "$", "error": "type", "expected": options, "actual": type(value).__name__})
            return errors

    if "const" in schema and value != schema["const"]:
        errors.append({"path": path or "$", "error": "const", "expected": schema["const"], "actual": value})
    if "enum" in schema and value not in schema["enum"]:
        errors.append({"path": path or "$", "error": "enum", "expected": schema["enum"], "actual": value})

    if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
        errors.append({"path": path or "$", "error": "minLength", "expected": schema["minLength"], "actual": len(value)})
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append({"path": path or "$", "error": "minimum", "expected": schema["minimum"], "actual": value})
        if "maximum" in schema and value > schema["maximum"]:
            errors.append({"path": path or "$", "error": "maximum", "expected": schema["maximum"], "actual": value})
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errors.append(
                {"path": path or "$", "error": "exclusiveMaximum", "expected": schema["exclusiveMaximum"], "actual": value}
            )

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append({"path": path or "$", "error": "minItems", "expected": schema["minItems"], "actual": len(value)})
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append({"path": path or "$", "error": "maxItems", "expected": schema["maxItems"], "actual": len(value)})
        if schema.get("uniqueItems"):
            seen = [json.dumps(item, sort_keys=True, default=str) for item in value]
            if len(seen) != len(set(seen)):
                errors.append({"path": path or "$", "error": "uniqueItems"})
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                validate(item, item_schema, f"{path}[{index}]", errors)

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append({"path": f"{path}.{key}" if path else key, "error": "required"})
        properties = schema.get("properties") or {}
        for key, item in value.items():
            child = f"{path}.{key}" if path else key
            if key in properties:
                validate(item, properties[key], child, errors)
                continue
            additional = schema.get("additionalProperties", True)
            if additional is False:
                errors.append({"path": child, "error": "additional_property"})
            elif isinstance(additional, dict):
                validate(item, additional, child, errors)

    for rule in schema.get("allOf") or []:
        if "if" in rule:
            if _matches(value, rule["if"]):
                validate(value, rule.get("then") or {}, path, errors)
        else:
            validate(value, rule, path, errors)
    return errors

# SPDX-License-Identifier: GPL-3.0-or-later
"""Discover enabled add-ons and call their registered operators."""

from __future__ import annotations

import contextlib
import tomllib
from pathlib import Path

import bpy

from .errors import ToolError

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


def _manifest(module):
    path = getattr(module, "__path__", None)
    if not path:
        return None
    candidate = Path(path[0]) / "blender_manifest.toml"
    if not candidate.is_file():
        return None
    try:
        return tomllib.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _info(module_name):
    entry = bpy.context.preferences.addons.get(module_name)
    if entry is None:
        return None
    module = entry.module
    bl_info = getattr(module, "bl_info", None) or {}
    manifest = _manifest(module)
    name = bl_info.get("name") or (manifest or {}).get("name") or module_name.split(".")[-1]
    version = bl_info.get("version") or (manifest or {}).get("version")
    preferences = []
    if entry.preferences is not None:
        preferences = [
            prop.identifier
            for prop in entry.preferences.bl_rna.properties
            if prop.identifier != "rna_type"
        ]
    return {
        "module": module_name,
        "name": name,
        "version": version,
        "path": str(getattr(module, "__file__", "") or ""),
        "preferences": preferences,
        "preferences_count": len(preferences),
    }


def _operators_by_module():
    mapping = {}
    for type_name in dir(bpy.types):
        try:
            cls = getattr(bpy.types, type_name)
            idname = getattr(cls, "bl_idname", None)
            owner = getattr(cls, "__module__", "")
        except Exception:
            continue
        if not isinstance(idname, str) or "." not in idname:
            continue
        mapping.setdefault(owner, set()).add(idname)
    return mapping


def _operators_for(module_name, operator_map):
    found = set()
    for owner, idnames in operator_map.items():
        if owner == module_name or owner.startswith(module_name + "."):
            found.update(idnames)
    return sorted(found)


def _operator_rna(idname):
    category, _, name = idname.partition(".")
    if not category or not name:
        return None
    module = getattr(bpy.ops, category, None)
    operator = getattr(module, name, None) if module is not None else None
    if operator is None:
        return None
    try:
        return operator.get_rna_type()
    except Exception:
        return None


def _operator_summary(idname, rna):
    properties = []
    required = []
    for prop in rna.properties:
        if prop.identifier == "rna_type":
            continue
        entry = {"name": prop.identifier, "type": prop.type}
        if prop.is_required:
            required.append(prop.identifier)
        try:
            entry["default"] = prop.default if isinstance(prop.default, (str, int, float, bool)) else None
        except Exception:
            pass
        if prop.type == "ENUM":
            try:
                entry["items"] = [item.identifier for item in prop.enum_items][:30]
            except Exception:
                pass
        properties.append(entry)
    return {
        "operator": idname,
        "description": (rna.description or "")[:400],
        "properties": properties,
        "required": required,
    }


def _resolve_module(module, query):
    modules = list(bpy.context.preferences.addons.keys())
    if module:
        if module in modules:
            return module
        matches = [name for name in modules if module.lower() in name.lower()]
    else:
        needle = str(query or "").strip().lower()
        matches = [name for name in modules if needle and needle in name.lower()]
    if not matches:
        raise ToolError(f"Enabled add-on not found. Enabled: {sorted(modules)[:40]}")
    if len(matches) > 1:
        raise ToolError(f"Several add-ons match; pass a full module id: {matches[:20]}")
    return matches[0]


def list_addons(query="", include_operators=False, limit=60):
    needle = str(query or "").strip().lower()
    operator_map = _operators_by_module() if include_operators else {}
    addons = []
    for module_name in sorted(bpy.context.preferences.addons.keys()):
        info = _info(module_name)
        if info is None:
            continue
        operators = _operators_for(module_name, operator_map) if include_operators else []
        categories = sorted({idname.split(".", 1)[0] for idname in operators})
        haystack = " ".join([module_name, str(info.get("name", "")), *categories]).lower()
        if needle and needle not in haystack:
            continue
        entry = {
            **info,
            "operator_prefixes": categories,
            "operator_count": len(operators),
        }
        if include_operators:
            entry["operators"] = operators[:120]
        addons.append(entry)
    addons.sort(key=lambda item: item["module"])
    limited = addons[: max(1, min(int(limit), 200))]
    return {"count": len(addons), "addons": limited, "truncated": len(addons) > len(limited)}


def inspect_addon(module="", query="", limit=80):
    resolved = _resolve_module(module, query)
    info = _info(resolved)
    if info is None:
        raise ToolError(f"Enabled add-on '{resolved}' could not be inspected")
    operators = _operators_for(resolved, _operators_by_module())
    details = []
    for idname in operators:
        rna = _operator_rna(idname)
        if rna is not None:
            details.append(_operator_summary(idname, rna))
    details = details[: max(1, min(int(limit), 120))]
    return {
        **info,
        "operator_count": len(operators),
        "operators": details,
        "truncated": len(operators) > len(details),
        "note": "Call inspect_addon before changing anything; call_addon_operator passes only declared properties.",
    }


@contextlib.contextmanager
def _area_override(area_type):
    if not area_type:
        yield
        return
    window = getattr(bpy.context, "window", None)
    if window is None:
        raise ToolError("area_type requires an interactive Blender window")
    area = next((item for item in window.screen.areas if item.type == area_type), None)
    if area is None:
        available = sorted({item.type for item in window.screen.areas})
        raise ToolError(f"No {area_type} area is open; available: {available}")
    region = next((item for item in area.regions if item.type == "WINDOW"), None)
    if region is None:
        raise ToolError(f"{area_type} has no WINDOW region")
    with bpy.context.temp_override(window=window, area=area, region=region):
        yield


def call_addon_operator(operator, arguments=None, area_type=""):
    idname = str(operator or "").strip()
    if idname.startswith("bpy.ops."):
        idname = idname[len("bpy.ops."):]
    category, _, name = idname.partition(".")
    if not category or not name:
        raise ToolError("operator must look like 'category.operator'")
    module = getattr(bpy.ops, category, None)
    function = getattr(module, name, None) if module is not None else None
    if function is None:
        raise ToolError(f"Operator '{idname}' is not registered")
    rna = function.get_rna_type()
    declared = {prop.identifier for prop in rna.properties if prop.identifier != "rna_type"}
    arguments = arguments or {}
    if not isinstance(arguments, dict):
        raise ToolError("arguments must be an object")
    unknown = [key for key in arguments if key not in declared]
    if unknown:
        raise ToolError(f"Unknown arguments {unknown}; declared: {sorted(declared)}")
    required = [prop.identifier for prop in rna.properties if prop.is_required and prop.identifier != "rna_type"]
    missing = [key for key in required if key not in arguments]
    if missing:
        raise ToolError(f"Missing required arguments: {missing}")
    with _area_override(area_type):
        result = function(**arguments)
    return {
        "operator": idname,
        "result": sorted(result) if isinstance(result, (set, frozenset)) else str(result),
        "arguments": arguments,
        "area_type": area_type or None,
        "scene_revision": _revision(),
    }


def _revision():
    try:
        from .render import _scene_revision

        return _scene_revision()
    except Exception:
        return None


TOOLS = {
    "list_addons": {
        "fn": list_addons,
        "description": (
            "List enabled add-ons and extensions with module ids, names, versions, preference keys and operator "
            "prefixes. Set include_operators=true for operator ids. Use this before driving an installed add-on "
            "such as RigStudio or Auto-Rig Pro."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "include_operators": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 60, "minimum": 1, "maximum": 200},
            },
        },
        "annotations": READ_ONLY,
    },
    "inspect_addon": {
        "fn": inspect_addon,
        "description": (
            "Describe one enabled add-on: its registered operators, descriptions, declared properties, required "
            "arguments and preference keys. Read-only; always call before call_addon_operator."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "module": {"type": "string", "default": ""},
                "query": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 80, "minimum": 1, "maximum": 120},
            },
        },
        "annotations": READ_ONLY,
    },
    "call_addon_operator": {
        "fn": call_addon_operator,
        "description": (
            "Call a registered add-on operator with declared arguments only. Optional area_type borrows an open "
            "editor (VIEW_3D, TEXT_EDITOR, ...) for operators that need that context. The operation is not "
            "sandboxed and may change the scene; inspect_addon and the user's approval come first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "operator": {"type": "string"},
                "arguments": {"type": "object", "additionalProperties": True, "default": {}},
                "area_type": {"type": "string", "default": ""},
            },
            "required": ["operator"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
}

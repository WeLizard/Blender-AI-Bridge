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


SECRET_WORDS = ("key", "token", "secret", "password", "passwd", "credential", "auth")
MAX_DOC_CHARS = 6000
MAX_PREF_STRING = 400
MAX_PREF_VALUES = 120


def _installed_modules():
    """Every installed add-on/extension module (enabled or not) as {module name: module}."""
    import addon_utils
    found = {}
    try:
        for module in addon_utils.modules(refresh=False):
            found[module.__name__] = module
    except Exception:
        pass
    return found


def _installed_info(module_name, module):
    bl_info = getattr(module, "bl_info", None) or {}
    manifest = _manifest(module)
    return {
        "module": module_name,
        "name": bl_info.get("name") or (manifest or {}).get("name") or module_name.split(".")[-1],
        "version": bl_info.get("version") or (manifest or {}).get("version"),
        "path": str(getattr(module, "__file__", "") or ""),
        "enabled": False,
        "preferences": [],
        "preferences_count": 0,
    }


def _is_secret(prop):
    name = prop.identifier.lower()
    return getattr(prop, "subtype", "") == "PASSWORD" or any(word in name for word in SECRET_WORDS)


def _pref_value(prefs, prop):
    if _is_secret(prop):
        return {"redacted": True, "set": bool(getattr(prefs, prop.identifier, None))}
    value = getattr(prefs, prop.identifier)
    if prop.type in {"BOOLEAN", "INT", "FLOAT"} and getattr(prop, "array_length", 0):
        return [round(v, 6) if isinstance(v, float) else v for v in value]
    if prop.type == "FLOAT":
        return round(float(value), 6)
    if prop.type in {"BOOLEAN", "INT"}:
        return value
    if prop.type == "STRING":
        text = str(value)
        return text if len(text) <= MAX_PREF_STRING else text[:MAX_PREF_STRING] + "…"
    if prop.type == "ENUM":
        return sorted(value) if isinstance(value, (set, frozenset)) else value
    if prop.type == "POINTER":
        return None if value is None else getattr(value, "name", str(type(value)))
    if prop.type == "COLLECTION":
        return {"count": len(value)}
    return str(value)[:MAX_PREF_STRING]


def _preference_values(entry):
    prefs = entry.preferences
    if prefs is None:
        return {}
    values = {}
    for prop in prefs.bl_rna.properties:
        if prop.identifier == "rna_type" or len(values) >= MAX_PREF_VALUES:
            continue
        try:
            values[prop.identifier] = _pref_value(prefs, prop)
        except Exception as exc:
            values[prop.identifier] = {"unreadable": type(exc).__name__}
    return values


def _docs(module):
    """Bounded docs for an add-on: module docstring, bl_info/manifest texts, README next to the package."""
    out = {}
    doc = (getattr(module, "__doc__", None) or "").strip()
    if doc:
        out["docstring"] = doc[:2000]
    bl_info = getattr(module, "bl_info", None) or {}
    manifest = _manifest(module) or {}
    for key in ("description", "doc_url", "wiki_url", "tracker_url", "location"):
        if bl_info.get(key):
            out[key] = str(bl_info[key])[:400]
    for key in ("tagline", "website"):
        if manifest.get(key):
            out[key] = str(manifest[key])[:400]
    path = getattr(module, "__path__", None)
    base = Path(path[0]) if path else Path(getattr(module, "__file__", "") or ".").parent
    for name in ("README.md", "README.rst", "README.txt", "README", "readme.md", "Readme.md"):
        candidate = base / name
        if candidate.is_file():
            try:
                text = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out["readme_file"] = name
            out["readme"] = text[:MAX_DOC_CHARS]
            out["readme_truncated"] = len(text) > MAX_DOC_CHARS
            break
    return out


def _info(module_name):
    entry = bpy.context.preferences.addons.get(module_name)
    if entry is None:
        return None
    module = entry.module
    if isinstance(module, str):
        import sys
        module = sys.modules.get(module_name)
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
        "enabled": True,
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


def list_addons(query="", include_operators=False, limit=60, include_disabled=False):
    needle = str(query or "").strip().lower()
    operator_map = _operators_by_module() if include_operators else {}
    addons = []
    enabled = set(bpy.context.preferences.addons.keys())
    installed = _installed_modules() if include_disabled else {}
    for module_name in sorted(enabled | set(installed)):
        if module_name in enabled:
            info = _info(module_name)
        else:
            info = _installed_info(module_name, installed[module_name])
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
    import sys
    entry = bpy.context.preferences.addons.get(resolved)
    return {
        **info,
        "preference_values": _preference_values(entry) if entry is not None else {},
        "docs": _docs(sys.modules.get(resolved)) if sys.modules.get(resolved) else {},
        "operator_count": len(operators),
        "operators": details,
        "truncated": len(operators) > len(details),
        "note": (
            "Call inspect_addon before changing anything; call_addon_operator passes only declared properties. "
            "Preference values whose name looks like a key/token/secret/password are redacted."
        ),
    }


def set_addon_preferences(module, values, confirm=False):
    """Write add-on preference values. Refuses without confirm=true; secrets cannot be written."""
    from .. import prefs as bridge_prefs
    own = bridge_prefs.PACKAGE
    if str(module or "") in (own, own.rsplit(".", 1)[-1]):
        raise ToolError("The bridge's own preferences are the owner's trust settings; ask the owner to change them")
    resolved = _resolve_module(module, "")
    if resolved == own:
        raise ToolError("The bridge's own preferences are the owner's trust settings; ask the owner to change them")
    entry = bpy.context.preferences.addons.get(resolved)
    prefs = entry.preferences if entry is not None else None
    if prefs is None:
        raise ToolError(f"Add-on '{resolved}' has no preferences")
    if not isinstance(values, dict) or not values:
        raise ToolError("values must be a non-empty object")
    props = {prop.identifier: prop for prop in prefs.bl_rna.properties if prop.identifier != "rna_type"}
    unknown = sorted(set(values) - set(props))
    if unknown:
        raise ToolError(f"Unknown preference keys {unknown}; declared: {sorted(props)[:80]}")
    blocked = sorted(key for key in values if props[key].is_readonly or _is_secret(props[key]))
    if blocked:
        raise ToolError(f"Preferences {blocked} are read-only or secret; ask the owner to set them in the UI")
    before = {key: _pref_value(prefs, props[key]) for key in values}
    if not confirm:
        return {"module": resolved, "applied": False, "confirm_required": True, "current": before,
                "requested": values, "note": "Nothing written. Repeat with confirm=true after the owner agrees."}
    for key, value in values.items():
        try:
            setattr(prefs, key, value)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ToolError(f"Cannot set '{key}': {exc}") from exc
    after = {key: _pref_value(prefs, props[key]) for key in values}
    return {"module": resolved, "applied": True, "before": before, "after": after,
            "note": "Preferences change in memory; Blender persists them when it saves user preferences."}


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


def call_addon_operator(operator, arguments=None, area_type="", label="", no_undo=False):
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
    from . import script
    # Same contract as execute_bpy_script: an undo checkpoint before the call and a bounded diff after.
    undo_pushed = False if no_undo else script._push_undo(label or f"call {idname}")
    before = script._snapshot()
    with _area_override(area_type):
        result = function(**arguments)
    diff = script._diff(before, script._snapshot())
    return {
        "operator": idname,
        "result": sorted(result) if isinstance(result, (set, frozenset)) else str(result),
        "arguments": arguments,
        "area_type": area_type or None,
        "undo_pushed": undo_pushed,
        "undo_policy": "skip" if no_undo else "checkpoint",
        "diff": diff,
        "changes_detected": any(diff[key] for key in ("created_count", "removed_count", "modified_count", "scene_changes")),
        "scene_revision": _revision(),
        "note": "The diff is bounded (objects, transforms, modifiers, mesh/UV hashes); false is not proof of no change.",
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
            "List enabled add-ons and extensions with module ids, names, versions, enabled flag, preference keys "
            "and operator prefixes. Set include_operators=true for operator ids and include_disabled=true to also "
            "see installed but disabled add-ons (enabled=false; enabling stays the owner's action). Use this before "
            "driving an installed add-on such as RigStudio or Auto-Rig Pro."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "include_operators": {"type": "boolean", "default": False},
                "include_disabled": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 60, "minimum": 1, "maximum": 200},
            },
        },
        "annotations": READ_ONLY,
    },
    "inspect_addon": {
        "fn": inspect_addon,
        "description": (
            "Describe one enabled add-on: its registered operators, descriptions, declared properties, required "
            "arguments, current preference values (secret-looking keys redacted) and bounded docs (module "
            "docstring, bl_info/manifest texts, README). Read-only; always call before call_addon_operator."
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
    "set_addon_preferences": {
        "fn": set_addon_preferences,
        "description": (
            "Change preference values of an enabled add-on. Without confirm=true nothing is written: the reply "
            "shows current vs requested values for the owner to approve. Read-only and secret-looking keys "
            "(key/token/secret/password) are refused. Values persist only when Blender saves user preferences."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "module": {"type": "string"},
                "values": {"type": "object", "additionalProperties": True},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["module", "values"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "call_addon_operator": {
        "fn": call_addon_operator,
        "description": (
            "Call a registered add-on operator with declared arguments only. Optional area_type borrows an open "
            "editor (VIEW_3D, TEXT_EDITOR, ...) for operators that need that context. Pushes an undo checkpoint "
            "(label; skip with no_undo) and returns the same bounded diff as execute_bpy_script; recorded in "
            "operation history. The operation is not sandboxed and may change the scene; inspect_addon and the "
            "user's approval come first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "operator": {"type": "string"},
                "arguments": {"type": "object", "additionalProperties": True, "default": {}},
                "area_type": {"type": "string", "default": ""},
                "label": {"type": "string", "default": ""},
                "no_undo": {"type": "boolean", "default": False},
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

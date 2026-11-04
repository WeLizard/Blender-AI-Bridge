# SPDX-License-Identifier: GPL-3.0-or-later
"""Live RNA/API introspection for the running Blender.

Models remember older bpy APIs; ask the running Blender instead of guessing.
The notes below are version-specific facts checked against Blender 5.2.
"""

from __future__ import annotations

import difflib
import re

import bpy

from .errors import ToolError

MAX_PROPERTIES = 120
MAX_FUNCTIONS = 60
MAX_RESULTS = 40
MAX_NOTE_CHARS = 1800

NOTES = {
    "Action": (
        "Blender 5.x actions are layered and slotted; there is no action.fcurves. "
        "Read an object's curves through its slot:\n"
        "  slot = obj.animation_data.action_slot\n"
        "  action = obj.animation_data.action\n"
        "  bag = action.layers[0].strips[0].channelbag(slot)\n"
        "  for fcurve in bag.fcurves: ...\n"
        "obj.keyframe_insert('location', frame=1) creates the action, slot, layer and strip as needed."
    ),
    "NodeTree": (
        "Group sockets live on the interface, not on tree.inputs/outputs:\n"
        "  tree.interface.new_socket('Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')\n"
        "  tree.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')\n"
        "Add NodeGroupInput/NodeGroupOutput nodes and link them; do not append to tree.inputs."
    ),
    "ImageFormatSettings": (
        "In Blender 5.2 file_format depends on media_type. For a still:\n"
        "  r.image_settings.media_type = 'IMAGE'\n"
        "  r.image_settings.file_format = 'PNG'\n"
        "For MP4, when bpy.app.ffmpeg.supported:\n"
        "  r.image_settings.media_type = 'VIDEO'\n"
        "  r.image_settings.file_format = 'FFMPEG'\n"
        "  r.ffmpeg.format = 'MPEG4'; r.ffmpeg.codec = 'H264'"
    ),
    "Paths": (
        "Exporters and open() do not expand Blender's // prefix. Pass "
        "bpy.path.abspath('//name.glb'); it requires the .blend to be saved."
    ),
    "Object.to_mesh": (
        "Object.to_mesh() is blocked in the script sandbox. Read evaluated geometry with "
        "depsgraph = bpy.context.evaluated_depsgraph_get(); "
        "mesh = obj.evaluated_get(depsgraph).to_mesh(); ...; obj.evaluated_get(depsgraph).to_mesh_clear()."
    ),
}

_OPERATORS = None
_TYPES = None


def _operator_index():
    global _OPERATORS
    if _OPERATORS is not None:
        return _OPERATORS
    rows = []
    for category in dir(bpy.ops):
        if category.startswith("_") or category == "rna_type":
            continue
        try:
            module = getattr(bpy.ops, category)
        except Exception:
            continue
        for name in dir(module):
            if name.startswith("_") or name == "rna_type":
                continue
            rows.append((f"bpy.ops.{category}.{name}", category, name))
    _OPERATORS = sorted(rows)
    return _OPERATORS


def _type_index():
    global _TYPES
    if _TYPES is None:
        _TYPES = sorted(name for name in dir(bpy.types) if not name.startswith("_"))
    return _TYPES


def _plain(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    try:
        return list(value)
    except TypeError:
        return str(value)[:120]


def _prop(prop):
    item = {
        "name": prop.identifier,
        "type": prop.type,
        "readonly": bool(prop.is_readonly),
        "description": (prop.description or "")[:300],
    }
    if getattr(prop, "array_length", 0):
        item["array_length"] = prop.array_length
    try:
        item["default"] = _plain(prop.default)
    except Exception:
        pass
    if prop.type == "ENUM":
        try:
            item["items"] = [entry.identifier for entry in prop.enum_items][:60]
        except Exception:
            pass
    return item


def _notes_for(text):
    lowered = text.lower()
    matched = []
    for key, note in NOTES.items():
        haystack = (key + " " + note).lower()
        if not text or key.lower() in lowered or any(word in haystack for word in re.findall(r"[a-z_]{4,}", lowered)):
            matched.append({"key": key, "note": note[:MAX_NOTE_CHARS]})
    return matched


def _operator(path):
    short = path.strip()
    if short.startswith("bpy.ops."):
        short = short[len("bpy.ops."):]
    parts = short.split(".")
    if len(parts) != 2:
        raise ToolError("Operator path must look like bpy.ops.mesh.primitive_cube_add")
    category, name = parts
    module = getattr(bpy.ops, category, None)
    operator = getattr(module, name, None) if module is not None else None
    if operator is None:
        raise ToolError(f"Operator '{path}' not found")
    rna = operator.get_rna_type()
    properties = [_prop(prop) for prop in rna.properties if prop.identifier != "rna_type"]
    return {
        "kind": "operator",
        "path": f"bpy.ops.{category}.{name}",
        "description": (rna.description or "")[:800],
        "properties": properties[:MAX_PROPERTIES],
        "property_count": len(properties),
        "notes": _notes_for(name),
    }


def _type(path):
    short = path.strip()
    if short.startswith("bpy.types."):
        short = short[len("bpy.types."):]
    parts = short.split(".")
    name = parts[0]
    cls = getattr(bpy.types, name, None)
    rna = getattr(cls, "bl_rna", None) if cls is not None else None
    if rna is None:
        raise ToolError(f"RNA type '{name}' not found")
    if len(parts) > 1:
        prop_name = parts[1]
        prop = rna.properties.get(prop_name)
        if prop is None:
            raise ToolError(f"'{name}' has no property '{prop_name}'")
        return {"kind": "property", "path": f"{name}.{prop_name}", "property": _prop(prop)}
    properties = [_prop(prop) for prop in rna.properties if prop.identifier != "rna_type"]
    functions = []
    for function in rna.functions:
        functions.append(
            {
                "name": function.identifier,
                "description": (function.description or "")[:200],
                "parameters": [
                    {"name": parameter.identifier, "type": parameter.type}
                    for parameter in function.parameters
                ][:30],
            }
        )
    return {
        "kind": "type",
        "path": f"bpy.types.{rna.identifier}",
        "description": (rna.description or "")[:800],
        "base": rna.base.identifier if rna.base else None,
        "properties": properties[:MAX_PROPERTIES],
        "property_count": len(properties),
        "functions": functions[:MAX_FUNCTIONS],
        "function_count": len(functions),
        "notes": _notes_for(name),
    }


def _score(candidate, needle):
    lowered = candidate.lower()
    if lowered == needle:
        return 100
    if lowered.startswith(needle):
        return 70
    if re.search(r"[._]" + re.escape(needle), lowered):
        return 45
    if needle in lowered:
        return 25
    return 0


def _search(query):
    needle = query.strip().lower()
    if not needle:
        raise ToolError("Provide a path or a query")
    words = [word for word in re.findall(r"[a-z_][a-z0-9_]{2,}", needle)]
    results = []
    for path, category, name in _operator_index():
        score = max(_score(path, needle), _score(name, needle))
        if not score and words:
            score = max((_score(path, word) for word in words), default=0)
        if score:
            results.append((score, {"kind": "operator", "path": path, "name": name}))
    for name in _type_index():
        score = _score(name, needle)
        if not score and words:
            score = max((_score(name, word) for word in words), default=0)
        if score:
            results.append((score, {"kind": "type", "path": f"bpy.types.{name}", "name": name}))
    results.sort(key=lambda item: (-item[0], item[1]["path"]))
    seen, unique = set(), []
    for _, item in results:
        if item["path"] in seen:
            continue
        seen.add(item["path"])
        unique.append(item)
    if not unique:
        close = difflib.get_close_matches(needle, [path for path, _, _ in _operator_index()] + _type_index(), n=8)
        return {"query": query, "results": [], "suggestions": close, "notes": _notes_for(query)}
    return {"query": query, "count": len(unique), "results": unique[:MAX_RESULTS], "notes": _notes_for(query)}


def inspect_api(path="", query=""):
    path = str(path or "").strip()
    query = str(query or "").strip()
    if path:
        if path.startswith("bpy.ops.") or re.match(r"^[a-z_]+\.[a-z_]+$", path):
            try:
                return _operator(path)
            except ToolError:
                if not query:
                    raise
        try:
            return _type(path)
        except ToolError as exc:
            if not query:
                candidates = difflib.get_close_matches(path.replace("bpy.types.", ""), _type_index(), n=8)
                raise ToolError(f"{exc}. Close matches: {candidates}") from exc
    if query:
        return _search(query)
    try:
        from .render import _engine_ids

        engines = _engine_ids()
    except Exception:
        engines = [item.identifier for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
    return {
        "blender_version": bpy.app.version_string,
        "available_engines": engines,
        "operator_count": len(_operator_index()),
        "type_count": len(_type_index()),
        "notes": [{"key": key, "note": value[:MAX_NOTE_CHARS]} for key, value in NOTES.items()],
        "examples": [
            "inspect_api(path='bpy.ops.mesh.primitive_cube_add')",
            "inspect_api(path='Object.location')",
            "inspect_api(query='action fcurves')",
        ],
    }


TOOLS = {
    "inspect_api": {
        "fn": inspect_api,
        "description": (
            "Inspect the live Blender 5.2 RNA API: an operator's arguments and enums, a type's properties and "
            "functions, or search operator/type names. Includes tested notes for API changes models often miss "
            "(layered actions, node-group interfaces, image media_type, // paths)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ""},
                "query": {"type": "string", "default": ""},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
}

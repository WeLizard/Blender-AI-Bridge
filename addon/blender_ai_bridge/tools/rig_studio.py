# SPDX-License-Identifier: GPL-3.0-or-later
"""Typed main-thread handoff to RigStudio's public JSON command API."""

from __future__ import annotations

import importlib
import json
import threading

import bpy

API_VERSION = 1


def _response(payload):
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
        "structuredContent": payload,
        "isError": not payload.get("ok", False),
    }


def _error(code, message):
    return _response({"ok": False, "api_version": API_VERSION, "error": {"code": code, "message": message}})


def rig_studio_command(command):
    if threading.current_thread() is not threading.main_thread():
        return _error("thread", "RigStudio commands require Blender's main thread")
    if not isinstance(command, dict) or not isinstance(command.get("command"), str):
        return _error("schema", "command must be a RigStudio JSON command object")
    enabled = [name for name in bpy.context.preferences.addons.keys()
               if name == "rig_studio" or name.endswith(".rig_studio")]
    if len(enabled) != 1:
        return _error("addon_unavailable", "Enable exactly one RigStudio add-on instance")
    try:
        addon = importlib.import_module(enabled[0])
    except ImportError as exc:
        return _error("addon_unavailable", f"Could not import enabled RigStudio: {exc}")
    if getattr(addon, "API_VERSION", None) != API_VERSION or not callable(getattr(addon, "execute", None)):
        return _error("api_version", f"RigStudio API version {API_VERSION} is required")
    try:
        payload = addon.execute(command, bpy.context)
    except Exception as exc:
        return _error("host_error", f"{type(exc).__name__}: {exc}")
    if not isinstance(payload, dict) or not isinstance(payload.get("ok"), bool) or payload.get("api_version") != API_VERSION:
        return _error("protocol", "RigStudio returned an invalid JSON response")
    return _response(payload)


def rig_studio_contract():
    return rig_studio_command({"command": "agent.describe"})


TOOLS = {
    "rig_studio_contract": {
        "fn": rig_studio_contract,
        "description": (
            "Discover RigStudio's versioned commands, read-only/mutating classification, "
            "required token fields, evidence paths and the next incomplete action. No mutation."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    "rig_studio_command": {
        "fn": rig_studio_command,
        "description": (
            "Call RigStudio's public versioned JSON command API on Blender's main thread. "
            "Pass the entire RigStudio command, including its own revision and token fields; "
            "the full ok/result/error response is preserved. Direct API calls do not push GUI undo steps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"command": {"type": "object", "additionalProperties": True}},
            "required": ["command"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    },
}

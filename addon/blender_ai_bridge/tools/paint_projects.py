# SPDX-License-Identifier: GPL-3.0-or-later
"""Local paint-layer project presets.

A project stores the node-layer stack of a bridge-created material as JSON under
the bridge config directory, so it can be reapplied to another object. It is not
Mixar Paint and does not store image pixels; image masks reference their paths.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import bpy

from .contract import _error, _request, _result
from .material_layers import (
    MAX_LAYERS,
    _channel_entry_key,
    _channel_node_value,
    _channel_socket_name,
    _layer_channel_nodes,
    _layer_mask_nodes,
    _layer_nodes,
    _layer_normal_nodes,
    _material,
    _mix_socket,
    _principled_input_map,
    create_layered_material,
)
from .vision_contract import envelope

PAINT_PROJECTS_ROOT = Path.home() / ".blender-ai-bridge" / "paint_projects"
MAX_PROJECTS = 200
PROJECT_FORMAT = 1


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _project_name(value):
    name = str(value or "").strip()
    if not name or any(character in name for character in "/\\:*?\"<>|") or ".." in name:
        raise ValueError("project_name must be a plain name without path separators or '..'")
    name = "".join(character if (character.isalnum() or character in "._ -") else "_" for character in name).strip(" .")
    if not name:
        raise ValueError("project_name must contain letters or digits")
    return name[:64]


def _project_path(name):
    return PAINT_PROJECTS_ROOT / f"{name}.json"


def _round(value):
    return round(float(value), 6)


def _base_specs(material):
    nodes = material.node_tree.nodes
    principled = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    if principled is None:
        raise ValueError("material has no Principled BSDF")
    base_node = nodes.get("Layer Base")
    base_color = list(base_node.outputs[0].default_value) if base_node is not None else list(principled.inputs["Base Color"].default_value)
    base_channels = {}
    for socket_name, kind in _principled_input_map():
        if socket_name == "Base Color" or _channel_socket_name(socket_name) is None:
            continue
        value = principled.inputs[socket_name].default_value
        if hasattr(value, "__len__"):
            base_channels[_channel_entry_key(socket_name)] = [_round(item) for item in value]
        else:
            base_channels[_channel_entry_key(socket_name)] = _round(value)
    return {
        "base_color": [_round(value) for value in base_color],
        "roughness": _round(principled.inputs["Roughness"].default_value),
        "metallic": _round(principled.inputs["Metallic"].default_value),
        "base_channels": base_channels,
    }


def _layer_specs(material):
    nodes = material.node_tree.nodes
    layers = []
    warnings = []
    color_nodes = sorted(
        (node for node in nodes if node.get("bridge_layer_role") == "color"),
        key=lambda node: node.get("bridge_layer_index", 0),
    )
    for color_node in color_nodes:
        name = color_node.get("bridge_layer_name")
        if not name:
            warnings.append("skipped a layer without bridge_layer_name")
            continue
        _, mix = _layer_nodes(material, name)
        if mix is None:
            warnings.append(f"skipped layer '{name}' without a mix node")
            continue
        mask_nodes = _layer_mask_nodes(material, name)
        texture = next((node for node in mask_nodes if node.type in {"TEX_NOISE", "TEX_CHECKER", "TEX_IMAGE"}), None)
        ramp = next((node for node in mask_nodes if node.type == "VALTORGB"), None)
        uv = next((node for node in mask_nodes if node.type == "UVMAP"), None)
        factor_node = next((node for node in mask_nodes if node.type == "MATH" and node.get("bridge_mask_role") == "factor"), None)
        factor_socket = _mix_socket(mix, "Factor")
        entry = {
            "name": name,
            "color": [_round(value) for value in color_node.outputs[0].default_value],
            "factor": _round(factor_node.inputs[1].default_value) if factor_node is not None else _round(factor_socket.default_value),
            "enabled": not mix.mute,
            "blend_type": mix.blend_type,
            "mask": None,
            "channels": {channel: _channel_node_value(node) for channel, node in _layer_channel_nodes(material, name).items()},
            "normal": None,
        }
        if texture is not None:
            mask_type = {"TEX_NOISE": "noise", "TEX_CHECKER": "checker", "TEX_IMAGE": "image"}[texture.type]
            mask = {
                "type": mask_type,
                "scale": 1.0,
                "detail": 2.0,
                "contrast": 0.5,
                "uv_map": uv.uv_map if uv is not None else "",
                "image_path": "",
            }
            if texture.type == "TEX_NOISE":
                mask["scale"] = _round(texture.inputs["Scale"].default_value)
                mask["detail"] = _round(texture.inputs["Detail"].default_value)
            elif texture.type == "TEX_CHECKER":
                mask["scale"] = _round(texture.inputs["Scale"].default_value)
            elif texture.type == "TEX_IMAGE":
                if texture.image is not None:
                    mask["image_path"] = bpy.path.abspath(texture.image.filepath)
                    if texture.image.packed_file is not None and not mask["image_path"]:
                        warnings.append(f"layer '{name}' mask image is packed without a filepath")
            if ramp is not None:
                mask["contrast"] = _round(ramp.color_ramp.elements[1].position - ramp.color_ramp.elements[0].position)
            entry["mask"] = mask
        bump = next(iter(_layer_normal_nodes(material, name)), None)
        if bump is not None:
            entry["normal"] = {
                "strength": _round(bump.inputs["Strength"].default_value),
                "distance": _round(bump.inputs["Distance"].default_value),
            }
        layers.append(entry)
    return layers, warnings


def _project_summary(name, path, data, size=0):
    layers = data.get("layers") if isinstance(data.get("layers"), list) else []
    channels = set()
    for layer in layers:
        if isinstance(layer, dict) and isinstance(layer.get("channels"), dict):
            channels.update(layer["channels"])
    return {
        "name": data.get("name") or name,
        "project_name": name,
        "path": str(path),
        "source_material": data.get("source_material"),
        "layer_count": len(layers),
        "channels": sorted(channels),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "size_bytes": size or (path.stat().st_size if path.is_file() else 0),
    }


def save_paint_project(material_id, project_name=""):
    request_id = _request()
    try:
        material = _material(material_id)
    except KeyError as exc:
        return _error("MATERIAL_NOT_FOUND", str(exc), {}, request_id)
    if not material.use_nodes or material.node_tree is None:
        return _error("INVALID_INPUT", f"Material '{material.name}' has no node tree", {}, request_id)
    try:
        name = _project_name(project_name or material.name)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    try:
        base = _base_specs(material)
        layers, warnings = _layer_specs(material)
    except ValueError as exc:
        return _error("PROJECT_INVALID", f"Could not serialize material: {exc}", {}, request_id)
    PAINT_PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    path = _project_path(name)
    existing = []
    try:
        existing = list(PAINT_PROJECTS_ROOT.glob("*.json"))
    except OSError:
        pass
    if not path.is_file() and len(existing) >= MAX_PROJECTS:
        return _error("PROJECT_LIMIT", f"At most {MAX_PROJECTS} paint projects are supported", {"root": str(PAINT_PROJECTS_ROOT)}, request_id)
    created_at = None
    if path.is_file():
        try:
            created_at = json.loads(path.read_text(encoding="utf-8")).get("created_at")
        except (OSError, ValueError):
            created_at = None
    now = _now()
    payload = {
        "format": PROJECT_FORMAT,
        "name": name,
        "created_at": created_at or now,
        "updated_at": now,
        "source_material": material.name,
        **base,
        "layers": layers,
    }
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    except OSError as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        return _error("CAPABILITY_UNAVAILABLE", f"Could not write paint project: {type(exc).__name__}: {exc}", {"path": str(path)}, request_id)
    data = {
        "project": _project_summary(name, path, payload),
        "warnings": warnings,
        "local_only": True,
        "note": "Stores the local node-layer stack as JSON; image masks reference their paths and pixels are not copied.",
    }
    return _result(envelope(request_id, "complete", data, []))


def list_paint_projects(limit=50):
    request_id = _request()
    limit = max(1, min(int(limit or 50), MAX_PROJECTS))
    PAINT_PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    projects = []
    errors = []
    try:
        paths = sorted(PAINT_PROJECTS_ROOT.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not list paint projects: {type(exc).__name__}: {exc}", {"root": str(PAINT_PROJECTS_ROOT)}, request_id)
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
            continue
        if not isinstance(data, dict) or data.get("format", PROJECT_FORMAT) != PROJECT_FORMAT:
            errors.append({"path": str(path), "error": "unsupported project format"})
            continue
        projects.append(_project_summary(path.stem, path, data))
    total = len(projects) + len(errors)
    data = {
        "root": str(PAINT_PROJECTS_ROOT),
        "count": len(projects[:limit]),
        "total": total,
        "projects": projects[:limit],
        "errors": errors[:20],
        "local_only": True,
    }
    return _result(envelope(request_id, "partial" if errors else "complete", data, []))


def load_paint_project(project_name, object_id, material_name="", replace_slot=-1):
    request_id = _request()
    try:
        name = _project_name(project_name)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    path = _project_path(name)
    if not path.is_file():
        return _error("PROJECT_NOT_FOUND", f"Paint project '{name}' not found", {"root": str(PAINT_PROJECTS_ROOT)}, request_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _error("PROJECT_INVALID", f"Could not read paint project: {type(exc).__name__}: {exc}", {"path": str(path)}, request_id)
    if not isinstance(data, dict) or data.get("format", PROJECT_FORMAT) != PROJECT_FORMAT:
        return _error("PROJECT_INVALID", f"Unsupported paint project format in {path.name}", {"path": str(path)}, request_id)
    layers = data.get("layers")
    if not isinstance(layers, list) or len(layers) > MAX_LAYERS:
        return _error("PROJECT_INVALID", f"Paint project layers must be a list of at most {MAX_LAYERS} entries", {"path": str(path)}, request_id)
    base_channels = data.get("base_channels")
    if base_channels is not None and not isinstance(base_channels, dict):
        return _error("PROJECT_INVALID", "base_channels must be an object", {"path": str(path)}, request_id)
    try:
        roughness = float(data.get("roughness", 0.5))
        metallic = float(data.get("metallic", 0.0))
    except (TypeError, ValueError):
        return _error("PROJECT_INVALID", "roughness/metallic must be numbers", {"path": str(path)}, request_id)
    created = create_layered_material(
        object_id=object_id,
        material_name=material_name or data.get("source_material") or name,
        base_color=data.get("base_color"),
        layers=layers,
        replace_slot=int(replace_slot),
        roughness=roughness,
        metallic=metallic,
        base_channels=base_channels,
    )
    if created.get("isError"):
        created_envelope = created.get("structuredContent") or {}
        error = (created_envelope.get("errors") or [{}])[0]
        return _error(
            error.get("code") or "CAPABILITY_UNAVAILABLE",
            error.get("reason") or "Could not apply paint project",
            error.get("details") or {},
            request_id,
        )
    material_data = (created.get("structuredContent") or {}).get("data") or {}
    result_data = {
        "project": _project_summary(name, path, data),
        "material": material_data,
        "local_only": True,
        "note": "The project JSON was replayed into a new local node-layer material; the current file was not saved.",
    }
    return _result(envelope(request_id, "complete", result_data, []))


def remove_paint_project(project_name):
    request_id = _request()
    try:
        name = _project_name(project_name)
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {}, request_id)
    path = _project_path(name)
    if not path.is_file():
        return _error("PROJECT_NOT_FOUND", f"Paint project '{name}' not found", {"root": str(PAINT_PROJECTS_ROOT)}, request_id)
    try:
        path.unlink()
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not remove paint project: {type(exc).__name__}: {exc}", {"path": str(path)}, request_id)
    data = {"project_name": name, "path": str(path), "removed": True, "local_only": True}
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "save_paint_project": {
        "fn": save_paint_project,
        "description": "Save a bridge-created local node-layer material's base values and layer stack (colors, factors, masks, float/color channels, normals) as a JSON project preset. Image masks reference paths; pixels are not copied. Not a Mixar Paint project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "material_id": {"type": "string", "minLength": 1},
                "project_name": {"type": "string", "default": ""},
            },
            "required": ["material_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    "list_paint_projects": {
        "fn": list_paint_projects,
        "description": "List local paint-layer project presets with source material, layer count, channels and timestamps. Read-only.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_PROJECTS, "default": 50}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "load_paint_project": {
        "fn": load_paint_project,
        "description": "Replay a local paint-layer project preset onto an object as a new node-layer material. Does not save the current file or copy image pixels.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_name": {"type": "string", "minLength": 1},
                "object_id": {"type": "string", "minLength": 1},
                "material_name": {"type": "string", "default": ""},
                "replace_slot": {"type": "integer", "default": -1},
            },
            "required": ["project_name", "object_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    "remove_paint_project": {
        "fn": remove_paint_project,
        "description": "Delete one local paint-layer project preset file. Does not touch materials or the current scene.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_name": {"type": "string", "minLength": 1}},
            "required": ["project_name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
    },
}

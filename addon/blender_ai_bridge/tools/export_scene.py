# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene export to interchange formats with selection restoration."""

from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path

import bpy

from .errors import ToolError

FORMATS = {
    "glb": ".glb",
    "gltf": ".gltf",
    "fbx": ".fbx",
    "usd": ".usd",
    "usdc": ".usdc",
    "usdz": ".usdz",
    "stl": ".stl",
    "obj": ".obj",
}


def _safe_name(value):
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "scene")).strip("._") or "scene"
    return cleaned[:80]


def _project_dir():
    if bpy.data.filepath:
        return Path(bpy.data.filepath).resolve().parent
    return None


def _default_path(suffix, requested):
    if requested:
        candidate = Path(str(requested)).expanduser()
        if not candidate.is_absolute():
            base = _project_dir() or Path.home()
            candidate = base / candidate
        if candidate.suffix.lower() != suffix:
            candidate = candidate.with_suffix(suffix)
        return candidate
    base = _project_dir()
    if base is None:
        base = Path.home() / "Documents" / "BlenderAIBridge" / "exports"
    active = bpy.context.view_layer.objects.active
    stem = _safe_name(active.name if active else "scene")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return base / "exports" / f"{stem}-{stamp}{suffix}" if _project_dir() else base / f"{stem}-{stamp}{suffix}"


def _ensure_allowed(path):
    resolved = path.resolve()
    allowed = [Path.home().resolve(), Path(tempfile.gettempdir()).resolve()]
    project = _project_dir()
    if project:
        allowed.append(project)
    if not any(resolved == root or root in resolved.parents for root in allowed):
        raise ToolError(f"Export path is outside the home folder, temp folder and current project: {resolved}")
    return resolved


def _selection_state():
    selected = list(bpy.context.selected_objects)
    active = bpy.context.view_layer.objects.active
    return selected, active


def _restore_selection(selected, active):
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    for obj in selected:
        try:
            obj.select_set(True)
        except RuntimeError:
            pass
    bpy.context.view_layer.objects.active = active


def _operator_kwargs(operator, **wanted):
    try:
        available = set(operator.get_rna_type().properties.keys())
    except Exception:
        return wanted
    return {key: value for key, value in wanted.items() if key in available}


def _export_gltf(path, selection, apply_modifiers, animations, binary):
    bpy.ops.export_scene.gltf(
        **_operator_kwargs(
            bpy.ops.export_scene.gltf,
            filepath=str(path),
            export_format="GLB" if binary else "GLTF_SEPARATE",
            use_selection=selection,
            export_apply=apply_modifiers,
            export_animations=animations,
            use_active_scene=True,
        )
    )


def _export_fbx(path, selection, apply_modifiers, animations):
    bpy.ops.export_scene.fbx(
        **_operator_kwargs(
            bpy.ops.export_scene.fbx,
            filepath=str(path),
            use_selection=selection,
            use_custom_props=True,
            bake_anim=animations,
            apply_scale_options="FBX_SCALE_ALL",
            bake_anim_use_all_actions=animations,
        )
    )


def _export_usd(path, selection):
    bpy.ops.wm.usd_export(
        **_operator_kwargs(
            bpy.ops.wm.usd_export,
            filepath=str(path),
            selected_objects_only=selection,
            export_materials=True,
        )
    )


def _export_stl(path, selection):
    if hasattr(bpy.ops.wm, "stl_export"):
        bpy.ops.wm.stl_export(
            **_operator_kwargs(
                bpy.ops.wm.stl_export,
                filepath=str(path),
                export_selected_objects=selection,
                ascii_format=False,
            )
        )
    else:
        bpy.ops.export_mesh.stl(filepath=str(path), use_selection=selection)


def _export_obj(path, selection, apply_modifiers):
    if hasattr(bpy.ops.wm, "obj_export"):
        bpy.ops.wm.obj_export(
            **_operator_kwargs(
                bpy.ops.wm.obj_export,
                filepath=str(path),
                export_selected_objects=selection,
                export_materials=True,
                apply_modifiers=apply_modifiers,
            )
        )
    else:
        bpy.ops.export_scene.obj(
            filepath=str(path), use_selection=selection, use_materials=True
        )


def export_scene(
    format="glb",
    target_scope="scene",
    object_names=None,
    filepath="",
    apply_modifiers=True,
    export_animations=True,
):
    fmt = str(format).lower().strip(".")
    if fmt not in FORMATS:
        raise ToolError(f"Unsupported format '{format}'; use one of {sorted(FORMATS)}")
    if target_scope not in {"scene", "selected", "named"}:
        raise ToolError("target_scope must be 'scene', 'selected' or 'named'")
    path = _ensure_allowed(_default_path(FORMATS[fmt], filepath))
    path.parent.mkdir(parents=True, exist_ok=True)

    selected, active = _selection_state()
    use_selection = target_scope != "scene"
    exported_objects = list(bpy.context.scene.objects)
    try:
        if target_scope == "selected":
            if not selected:
                raise ToolError("Nothing is selected")
            exported_objects = selected
        elif target_scope == "named":
            names = object_names or []
            if not names:
                raise ToolError("object_names is required when target_scope='named'")
            objects = [bpy.context.scene.objects.get(name) for name in names]
            missing = [name for name, obj in zip(names, objects) if obj is None]
            if missing:
                raise ToolError(f"Objects not found in the scene: {missing}")
            for obj in bpy.context.selected_objects:
                obj.select_set(False)
            for obj in objects:
                obj.select_set(True)
            bpy.context.view_layer.objects.active = objects[0]
            exported_objects = objects

        started = time.perf_counter()
        if fmt == "glb":
            _export_gltf(path, use_selection, apply_modifiers, export_animations, True)
        elif fmt == "gltf":
            _export_gltf(path, use_selection, apply_modifiers, export_animations, False)
        elif fmt == "fbx":
            _export_fbx(path, use_selection, apply_modifiers, export_animations)
        elif fmt in {"usd", "usdc", "usdz"}:
            _export_usd(path, use_selection)
        elif fmt == "stl":
            _export_stl(path, use_selection)
        else:
            _export_obj(path, use_selection, apply_modifiers)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
    finally:
        _restore_selection(selected, active)

    if not path.is_file():
        raise ToolError(f"Exporter finished but no file was written: {path}")
    return {
        "file": path.name,
        "path": str(path),
        "folder": str(path.parent),
        "format": fmt,
        "scope": target_scope,
        "objects_exported": len(exported_objects),
        "size_bytes": path.stat().st_size,
        "animations": bool(export_animations),
        "apply_modifiers": bool(apply_modifiers),
        "elapsed_ms": elapsed,
    }


TOOLS = {
    "export_scene": {
        "fn": export_scene,
        "description": (
            "Export the scene, the selection or named objects to GLB/GLTF/FBX/USD/USDZ/STL/OBJ. "
            "Default destination is the project's exports folder (or Documents/BlenderAIBridge/exports for an unsaved file). "
            "Paths are restricted to the home folder and the current project. Restores the previous selection."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": sorted(FORMATS), "default": "glb"},
                "target_scope": {"type": "string", "enum": ["scene", "selected", "named"], "default": "scene"},
                "object_names": {"type": "array", "items": {"type": "string"}, "default": []},
                "filepath": {"type": "string", "default": ""},
                "apply_modifiers": {"type": "boolean", "default": True},
                "export_animations": {"type": "boolean", "default": True},
            },
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
}

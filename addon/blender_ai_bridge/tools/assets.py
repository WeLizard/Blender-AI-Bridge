# SPDX-License-Identifier: GPL-3.0-or-later
"""Local .blend asset libraries: list, search and append.

Only user-configured local asset libraries and explicit .blend paths are read.
No cloud catalog, BlenderKit or remote asset service is involved.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import bpy

from .asset_catalogs import ALL_UUID, CATALOG_FILE, _parse
from .contract import _error, _request, _result
from .render import _scene_revision
from .vision_contract import envelope

TYPES = {
    "OBJECT": "objects",
    "MATERIAL": "materials",
    "COLLECTION": "collections",
    "ARMATURE": "armatures",
    "ACTION": "actions",
    "NODE_GROUP": "node_groups",
    "WORLD": "worlds",
    "IMAGE": "images",
    "SCENE": "scenes",
}
FOLDERS = {
    "OBJECT": "Object",
    "MATERIAL": "Material",
    "COLLECTION": "Collection",
    "ARMATURE": "Armature",
    "ACTION": "Action",
    "NODE_GROUP": "NodeTree",
    "WORLD": "World",
    "IMAGE": "Image",
    "SCENE": "Scene",
}
MAX_SEARCH_LIMIT = 200
MAX_SEARCH_FILES = 500
MAX_DEPTH = 12


def _libraries():
    return list(bpy.context.preferences.filepaths.asset_libraries)


def _library_entry(library):
    path = Path(library.path).expanduser()
    return {
        "name": library.name,
        "path": str(path),
        "exists": path.is_dir(),
        "enabled": bool(getattr(library, "enabled", True)),
        "import_method": getattr(library, "import_method", None),
        "use_relative_path": bool(getattr(library, "use_relative_path", False)),
        "use_remote_url": bool(getattr(library, "use_remote_url", False)),
        "remote_url": getattr(library, "remote_url", "") or None,
    }


def _blend_files(root, max_files, max_depth):
    root = Path(root)
    files = []
    if not root.is_dir():
        return files, False
    base_depth = len(root.parts)
    for current, dirs, names in os.walk(root):
        depth = len(Path(current).parts) - base_depth
        dirs[:] = [name for name in sorted(dirs) if not name.startswith(".") and depth < max_depth]
        for name in sorted(names):
            if name.lower().endswith(".blend"):
                files.append(Path(current) / name)
                if len(files) >= max_files:
                    return files, True
    return files, False


def _type_names(type_name, path):
    attr = TYPES[type_name]
    with bpy.data.libraries.load(str(path), link=False, relative=False) as (from_data, _to_data):
        return list(getattr(from_data, attr))


def _search_one(path, library_name, query, type_names, limit):
    items = []
    errors = []
    for type_name in type_names:
        try:
            names = _type_names(type_name, path)
            for name in names:
                if query and query not in name.lower():
                    continue
                items.append(
                    {
                        "name": name,
                        "asset_type": type_name,
                        "datablock_type": TYPES[type_name],
                        "library": library_name,
                        "blend_path": str(path),
                        "blend_file": path.name,
                        "asset_metadata": "not_read",
                    }
                )
                if len(items) >= limit:
                    return items, errors, True
        except Exception as exc:
            errors.append({"blend_path": str(path), "asset_type": type_name, "error": f"{type(exc).__name__}: {exc}"})
    return items, errors, False


ASSET_INSPECT_SCRIPT = r'''import bpy, hashlib, json, struct, zlib
from pathlib import Path

def write_png_rgba(path, width, height, pixels, max_side=512):
    if len(pixels) == width * height:
        rgba = []
        for value in pixels:
            value = int(value) & 0xFFFFFFFF
            rgba.extend(((value >> 16) & 255, (value >> 8) & 255, value & 255, (value >> 24) & 255))
        pixels = [component / 255.0 for component in rgba]
    if len(pixels) != width * height * 4:
        raise ValueError(f"unexpected preview pixel count {len(pixels)} for {width}x{height}")
    step = max(1, (max(width, height) + max_side - 1) // max_side)
    out_width = max(1, width // step)
    out_height = max(1, height // step)
    rows = []
    totals = [0.0, 0.0, 0.0, 0.0]
    for y in range(out_height):
        source_y = min(height - 1, y * step)
        row = bytearray([0])
        for x in range(out_width):
            base = (source_y * width + min(width - 1, x * step)) * 4
            for channel in range(4):
                value = pixels[base + channel]
                if value != value:
                    value = 0.0
                value = 0.0 if value < 0.0 else 1.0 if value > 1.0 else value
                totals[channel] += value
                row.append(int(value * 255.0 + 0.5))
        rows.append(bytes(row))
    rows.reverse()
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", out_width, out_height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")
    Path(path).write_bytes(png)
    count = out_width * out_height
    return {
        "width": out_width,
        "height": out_height,
        "bytes": len(png),
        "sha256": hashlib.sha256(png).hexdigest(),
        "mean_rgba": [round(component / count, 4) for component in totals],
    }

config = json.loads(CONFIG_JSON)
collection = getattr(bpy.data, config["collection"])
item = collection.get(config["name"])
result = {"ok": False, "error": None}
if item is None:
    result["error"] = "not_found"
    result["available"] = sorted(entry.name for entry in collection)[:30]
else:
    data = getattr(item, "asset_data", None)
    info = {
        "name": item.name,
        "asset_type": config["asset_type"],
        "datablock_type": config["collection"],
        "is_asset": data is not None,
        "library": getattr(item, "library", None).filepath if getattr(item, "library", None) else None,
        "users": int(getattr(item, "users", 0) or 0),
        "use_fake_user": bool(getattr(item, "use_fake_user", False)),
    }
    if data is not None:
        info.update({
            "description": getattr(data, "description", "") or "",
            "author": getattr(data, "author", "") or "",
            "tags": [tag.name for tag in getattr(data, "tags", [])],
            "catalog_id": getattr(data, "catalog_id", "") or "",
            "catalog_simple_name": getattr(data, "catalog_simple_name", "") or "",
        })
    preview = getattr(item, "preview", None)
    size = tuple(int(value) for value in getattr(preview, "image_size", (0, 0))) if preview else (0, 0)
    info["preview"] = {"available": bool(size[0] and size[1]), "size": list(size)}
    if config.get("include_preview"):
        preview_info = info["preview"]
        if not size[0] or not size[1]:
            preview_info.update({"extracted": False, "reason": "asset has no stored preview"})
        else:
            try:
                pixels = getattr(preview, "image_pixels_float", None)
                pixels = list(pixels) if pixels is not None else list(getattr(preview, "image_pixels"))
                written = write_png_rgba(config["preview_output"], size[0], size[1], pixels)
                preview_info.update({"extracted": True, "source": "stored_id_preview", "mime": "image/png", "path": config["preview_output"], **written})
            except Exception as exc:
                preview_info.update({"extracted": False, "reason": f"{type(exc).__name__}: {exc}"})
    if config["asset_type"] == "OBJECT":
        info.update({
            "object_type": item.type,
            "dimensions": [round(float(value), 6) for value in item.dimensions],
            "materials": [slot.material.name if slot.material else None for slot in item.material_slots],
            "collections": [collection.name for collection in item.users_collection],
            "modifiers": [modifier.name for modifier in item.modifiers],
            "parent": item.parent.name if item.parent else None,
        })
        if item.type == "MESH" and item.data is not None:
            info["mesh"] = {"vertices": len(item.data.vertices), "polygons": len(item.data.polygons), "uv_layers": [layer.name for layer in item.data.uv_layers]}
    elif config["asset_type"] == "MATERIAL":
        info.update({
            "use_nodes": bool(item.use_nodes),
            "node_count": len(item.node_tree.nodes) if item.use_nodes and item.node_tree else 0,
            "diffuse_color": [round(float(value), 6) for value in item.diffuse_color],
        })
    elif config["asset_type"] == "COLLECTION":
        info.update({"objects": len(item.objects), "children": len(item.children)})
    elif config["asset_type"] == "ACTION":
        info.update({"frame_range": [round(float(value), 6) for value in item.frame_range], "fcurves": len(item.fcurves) if hasattr(item, "fcurves") else None})
    elif config["asset_type"] == "NODE_GROUP":
        info.update({"nodes": len(item.nodes), "interface_items": len(item.interface.items_tree) if hasattr(item, "interface") else None})
    elif config["asset_type"] == "WORLD":
        info.update({"use_nodes": bool(item.use_nodes), "node_count": len(item.node_tree.nodes) if item.use_nodes and item.node_tree else 0})
    elif config["asset_type"] == "IMAGE":
        info.update({"size": list(item.size), "channels": int(item.channels), "colorspace": item.colorspace_settings.name})
    elif config["asset_type"] == "SCENE":
        info.update({"objects": len(item.objects), "frame_start": int(item.frame_start), "frame_end": int(item.frame_end)})
    result.update({"ok": True, "asset": info})
Path(config["output"]).write_text(json.dumps(result, indent=2), encoding="utf-8")
'''
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _preview_output(asset_type, name):
    root = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "asset_previews"
    root.mkdir(parents=True, exist_ok=True)
    safe = "".join(character for character in name if character.isalnum() or character in "-_")[:48] or "asset"
    return root / f"{asset_type.lower()}-{safe}-{uuid.uuid4().hex[:12]}.png"


def inspect_asset(blend_path, name, asset_type="OBJECT", timeout_seconds=60, include_preview=False):
    request_id = _request()
    if asset_type not in TYPES:
        return _error("INVALID_INPUT", f"Unknown asset_type: {asset_type}", {"types": sorted(TYPES)}, request_id)
    path = Path(str(blend_path)).expanduser().resolve()
    if path.suffix.lower() != ".blend" or not path.is_file():
        return _error("INVALID_INPUT", "blend_path must be an existing .blend file", {"blend_path": str(path)}, request_id)
    name = str(name or "").strip()
    if not name:
        return _error("INVALID_INPUT", "inspect_asset requires a datablock name", {}, request_id)
    try:
        available = _type_names(asset_type, path)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"blend_path": str(path)}, request_id)
    if name not in available:
        return _error("OBJECT_NOT_FOUND", f"{asset_type} '{name}' not found in {path.name}", {"asset_type": asset_type, "available_sample": available[:30]}, request_id)
    timeout_seconds = max(5, min(int(timeout_seconds or 60), 300))
    job_dir = Path(tempfile.mkdtemp(prefix="bridge-asset-inspect-"))
    private_dirs = {
        "BLENDER_USER_CONFIG": job_dir / "user-config",
        "BLENDER_USER_SCRIPTS": job_dir / "user-scripts",
        "BLENDER_USER_DATAFILES": job_dir / "user-datafiles",
        "BLENDER_USER_EXTENSIONS": job_dir / "user-extensions",
        "APPDATA": job_dir / "appdata",
        "LOCALAPPDATA": job_dir / "local-appdata",
        "USERPROFILE": job_dir / "user-profile",
        "TEMP": job_dir / "tmp",
        "TMP": job_dir / "tmp",
        "TMPDIR": job_dir / "tmp",
    }
    for directory in set(private_dirs.values()):
        directory.mkdir(parents=True, exist_ok=True)
    discovery_dir = job_dir / "bridge-discovery"
    audit_dir = job_dir / "bridge-audit"
    discovery_dir.mkdir()
    audit_dir.mkdir()
    child_env = os.environ.copy()
    for key in tuple(child_env):
        if key.startswith("BLENDER_AI_BRIDGE_"):
            child_env.pop(key)
    child_env.update({key: str(directory) for key, directory in private_dirs.items()})
    child_env.update({
        "BLENDER_AI_BRIDGE_DISCOVERY_DIR": str(discovery_dir),
        "BLENDER_AI_BRIDGE_OPERATIONS_LOG": str(audit_dir / "operations.jsonl"),
    })
    script = job_dir / "inspect_asset.py"
    output = job_dir / "metadata.json"
    config = {
        "collection": TYPES[asset_type],
        "asset_type": asset_type,
        "name": name,
        "output": str(output),
        "include_preview": bool(include_preview),
        "preview_output": str(_preview_output(asset_type, name)) if include_preview else "",
    }
    script.write_text("CONFIG_JSON = " + repr(json.dumps(config)) + "\n" + ASSET_INSPECT_SCRIPT, encoding="utf-8")
    command = [
        bpy.app.binary_path,
        "--background",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code",
        "1",
        str(path),
        "--python",
        str(script),
    ]
    started = time.perf_counter()
    try:
        try:
            completed = subprocess.run(
                command,
                cwd=str(job_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout_seconds,
                creationflags=CREATE_NO_WINDOW,
                env=child_env,
            )
        except subprocess.TimeoutExpired:
            return _error("CAPABILITY_UNAVAILABLE", f"Asset inspection exceeded {timeout_seconds} seconds", {"blend_path": str(path), "name": name}, request_id)
        if not output.is_file():
            tail = (completed.stdout or "")[-2000:]
            return _error("CAPABILITY_UNAVAILABLE", "Blender did not write asset metadata", {"blend_path": str(path), "returncode": completed.returncode, "output_tail": tail}, request_id)
        try:
            metadata = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _error("CAPABILITY_UNAVAILABLE", f"Could not read asset metadata: {type(exc).__name__}: {exc}", {"blend_path": str(path)}, request_id)
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
    if not metadata.get("ok"):
        return _error("OBJECT_NOT_FOUND", f"{asset_type} '{name}' was not readable in {path.name}", {"available_sample": metadata.get("available") or []}, request_id)
    data = {
        "blend_path": str(path),
        "asset": metadata["asset"],
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "read_only": True,
        "child_blender": True,
        "note": "Metadata is read by a child Blender that opens the library file; the current scene is not modified. With include_preview=true a stored preview is copied to a PNG under the bridge temp folder.",
    }
    return _result(envelope(request_id, "complete", data, []))


ASSET_CATALOG_SCRIPT = r'''import bpy, json
from pathlib import Path

config = json.loads(CONFIG_JSON)
ALL_UUID = "00000000-0000-0000-0000-000000000000"
collection = getattr(bpy.data, config["collection"])
item = collection.get(config["name"])
result = {"ok": False, "error": None}
if item is None:
    result["error"] = "not_found"
elif getattr(item, "asset_data", None) is None:
    result["error"] = "not_asset"
else:
    previous = getattr(item.asset_data, "catalog_id", "") or ALL_UUID
    target = config["catalog_id"] or ALL_UUID
    result.update({"previous_catalog_id": previous, "target_catalog_id": target})
    if str(previous).lower() == str(target).lower():
        result.update({"ok": True, "changed": False, "catalog_id": previous})
    else:
        item.asset_data.catalog_id = config["catalog_id"]
        bpy.context.preferences.filepaths.save_version = 0
        bpy.ops.wm.save_mainfile()
        result.update({"ok": True, "changed": True, "catalog_id": getattr(item.asset_data, "catalog_id", "") or ALL_UUID})
Path(config["output"]).write_text(json.dumps(result, indent=2), encoding="utf-8")
'''


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _configured_library_for(path):
    target = os.path.normcase(str(path))
    for library in bpy.context.preferences.filepaths.asset_libraries:
        try:
            root = Path(library.path).expanduser().resolve()
        except OSError:
            continue
        base = os.path.normcase(str(root)).rstrip("\\/")
        if target == base or target.startswith(base + os.sep):
            return library.name, root
    return None, None


def _catalog_backup(path, sha):
    root = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "asset_catalog_backups"
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(character for character in path.stem if character.isalnum() or character in "-_")[:48] or "library"
    return root / f"{safe}-{stamp}-{sha[:12]}-{uuid.uuid4().hex[:6]}.blend"


def assign_asset_catalog(blend_path, name, asset_type="OBJECT", catalog_id="", confirm=False, expected_sha256="", timeout_seconds=120):
    request_id = _request()
    if confirm is not True:
        return _error("CONFIRM_REQUIRED", "assign_asset_catalog rewrites the library .blend; pass confirm=true after reviewing the target", {}, request_id)
    if asset_type not in TYPES:
        return _error("INVALID_INPUT", f"Unknown asset_type: {asset_type}", {"types": sorted(TYPES)}, request_id)
    path = Path(str(blend_path)).expanduser().resolve()
    if path.suffix.lower() != ".blend" or not path.is_file():
        return _error("INVALID_INPUT", "blend_path must be an existing .blend file", {"blend_path": str(path)}, request_id)
    name = str(name or "").strip()
    if not name:
        return _error("INVALID_INPUT", "assign_asset_catalog requires a datablock name", {}, request_id)
    library_name, root = _configured_library_for(path)
    if root is None:
        return _error(
            "INVALID_INPUT",
            "blend_path must be inside a configured asset library",
            {"blend_path": str(path), "libraries": [item.name for item in bpy.context.preferences.filepaths.asset_libraries]},
            request_id,
        )
    if bpy.data.filepath and Path(bpy.data.filepath).resolve() == path:
        return _error("ASSET_IN_USE", "Refusing to rewrite the .blend that is open in this Blender session", {"blend_path": str(path)}, request_id)
    target = str(catalog_id or "").strip()
    if target:
        try:
            target = str(uuid.UUID(target))
        except ValueError:
            return _error("INVALID_INPUT", "catalog_id must be a UUID or an empty string to clear", {"catalog_id": str(catalog_id)}, request_id)
        if target == ALL_UUID:
            return _error("INVALID_INPUT", "Use catalog_id='' to clear; the All catalog cannot be assigned", {}, request_id)
        catalogs, parse_errors = _parse(root / CATALOG_FILE)
        available_catalogs = [item["uuid"] for item in catalogs if not item.get("is_all")]
        if target not in available_catalogs:
            return _error(
                "INVALID_INPUT",
                f"Catalog '{target}' is not defined in {root / CATALOG_FILE}",
                {"available_catalog_ids": available_catalogs[:50], "parse_errors": parse_errors[:10]},
                request_id,
            )
    try:
        available_assets = _type_names(asset_type, path)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"blend_path": str(path)}, request_id)
    if name not in available_assets:
        return _error("OBJECT_NOT_FOUND", f"{asset_type} '{name}' not found in {path.name}", {"asset_type": asset_type, "available_sample": available_assets[:30]}, request_id)
    expected = str(expected_sha256 or "").strip().lower()
    if expected and (len(expected) != 64 or any(character not in "0123456789abcdef" for character in expected)):
        return _error("INVALID_INPUT", "expected_sha256 must be a 64-character hexadecimal SHA-256", {}, request_id)
    sha_before = _sha256_file(path)
    if expected and expected != sha_before:
        return _error("STALE_ASSET", "Library changed since it was inspected", {"expected_sha256": expected, "actual_sha256": sha_before}, request_id)
    backup = _catalog_backup(path, sha_before)
    try:
        shutil.copy2(path, backup)
    except OSError as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"Could not create a safety copy: {type(exc).__name__}: {exc}", {}, request_id)
    timeout_seconds = max(5, min(int(timeout_seconds or 120), 300))
    job_dir = Path(tempfile.mkdtemp(prefix="bridge-asset-catalog-"))
    script = job_dir / "assign_catalog.py"
    output = job_dir / "result.json"
    config = {"collection": TYPES[asset_type], "name": name, "catalog_id": target, "output": str(output)}
    script.write_text("CONFIG_JSON = " + repr(json.dumps(config)) + "\n" + ASSET_CATALOG_SCRIPT, encoding="utf-8")
    command = [bpy.app.binary_path, "--background", "--factory-startup", str(path), "--python", str(script)]
    started = time.perf_counter()
    try:
        try:
            completed = subprocess.run(
                command,
                cwd=str(job_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout_seconds,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            return _error("CAPABILITY_UNAVAILABLE", f"Catalog assignment exceeded {timeout_seconds} seconds", {"backup_path": str(backup)}, request_id)
        if not output.is_file():
            tail = (completed.stdout or "")[-2000:]
            return _error("CAPABILITY_UNAVAILABLE", "Blender did not write a catalog assignment result", {"backup_path": str(backup), "returncode": completed.returncode, "output_tail": tail}, request_id)
        try:
            assignment = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _error("CAPABILITY_UNAVAILABLE", f"Could not read catalog assignment: {type(exc).__name__}: {exc}", {"backup_path": str(backup)}, request_id)
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
    if not assignment.get("ok"):
        reason = assignment.get("error")
        if reason == "not_found":
            code, message = "OBJECT_NOT_FOUND", f"{asset_type} '{name}' was not readable in {path.name}"
        elif reason == "not_asset":
            code, message = "INVALID_INPUT", f"{asset_type} '{name}' is not marked as an asset"
        else:
            code, message = "CAPABILITY_UNAVAILABLE", f"Catalog assignment failed: {reason}"
        return _error(code, message, {"backup_path": str(backup)}, request_id)
    changed = bool(assignment.get("changed"))
    if changed:
        backup_path = str(backup)
    else:
        try:
            backup.unlink()
        except OSError:
            pass
        backup_path = ""
    data = {
        "blend_path": str(path),
        "library": library_name,
        "asset_type": asset_type,
        "name": name,
        "previous_catalog_id": assignment.get("previous_catalog_id"),
        "catalog_id": assignment.get("catalog_id"),
        "changed": changed,
        "backup_path": backup_path,
        "sha256_before": sha_before,
        "sha256_after": _sha256_file(path),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "child_blender": True,
        "note": "The library .blend was rewritten by a child Blender after a safety copy; the active scene is untouched.",
    }
    return _result(envelope(request_id, "complete", data, []))


def list_asset_libraries(max_files=200, max_depth=6):
    request_id = _request()
    libraries = []
    for library in _libraries():
        entry = _library_entry(library)
        files, truncated = _blend_files(entry["path"], max(0, int(max_files)), max(1, min(int(max_depth), MAX_DEPTH)))
        entry["blend_files"] = len(files)
        entry["scan_truncated"] = truncated
        libraries.append(entry)
    data = {
        "count": len(libraries),
        "libraries": libraries,
        "local_only": True,
        "note": "Only user-configured local asset libraries are listed; remote/cloud catalogs are not queried.",
    }
    return _result(envelope(request_id, "complete", data, []))


def search_asset_library(query="", library="", asset_type="ALL", limit=50, max_files=100, max_depth=6):
    request_id = _request()
    query = str(query or "").lower()
    if asset_type != "ALL" and asset_type not in TYPES:
        return _error("INVALID_INPUT", f"Unknown asset_type: {asset_type}", {"types": sorted(TYPES) + ["ALL"]}, request_id)
    selected_types = sorted(TYPES) if asset_type == "ALL" else [asset_type]
    libraries = _libraries()
    if library:
        libraries = [item for item in libraries if item.name == library]
        if not libraries:
            return _error(
                "INVALID_INPUT",
                f"Asset library '{library}' not found",
                {"available": [item.name for item in _libraries()]},
                request_id,
            )
    if not libraries:
        return _error("INVALID_INPUT", "No local asset libraries are configured", {}, request_id)
    limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    max_files = max(1, min(int(max_files), MAX_SEARCH_FILES))
    depth = max(1, min(int(max_depth), MAX_DEPTH))
    items = []
    errors = []
    truncated = False
    scanned = 0
    for entry in libraries:
        files, file_truncated = _blend_files(entry.path, max_files - scanned, depth)
        truncated = truncated or file_truncated
        for path in files:
            scanned += 1
            found, failures, hit_limit = _search_one(path, entry.name, query, selected_types, limit - len(items))
            items.extend(found)
            errors.extend(failures)
            if hit_limit or len(items) >= limit:
                truncated = True
                break
        if truncated or scanned >= max_files:
            break
    data = {
        "query": query,
        "library": library or None,
        "asset_type": asset_type,
        "count": len(items),
        "items": items,
        "scanned_blend_files": scanned,
        "max_files": max_files,
        "truncated": truncated or scanned >= max_files,
        "errors": errors[:20],
        "local_only": True,
        "note": "Asset catalogs/metadata are not read; results are datablock-name matches in local .blend files.",
    }
    status = "partial" if errors else "complete"
    return _result(envelope(request_id, status, data, []))


def _existing_names():
    return {
        type_name: {item.name for item in getattr(bpy.data, attr)}
        for type_name, attr in TYPES.items()
    }


def append_library_asset(blend_path, name, asset_type="OBJECT", link=False, expected_scene_revision=""):
    request_id = _request()
    if asset_type not in TYPES:
        return _error("INVALID_INPUT", f"Unknown asset_type: {asset_type}", {"types": sorted(TYPES)}, request_id)
    path = Path(str(blend_path)).expanduser().resolve()
    if path.suffix.lower() != ".blend" or not path.is_file():
        return _error("INVALID_INPUT", "blend_path must be an existing .blend file", {"blend_path": str(path)}, request_id)
    name = str(name or "").strip()
    if not name:
        return _error("INVALID_INPUT", "append_library_asset requires a datablock name", {}, request_id)
    current_revision = _scene_revision()
    if expected_scene_revision and expected_scene_revision != current_revision:
        return _error(
            "STALE_OBSERVATION",
            "The scene changed since the expected revision was issued",
            {"expected": expected_scene_revision, "actual": current_revision},
            request_id,
        )
    try:
        available = _type_names(asset_type, path)
    except Exception as exc:
        return _error("CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}", {"blend_path": str(path)}, request_id)
    if name not in available:
        return _error(
            "OBJECT_NOT_FOUND",
            f"{asset_type} '{name}' not found in {path.name}",
            {"asset_type": asset_type, "available_sample": available[:30]},
            request_id,
        )

    before = _existing_names()
    undo_pushed = False
    try:
        bpy.ops.ed.undo_push(message=f"Append {asset_type} {name}")
        undo_pushed = True
    except Exception:
        pass
    directory = str(path) + "/" + FOLDERS[asset_type] + "/"
    try:
        operator_result = sorted(set(bpy.ops.wm.append(filepath=str(path), directory=directory, filename=name, link=bool(link))))
    except Exception as exc:
        return _error(
            "CAPABILITY_UNAVAILABLE",
            f"{type(exc).__name__}: {exc}",
            {"blend_path": str(path), "asset_type": asset_type, "name": name},
            request_id,
        )
    after = _existing_names()
    added = {
        type_name: sorted(after[type_name] - before[type_name])
        for type_name in TYPES
        if after[type_name] - before[type_name]
    }
    data = {
        "blend_path": str(path),
        "asset_type": asset_type,
        "name": name,
        "link": bool(link),
        "operator_result": operator_result,
        "added": added,
        "added_count": sum(len(items) for items in added.values()),
        "undo_checkpoint": undo_pushed,
        "saved": False,
        "scene_revision_before": current_revision,
        "scene_revision_after": _scene_revision(),
        "note": "The source .blend is read only; the current scene is not saved.",
    }
    status = "complete" if "FINISHED" in operator_result else "partial"
    if status == "partial":
        return _error("CAPABILITY_UNAVAILABLE", "Blender did not finish the append operation", data, request_id)
    return _result(envelope(request_id, status, data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "list_asset_libraries": {
        "fn": list_asset_libraries,
        "description": "List user-configured local .blend asset libraries with path, enabled/import settings, file counts and bounded scan status. No cloud catalog.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_files": {"type": "integer", "minimum": 0, "maximum": 500, "default": 200},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": 12, "default": 6},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "search_asset_library": {
        "fn": search_asset_library,
        "description": "Search datablock names inside local asset-library .blend files by type and case-insensitive query. Read-only; asset catalogs/metadata are not read.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "library": {"type": "string", "default": ""},
                "asset_type": {"type": "string", "enum": sorted(TYPES) + ["ALL"], "default": "ALL"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_LIMIT, "default": 50},
                "max_files": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_FILES, "default": 100},
                "max_depth": {"type": "integer", "minimum": 1, "maximum": MAX_DEPTH, "default": 6},
            },
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "inspect_asset": {
        "fn": inspect_asset,
        "description": "Read asset metadata and bounded datablock stats from a local .blend in a child Blender: description, author, tags, catalog id, preview availability, optional stored-preview PNG extraction and object/material details. Read-only; does not modify the current scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "blend_path": {"type": "string", "minLength": 1},
                "name": {"type": "string", "minLength": 1},
                "asset_type": {"type": "string", "enum": sorted(TYPES), "default": "OBJECT"},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 60},
                "include_preview": {"type": "boolean", "default": False},
            },
            "required": ["blend_path", "name"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    "assign_asset_catalog": {
        "fn": assign_asset_catalog,
        "description": "Assign or clear a catalog UUID on one asset in a local .blend library. Requires confirm=true, restricts writes to configured asset libraries, refuses stale expected_sha256 and the currently open file, and creates a safety copy before rewriting the library. The active scene is untouched.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "blend_path": {"type": "string", "minLength": 1},
                "name": {"type": "string", "minLength": 1},
                "asset_type": {"type": "string", "enum": sorted(TYPES), "default": "OBJECT"},
                "catalog_id": {"type": "string", "default": ""},
                "confirm": {"type": "boolean", "default": False},
                "expected_sha256": {"type": "string", "default": ""},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 120},
            },
            "required": ["blend_path", "name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    "append_library_asset": {
        "fn": append_library_asset,
        "description": "Append or link one named datablock from a local .blend asset library into the active scene. Optional expected_scene_revision refuses stale state; never saves the current file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "blend_path": {"type": "string", "minLength": 1},
                "name": {"type": "string", "minLength": 1},
                "asset_type": {"type": "string", "enum": sorted(TYPES), "default": "OBJECT"},
                "link": {"type": "boolean", "default": False},
                "expected_scene_revision": {"type": "string", "default": ""},
            },
            "required": ["blend_path", "name"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}

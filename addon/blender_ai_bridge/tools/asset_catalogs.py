# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only asset catalog listing from local .blend libraries."""

from __future__ import annotations

from pathlib import Path

import bpy

from .contract import _error, _request, _result
from .vision_contract import envelope

CATALOG_FILE = "blender_assets.cats.txt"
ALL_UUID = "00000000-0000-0000-0000-000000000000"


def _libraries():
    return list(bpy.context.preferences.filepaths.asset_libraries)


def _parse(path):
    catalogs = []
    errors = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return catalogs, [f"{type(exc).__name__}: {exc}"]
    for line_number, line in enumerate(lines, 1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if value.upper().startswith("VERSION "):
            continue
        fields = value.split(":", 2)
        if len(fields) < 2:
            errors.append(f"line {line_number}: missing ':'")
            continue
        uuid = fields[0].strip()
        catalog_path = fields[1].strip().strip("/")
        simple_name = fields[2].strip() if len(fields) > 2 else ""
        if not uuid or not catalog_path:
            errors.append(f"line {line_number}: empty uuid/path")
            continue
        parts = catalog_path.split("/")
        catalogs.append(
            {
                "uuid": uuid,
                "path": catalog_path,
                "name": simple_name or parts[-1],
                "depth": len(parts),
                "is_all": uuid == ALL_UUID,
            }
        )
    return catalogs, errors


def list_asset_catalogs(library=""):
    request_id = _request()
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
    entries = []
    errors = []
    for item in libraries:
        root = Path(item.path).expanduser()
        catalog_path = root / CATALOG_FILE
        catalogs = []
        if catalog_path.is_file():
            catalogs, parse_errors = _parse(catalog_path)
            errors.extend({"library": item.name, "error": error} for error in parse_errors)
        entries.append(
            {
                "library": item.name,
                "root": str(root),
                "catalog_file": str(catalog_path),
                "exists": catalog_path.is_file(),
                "catalog_count": len(catalogs),
                "catalogs": catalogs,
            }
        )
    data = {
        "library_count": len(entries),
        "catalog_count": sum(entry["catalog_count"] for entry in entries),
        "libraries": entries,
        "errors": errors[:20],
        "local_only": True,
        "note": "Catalogs are read from blender_assets.cats.txt; asset-to-catalog assignment is not exposed by Blender's read-only library loading.",
    }
    return _result(envelope(request_id, "partial" if errors else "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "list_asset_catalogs": {
        "fn": list_asset_catalogs,
        "description": "List local asset-library catalogs parsed from blender_assets.cats.txt, with UUID, path/name, depth and parse errors. Read-only; asset-to-catalog assignment is not read.",
        "inputSchema": {
            "type": "object",
            "properties": {"library": {"type": "string", "default": ""}},
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
}

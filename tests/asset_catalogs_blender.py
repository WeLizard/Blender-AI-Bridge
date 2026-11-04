# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local asset catalog listing."""

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402

HEADER = "# This is an Asset Catalog Definition file for Blender.\n# Format: UUID:path:simple_name\nVERSION 1\n"
UUIDS = (
    "11111111-1111-1111-1111-111111111111",
    "22222222-2222-2222-2222-222222222222",
    "00000000-0000-0000-0000-000000000000",
)


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="bridge-cats-"))
    outside = Path(tempfile.mkdtemp(prefix="bridge-cats-outside-"))
    entry = None
    backups = []
    checks = {}
    try:
        (tmp / "blender_assets.cats.txt").write_text(
            HEADER + f"{UUIDS[0]}:Characters/Heads:Heads\n{UUIDS[1]}:Props:Props\n{UUIDS[2]}:All:All\ninvalid line\n",
            encoding="utf-8",
        )
        entry = bpy.context.preferences.filepaths.asset_libraries.new(name="ParityCatalogs", directory=str(tmp))
        result, listed = call("list_asset_catalogs", {"library": "ParityCatalogs"})
        data = listed.get("data") or {}
        library = (data.get("libraries") or [{}])[0]
        catalogs = {item.get("path"): item for item in library.get("catalogs", [])}
        checks["success"] = not result.get("isError") and listed.get("status") == "partial"
        checks["catalog_count"] = data.get("catalog_count") == 3 and library.get("catalog_count") == 3
        checks["names"] = (
            catalogs.get("Characters/Heads", {}).get("name") == "Heads"
            and catalogs.get("Characters/Heads", {}).get("depth") == 2
            and catalogs.get("Props", {}).get("uuid") == UUIDS[1]
            and catalogs.get("All", {}).get("is_all") is True
        )
        checks["parse_error"] = any("missing ':'" in item.get("error", "") for item in data.get("errors", []))
        checks["file"] = library.get("exists") is True and library.get("catalog_file") == str(tmp / "blender_assets.cats.txt")

        missing_result, missing = call("list_asset_catalogs", {"library": "NoSuchLibrary"})
        checks["missing_library"] = missing_result.get("isError") is True
        checks["local_only"] = data.get("local_only") is True

        bpy.ops.mesh.primitive_cube_add(size=1)
        obj = bpy.context.object
        obj.name = "CatalogCube"
        obj.asset_mark()
        obj.asset_data.description = "Catalog assignment test"
        asset_library = tmp / "catalog_library.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(asset_library), copy=True)
        object_count = len(bpy.context.scene.objects)
        filepath = bpy.data.filepath
        sha_before = sha256(asset_library)

        unconfirmed_result, unconfirmed = call(
            "assign_asset_catalog",
            {"blend_path": str(asset_library), "name": "CatalogCube", "asset_type": "OBJECT", "catalog_id": UUIDS[1]},
        )
        checks["confirm_required"] = unconfirmed_result.get("isError") is True and unconfirmed.get("errors", [{}])[0].get("code") == "CONFIRM_REQUIRED"

        assigned_result, assigned = call(
            "assign_asset_catalog",
            {
                "blend_path": str(asset_library),
                "name": "CatalogCube",
                "asset_type": "OBJECT",
                "catalog_id": UUIDS[1],
                "confirm": True,
                "expected_sha256": sha_before,
                "timeout_seconds": 60,
            },
        )
        assigned_data = assigned.get("data") or {}
        backup = Path(assigned_data.get("backup_path") or "")
        if backup.is_file():
            backups.append(backup)
        sha_assigned = sha256(asset_library)
        checks["assigned"] = (
            not assigned_result.get("isError")
            and assigned_data.get("changed") is True
            and str(assigned_data.get("previous_catalog_id", "")).lower() == UUIDS[2]
            and str(assigned_data.get("catalog_id", "")).lower() == UUIDS[1]
            and assigned_data.get("sha256_before") == sha_before
            and assigned_data.get("sha256_after") == sha_assigned
            and sha_assigned != sha_before
            and backup.is_file()
            and sha256(backup) == sha_before
            and not (asset_library.parent / (asset_library.name + "1")).exists()
        )

        persisted_result, persisted = call(
            "inspect_asset",
            {"blend_path": str(asset_library), "name": "CatalogCube", "asset_type": "OBJECT", "timeout_seconds": 30},
        )
        checks["persisted"] = (
            not persisted_result.get("isError")
            and str(((persisted.get("data") or {}).get("asset") or {}).get("catalog_id", "")).lower() == UUIDS[1]
        )

        repeat_result, repeat = call(
            "assign_asset_catalog",
            {
                "blend_path": str(asset_library),
                "name": "CatalogCube",
                "asset_type": "OBJECT",
                "catalog_id": UUIDS[1],
                "confirm": True,
                "expected_sha256": sha_assigned,
            },
        )
        repeat_data = repeat.get("data") or {}
        checks["idempotent"] = (
            not repeat_result.get("isError")
            and repeat_data.get("changed") is False
            and repeat_data.get("backup_path") == ""
            and sha256(asset_library) == sha_assigned
        )

        stale_result, stale = call(
            "assign_asset_catalog",
            {
                "blend_path": str(asset_library),
                "name": "CatalogCube",
                "asset_type": "OBJECT",
                "catalog_id": UUIDS[0],
                "confirm": True,
                "expected_sha256": sha_before,
            },
        )
        checks["stale"] = (
            stale_result.get("isError") is True
            and (stale.get("errors") or [{}])[0].get("code") == "STALE_ASSET"
            and sha256(asset_library) == sha_assigned
        )

        unknown_result, unknown = call(
            "assign_asset_catalog",
            {
                "blend_path": str(asset_library),
                "name": "CatalogCube",
                "asset_type": "OBJECT",
                "catalog_id": "99999999-9999-9999-9999-999999999999",
                "confirm": True,
            },
        )
        checks["unknown_catalog"] = unknown_result.get("isError") is True and (unknown.get("errors") or [{}])[0].get("code") == "INVALID_INPUT"

        outside_library = outside / "outside.blend"
        shutil.copy2(asset_library, outside_library)
        outside_result, outside_envelope = call(
            "assign_asset_catalog",
            {"blend_path": str(outside_library), "name": "CatalogCube", "asset_type": "OBJECT", "catalog_id": UUIDS[0], "confirm": True},
        )
        checks["outside_library"] = (
            outside_result.get("isError") is True
            and (outside_envelope.get("errors") or [{}])[0].get("code") == "INVALID_INPUT"
            and sha256(outside_library) == sha_assigned
        )

        missing_asset_result, missing_asset = call(
            "assign_asset_catalog",
            {"blend_path": str(asset_library), "name": "NoSuchAsset", "asset_type": "OBJECT", "catalog_id": UUIDS[0], "confirm": True},
        )
        checks["missing_asset"] = (
            missing_asset_result.get("isError") is True
            and (missing_asset.get("errors") or [{}])[0].get("code") == "OBJECT_NOT_FOUND"
        )

        clear_result, cleared = call(
            "assign_asset_catalog",
            {
                "blend_path": str(asset_library),
                "name": "CatalogCube",
                "asset_type": "OBJECT",
                "catalog_id": "",
                "confirm": True,
                "expected_sha256": sha_assigned,
            },
        )
        clear_data = cleared.get("data") or {}
        clear_backup = Path(clear_data.get("backup_path") or "")
        if clear_backup.is_file():
            backups.append(clear_backup)
        checks["cleared"] = (
            not clear_result.get("isError")
            and clear_data.get("changed") is True
            and str(clear_data.get("catalog_id", "")).lower() == UUIDS[2]
            and str(clear_data.get("previous_catalog_id", "")).lower() == UUIDS[1]
            and clear_backup.is_file()
            and sha256(clear_backup) == sha_assigned
        )

        checks["parent_unchanged"] = (
            len(bpy.context.scene.objects) == object_count
            and bpy.data.filepath == filepath
            and bpy.data.objects.get("CatalogCube") is obj
        )
    finally:
        for path in backups:
            try:
                path.unlink()
            except OSError:
                pass
        try:
            if entry is not None:
                bpy.context.preferences.filepaths.asset_libraries.remove(entry)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(outside, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("ASSET_CATALOGS_OK" if all(checks.values()) else "ASSET_CATALOGS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

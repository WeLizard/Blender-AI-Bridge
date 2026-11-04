# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local asset-library listing, search and append."""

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


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="bridge-assets-"))
    source = tmp / "library.blend"
    library_entry = None
    checks = {}
    try:
        cube = bpy.context.active_object
        cube.name = "AssetCube"
        material = bpy.data.materials.new("AssetMat")
        extra = bpy.data.materials.new("AssetMatExtra")
        extra.use_fake_user = True
        cube.data.materials.append(material)
        bpy.ops.wm.save_as_mainfile(filepath=str(source))

        bpy.ops.wm.read_factory_settings(use_empty=True)
        prefs = bpy.context.preferences.filepaths.asset_libraries
        library_entry = prefs.new(name="ParityAssets", directory=str(tmp))

        listed_result, listed = call("list_asset_libraries", {})
        libraries = (listed.get("data") or {}).get("libraries", [])
        checks["list_success"] = not listed_result.get("isError") and listed.get("status") == "complete"
        checks["library_present"] = any(
            item.get("name") == "ParityAssets" and item.get("exists") and item.get("blend_files") == 1
            for item in libraries
        )

        search_result, search = call("search_asset_library", {"query": "AssetCube", "library": "ParityAssets", "asset_type": "OBJECT"})
        search_items = (search.get("data") or {}).get("items", [])
        checks["search_object"] = (
            not search_result.get("isError")
            and search.get("status") == "complete"
            and any(item.get("name") == "AssetCube" and item.get("asset_type") == "OBJECT" for item in search_items)
        )

        material_result, material_search = call(
            "search_asset_library",
            {"query": "AssetMatExtra", "library": "ParityAssets", "asset_type": "MATERIAL"},
        )
        material_items = (material_search.get("data") or {}).get("items", [])
        checks["search_material"] = any(item.get("name") == "AssetMatExtra" for item in material_items)

        before_objects = set(bpy.data.objects)
        append_result, appended = call(
            "append_library_asset",
            {"blend_path": str(source), "name": "AssetCube", "asset_type": "OBJECT"},
        )
        append_data = appended.get("data") or {}
        checks["append_success"] = (
            not append_result.get("isError")
            and appended.get("status") == "complete"
            and "AssetCube" in append_data.get("added", {}).get("OBJECT", [])
            and "AssetCube" in bpy.data.objects
        )
        checks["append_no_save"] = append_data.get("saved") is False

        after_objects = set(bpy.data.objects)
        before_stale = len(after_objects)
        stale_result, stale = call(
            "append_library_asset",
            {
                "blend_path": str(source),
                "name": "AssetCube",
                "asset_type": "OBJECT",
                "expected_scene_revision": "not-the-current-revision",
            },
        )
        checks["stale_refused"] = (
            stale_result.get("isError") is True
            and code(stale) == "STALE_OBSERVATION"
            and len(bpy.data.objects) == before_stale
        )

        extra_result, extra = call(
            "append_library_asset",
            {"blend_path": str(source), "name": "AssetMatExtra", "asset_type": "MATERIAL"},
        )
        checks["append_material"] = (
            not extra_result.get("isError")
            and extra.get("status") == "complete"
            and "AssetMatExtra" in bpy.data.materials
        )

        missing_result, missing = call(
            "append_library_asset",
            {"blend_path": str(source), "name": "NoSuchAsset", "asset_type": "OBJECT"},
        )
        checks["missing_asset"] = missing_result.get("isError") is True and code(missing) == "OBJECT_NOT_FOUND"

        bad_path_result, bad_path = call(
            "append_library_asset",
            {"blend_path": str(tmp / "missing.blend"), "name": "AssetCube", "asset_type": "OBJECT"},
        )
        checks["bad_path"] = bad_path_result.get("isError") is True and code(bad_path) == "INVALID_INPUT"
        checks["source_intact"] = source.is_file() and source.stat().st_size > 0
    finally:
        try:
            if library_entry is not None:
                bpy.context.preferences.filepaths.asset_libraries.remove(library_entry)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    print(json.dumps({"checks": checks, "source": str(source)}, indent=2))
    print("ASSETS_OK" if all(checks.values()) else "ASSETS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

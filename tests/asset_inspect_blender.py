# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local asset metadata inspection."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def essentials_asset_path():
    version = f"{bpy.app.version[0]}.{bpy.app.version[1]}"
    path = Path(bpy.app.binary_path).parent / version / "datafiles" / "assets" / "nodes" / "compositing_nodes_essentials.blend"
    return path if path.is_file() else None


def main():
    directory = Path(tempfile.mkdtemp(prefix="bridge-asset-inspect-test-"))
    library = directory / "library.blend"
    preview_paths = []
    checks = {}
    try:
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        bpy.ops.mesh.primitive_cube_add(size=1.5, location=(0, 0, 0))
        obj = bpy.context.active_object
        obj.name = "MetaCube"
        obj.asset_mark()
        obj.asset_data.description = "Metadata test cube"
        obj.asset_data.author = "Lizard"
        for tag in ("test", "meta"):
            obj.asset_data.tags.new(tag)
        try:
            obj.asset_data.catalog_id = "test-catalog-uuid"
        except Exception:
            pass
        material = bpy.data.materials.new("MetaMat")
        material.use_nodes = True
        material.asset_mark()
        material.asset_data.description = "Metadata test material"
        material.asset_data.author = "Lizard"
        material.asset_data.tags.new("material")
        bpy.ops.wm.save_as_mainfile(filepath=str(library), copy=True)
        object_count = len(bpy.context.scene.objects)
        filepath = bpy.data.filepath

        result, envelope = call(
            "inspect_asset",
            {"blend_path": str(library), "name": "MetaCube", "asset_type": "OBJECT", "timeout_seconds": 30},
        )
        data = envelope.get("data") or {}
        asset = data.get("asset") or {}
        checks["object_success"] = (
            not result.get("isError")
            and envelope.get("status") == "complete"
            and data.get("read_only") is True
            and data.get("child_blender") is True
            and asset.get("name") == "MetaCube"
            and asset.get("is_asset") is True
            and asset.get("description") == "Metadata test cube"
            and asset.get("author") == "Lizard"
            and set(asset.get("tags") or []) == {"test", "meta"}
            and asset.get("object_type") == "MESH"
            and asset.get("mesh", {}).get("vertices") == 8
            and asset.get("mesh", {}).get("polygons") == 6
            and asset.get("dimensions") == [1.5, 1.5, 1.5]
            and isinstance(asset.get("preview"), dict)
            and "available" in asset["preview"]
        )

        material_result, material_envelope = call(
            "inspect_asset",
            {"blend_path": str(library), "name": "MetaMat", "asset_type": "MATERIAL", "timeout_seconds": 30},
        )
        material_asset = (material_envelope.get("data") or {}).get("asset") or {}
        checks["material_success"] = (
            not material_result.get("isError")
            and material_asset.get("name") == "MetaMat"
            and material_asset.get("description") == "Metadata test material"
            and "material" in (material_asset.get("tags") or [])
            and material_asset.get("is_asset") is True
            and material_asset.get("use_nodes") is True
            and material_asset.get("node_count", 0) >= 2
        )

        no_preview_result, no_preview_envelope = call(
            "inspect_asset",
            {
                "blend_path": str(library),
                "name": "MetaCube",
                "asset_type": "OBJECT",
                "timeout_seconds": 30,
                "include_preview": True,
            },
        )
        no_preview = (((no_preview_envelope.get("data") or {}).get("asset") or {}).get("preview") or {})
        checks["preview_absent"] = (
            not no_preview_result.get("isError")
            and no_preview.get("available") is False
            and no_preview.get("extracted") is False
            and isinstance(no_preview.get("reason"), str)
        )

        essentials = essentials_asset_path()
        checks["essentials_found"] = essentials is not None
        if essentials is not None:
            stored_result, stored_envelope = call(
                "inspect_asset",
                {
                    "blend_path": str(essentials),
                    "name": "Vignette",
                    "asset_type": "NODE_GROUP",
                    "timeout_seconds": 60,
                    "include_preview": True,
                },
            )
            stored_asset = (stored_envelope.get("data") or {}).get("asset") or {}
            stored_preview = stored_asset.get("preview") or {}
            path = Path(stored_preview.get("path") or "")
            if path.is_file():
                preview_paths.append(path)
            checks["preview_extracted"] = (
                not stored_result.get("isError")
                and stored_asset.get("name") == "Vignette"
                and stored_preview.get("available") is True
                and stored_preview.get("extracted") is True
                and stored_preview.get("source") == "stored_id_preview"
                and stored_preview.get("mime") == "image/png"
                and path.is_file()
                and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
                and 0 < stored_preview.get("width", 0) <= 512
                and 0 < stored_preview.get("height", 0) <= 512
                and len(stored_preview.get("sha256") or "") == 64
                and stored_preview.get("bytes") == path.stat().st_size
                and len(stored_preview.get("mean_rgba") or []) == 4
                and 0.9 <= stored_preview.get("mean_rgba")[3] <= 1.0
            )

        missing_result, missing = call(
            "inspect_asset", {"blend_path": str(library), "name": "NoSuchAsset", "asset_type": "OBJECT"}
        )
        checks["missing_asset"] = missing_result.get("isError") is True and code(missing) == "OBJECT_NOT_FOUND"
        bad_type_result, bad_type = call(
            "inspect_asset", {"blend_path": str(library), "name": "MetaCube", "asset_type": "AUDIO"}
        )
        checks["bad_type"] = bad_type_result.get("isError") is True and code(bad_type) == "INVALID_INPUT"
        bad_path_result, bad_path = call(
            "inspect_asset", {"blend_path": str(directory / "missing.blend"), "name": "MetaCube"}
        )
        checks["bad_path"] = bad_path_result.get("isError") is True and code(bad_path) == "INVALID_INPUT"
        checks["parent_unchanged"] = (
            len(bpy.context.scene.objects) == object_count
            and bpy.data.filepath == filepath
            and bpy.data.objects.get("MetaCube") is obj
        )
    finally:
        for path in preview_paths:
            try:
                path.unlink()
            except OSError:
                pass
        shutil.rmtree(directory, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("ASSET_INSPECT_OK" if all(checks.values()) else "ASSET_INSPECT_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local terrain heightmap assets."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool, vision  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    directory = Path(tempfile.mkdtemp(prefix="bridge-terrain-test-"))
    heightmap = directory / "ridge.png"
    checks = {}
    obj = None
    try:
        pixels = np.zeros((16, 16, 4), dtype=np.float32)
        pixels[:, :, 3] = 1.0
        pixels[:, :, 0] = np.linspace(0.0, 1.0, 16, dtype=np.float32)[None, :]
        pixels[:, :, 1] = pixels[:, :, 0]
        pixels[:, :, 2] = pixels[:, :, 0]
        vision._save_array_png(pixels, heightmap)

        list_result, listed = call("list_terrain_assets", {"directory": str(directory)})
        list_data = listed.get("data") or {}
        listed_asset = (list_data.get("assets") or [{}])[0]
        checks["list"] = (
            not list_result.get("isError")
            and list_data.get("exists") is True
            and list_data.get("count") == 1
            and list_data.get("total") == 1
            and listed_asset.get("name") == "ridge"
            and listed_asset.get("width") == 16
            and listed_asset.get("height") == 16
            and listed_asset.get("size_bytes", 0) > 0
            and list_data.get("local_only") is True
        )

        object_count = len(bpy.context.scene.objects)
        filepath = bpy.data.filepath
        import_result, imported = call(
            "import_terrain_asset",
            {"heightmap_path": str(heightmap), "name": "TerrainTest", "size": 4.0, "subdivisions": 8, "height_scale": 2.0},
        )
        data = imported.get("data") or {}
        obj = bpy.data.objects.get("TerrainTest")
        mesh = obj.data if obj else None
        z_values = [round(vertex.co.z, 6) for vertex in mesh.vertices] if mesh else []
        checks["import"] = (
            not import_result.get("isError")
            and obj is not None
            and mesh is not None
            and data.get("object") == "TerrainTest"
            and data.get("image_size") == [16, 16]
            and data.get("subdivisions") == 8
            and data.get("size") == 4.0
            and data.get("counts", {}).get("vertices") == 81
            and data.get("counts", {}).get("polygons") == 64
            and abs(min(z_values) - 0.0) < 0.01
            and abs(max(z_values) - 2.0) < 0.01
            and data.get("bounds", {}).get("min", [0, 0, 99])[0] == -2.0
            and data.get("bounds", {}).get("max", [0, 0, 0])[0] == 2.0
            and data.get("material") == "TerrainTest_Terrain"
            and len(mesh.materials) == 1
            and bpy.context.view_layer.objects.active is obj
            and data.get("saved") is False
            and bpy.data.filepath == filepath
            and len(bpy.context.scene.objects) == object_count + 1
        )

        missing_result, missing = call("import_terrain_asset", {"heightmap_path": str(directory / "missing.png")})
        checks["missing"] = missing_result.get("isError") is True and code(missing) == "INVALID_INPUT"
        bad_subdiv_result, bad_subdiv = call(
            "import_terrain_asset", {"heightmap_path": str(heightmap), "subdivisions": 1}
        )
        checks["bad_subdivisions"] = bad_subdiv_result.get("isError") is True and code(bad_subdiv) == "INVALID_INPUT"
        absent_dir_result, absent_dir = call("list_terrain_assets", {"directory": str(directory / "no-such-dir")})
        checks["absent_directory"] = (
            not absent_dir_result.get("isError")
            and (absent_dir.get("data") or {}).get("exists") is False
            and (absent_dir.get("data") or {}).get("count") == 0
        )
    finally:
        if obj is not None:
            mesh = obj.data
            material = mesh.materials[0] if mesh.materials else None
            bpy.data.objects.remove(obj, do_unlink=True)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
            if material is not None and material.users == 0:
                bpy.data.materials.remove(material)
        shutil.rmtree(directory, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("TERRAIN_OK" if all(checks.values()) else "TERRAIN_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

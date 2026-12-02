# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for OCIO-aware bridge image color spaces."""

import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
import blender_ai_bridge  # noqa: E402
from blender_ai_bridge import principal_auth, revision_context, write_leases  # noqa: E402
from blender_ai_bridge.tools import call_tool, vision  # noqa: E402

STATE = {"context": None, "nonce": 0}
ADMIN = None


def call(name, arguments):
    with principal_auth.scope(ADMIN), write_leases.scope(STATE["context"]):
        result = call_tool(name, arguments)
    if STATE["context"]:
        refreshed = write_leases.MANAGER.private_after_write(ADMIN, STATE["context"])
        if refreshed:
            STATE["context"] = refreshed
    return result, result.get("structuredContent") or {}


def acquire():
    observed = call("observe_write_context", {})[1]
    if "scene_id" not in observed or "revision" not in observed:
        raise RuntimeError(f"Unexpected observe_write_context payload: {observed}")
    STATE["nonce"] += 1
    nonce = f"color-management-{STATE['nonce']}"
    with principal_auth.scope(ADMIN), write_leases.scope(None, nonce):
        result = call_tool(
            "write_lease_acquire",
            {"scene_id": observed["scene_id"], "expected_revision": observed["revision"]},
        )
    if result.get("isError"):
        raise RuntimeError(f"Could not acquire write lease: {result}")
    STATE["context"] = write_leases.MANAGER.private_delivery(ADMIN, nonce)


def release():
    if STATE["context"] is not None:
        call("write_lease_release", {})
        STATE["context"] = None


def main():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_cube_add(size=1.0)
    cube = bpy.context.active_object
    cube.name = "ColorCube"
    directory = Path(tempfile.mkdtemp(prefix="bridge-color-management-"))
    mask_path = directory / "mask.png"
    height_path = directory / "height.png"
    created_objects = []
    created_materials = []
    created_images = []
    checks = {}
    helper_error = ""
    try:
        acquire()
        mask = np.full((8, 8, 4), 0.5, dtype=np.float32)
        mask[:, :, 3] = 1.0
        vision._save_array_png(mask, mask_path)
        vision._save_array_png(mask, height_path)
        existing_image = bpy.data.images.load(str(mask_path), check_existing=False)
        existing_image.name = "ExistingColorMask"
        created_images.append(existing_image)

        result, envelope = call(
            "create_layered_material",
            {
                "object_id": "ColorCube",
                "material_name": "ColorMaskMaterial",
                "layers": [
                    {
                        "name": "Image",
                        "factor": 0.5,
                        "mask": {"type": "image", "image_path": str(mask_path), "uv_map": "UVMap"},
                    }
                ],
            },
        )
        material = bpy.data.materials.get("ColorMaskMaterial")
        if material is not None:
            created_materials.append(material)
        texture_nodes = [node for node in material.node_tree.nodes if node.type == "TEX_IMAGE"] if material else []
        mask_image = texture_nodes[0].image if texture_nodes else None
        if mask_image is not None:
            created_images.append(mask_image)
        checks["existing_color_image_not_repurposed"] = (
            existing_image.colorspace_settings.is_data is False
            and mask_image is not existing_image
        )
        checks["material_mask_is_data"] = (
            not result.get("isError")
            and envelope.get("status") == "complete"
            and mask_image is not None
            and mask_image.colorspace_settings.is_data is True
        )

        inspected_result, inspected = call("inspect_material", {"material_id": "ColorMaskMaterial"})
        entry = ((inspected.get("data") or {}).get("materials") or [{}])[0]
        image_info = (entry.get("images") or [{}])[0]
        checks["inspection_reports_ocio"] = (
            not inspected_result.get("isError")
            and "interop_id" in image_info
            and "is_data" in image_info
            and image_info.get("is_data") is True
        )

        terrain_result, terrain = call(
            "import_terrain_asset",
            {
                "heightmap_path": str(height_path),
                "name": "ColorTerrain",
                "size": 2.0,
                "subdivisions": 2,
                "height_scale": 1.0,
            },
        )
        terrain_object = bpy.data.objects.get("ColorTerrain")
        if terrain_object is not None:
            created_objects.append(terrain_object)
        heights = [vertex.co.z for vertex in terrain_object.data.vertices] if terrain_object else []
        checks["heightmap_is_linear_data"] = (
            not terrain_result.get("isError")
            and terrain.get("status") == "complete"
            and bool(heights)
            and all(abs(value - 0.5) < 0.01 for value in heights)
        )

        try:
            from blender_ai_bridge.tools import color_management
        except Exception as exc:
            helper_error = f"{type(exc).__name__}: {exc}"
            checks["helper_import"] = False
        else:
            checks["helper_import"] = True
            helper_image = bpy.data.images.new("ColorHelperImage", width=1, height=1)
            created_images.append(helper_image)
            color_management.set_image_colorspace(helper_image, "srgb")
            settings = helper_image.colorspace_settings
            checks["helper_srgb"] = settings.is_data is False and "srgb" in settings.name.lower()
            checks["helper_srgb_interop"] = settings.interop_id in {"srgb", "srgb_rec709_scene", "srgb_rec709_display"}
            color_management.set_image_colorspace(helper_image, "data")
            checks["helper_data"] = helper_image.colorspace_settings.is_data is True
            try:
                color_management.set_image_colorspace(helper_image, "unsupported")
            except ValueError:
                checks["helper_rejects_unknown_role"] = True
            else:
                checks["helper_rejects_unknown_role"] = False

            class NonRec709Settings:
                bl_rna = SimpleNamespace(
                    properties={
                        "interop_id": SimpleNamespace(
                            enum_items=[SimpleNamespace(identifier=value) for value in ("NONE", "srgb_ap1")]
                        )
                    }
                )

                def __init__(self):
                    self.is_data = False
                    self._name = "Raw"
                    self._interop_id = "NONE"

                @property
                def name(self):
                    return self._name

                @name.setter
                def name(self, value):
                    if value == "sRGB":
                        self._name = "sRGB AP1"
                        self._interop_id = "srgb_ap1"
                    else:
                        self._name = value

                @property
                def interop_id(self):
                    return self._interop_id

                @interop_id.setter
                def interop_id(self, value):
                    if value == "srgb":
                        raise TypeError("generic srgb is unavailable")
                    self._interop_id = value

            non_rec709_image = SimpleNamespace(colorspace_settings=NonRec709Settings())
            try:
                color_management.set_image_colorspace(non_rec709_image, "srgb")
            except RuntimeError:
                checks["helper_rejects_non_rec709"] = True
            else:
                checks["helper_rejects_non_rec709"] = False

            class LegacySettings:
                __slots__ = ("is_data", "_name")

                def __init__(self):
                    self.is_data = False
                    self._name = "Raw"

                @property
                def name(self):
                    return self._name

                @name.setter
                def name(self, value):
                    self._name = value

            legacy_data_image = SimpleNamespace(colorspace_settings=LegacySettings())
            try:
                color_management.set_image_colorspace(legacy_data_image, "data")
                checks["legacy_data"] = legacy_data_image.colorspace_settings.is_data is True
            except Exception:
                checks["legacy_data"] = False
            legacy_srgb_image = SimpleNamespace(colorspace_settings=LegacySettings())
            try:
                color_management.set_image_colorspace(legacy_srgb_image, "srgb")
                checks["legacy_srgb"] = (
                    legacy_srgb_image.colorspace_settings.is_data is False
                    and legacy_srgb_image.colorspace_settings.name == "sRGB"
                )
            except Exception:
                checks["legacy_srgb"] = False
    finally:
        release()
        for obj in reversed(created_objects):
            mesh = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        for material in reversed(created_materials):
            if material.users == 0:
                bpy.data.materials.remove(material)
        for image in reversed(created_images):
            if image.users == 0:
                bpy.data.images.remove(image)
        shutil.rmtree(directory, ignore_errors=True)

    summary = {"checks": checks}
    if helper_error:
        summary["helper_error"] = helper_error
    print(json.dumps(summary, indent=2))
    print("COLOR_MANAGEMENT_OK" if all(checks.values()) else "COLOR_MANAGEMENT_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    credential = "fixture-local-admin"
    principal_auth.AUTHORITY = principal_auth.Authority(credential)
    write_leases.MANAGER = write_leases.LeaseManager(principal_auth.AUTHORITY.validate)
    revision_context.initialize(principal_auth.AUTHORITY.host_epoch)
    ADMIN = principal_auth.AUTHORITY.authenticate(credential)
    with principal_auth.scope(ADMIN):
        sys.exit(main())

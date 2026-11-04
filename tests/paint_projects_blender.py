# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for local paint-layer project presets."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool, paint_projects  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    directory = Path(tempfile.mkdtemp(prefix="bridge-paint-projects-test-"))
    previous = paint_projects.PAINT_PROJECTS_ROOT
    paint_projects.PAINT_PROJECTS_ROOT = directory / "projects"
    checks = {}
    try:
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        bpy.ops.mesh.primitive_cube_add(size=1.0)
        source = bpy.context.object
        source.name = "ProjectSource"
        bpy.ops.mesh.primitive_uv_sphere_add(radius=1.0)
        target = bpy.context.object
        target.name = "ProjectTarget"
        object_count = len(bpy.context.scene.objects)
        filepath = bpy.data.filepath

        created_result, created = call(
            "create_layered_material",
            {
                "object_id": "ProjectSource",
                "material_name": "ProjectSourceMat",
                "base_color": [0.4, 0.6, 0.2, 1],
                "roughness": 0.4,
                "metallic": 0.1,
                "base_channels": {"ior": 1.6, "coat_weight": 0.2},
                "layers": [
                    {
                        "name": "Skin",
                        "color": [0.8, 0.5, 0.3, 1],
                        "factor": 0.7,
                        "blend_type": "MULTIPLY",
                        "mask": {"type": "noise", "scale": 9.0, "contrast": 0.7, "detail": 3.0},
                        "channels": {"roughness": 0.3, "emission_color": [1.0, 0.2, 0.1, 1.0]},
                        "normal": {"strength": 0.4, "distance": 0.2},
                    },
                    {"name": "Plain", "color": [0.1, 0.2, 0.3, 1], "factor": 0.2},
                ],
            },
        )
        checks["source_created"] = not created_result.get("isError")

        save_result, saved = call(
            "save_paint_project",
            {"material_id": "ProjectSourceMat", "project_name": "Skin Preset"},
        )
        project = (saved.get("data") or {}).get("project") or {}
        project_path = Path(project.get("path") or "")
        checks["save"] = (
            not save_result.get("isError")
            and saved.get("status") == "complete"
            and project.get("project_name") == "Skin Preset"
            and project.get("source_material") == "ProjectSourceMat"
            and project.get("layer_count") == 2
            and set(project.get("channels") or []) == {"roughness", "emission_color"}
            and project_path.is_file()
            and isinstance(project.get("created_at"), str)
            and isinstance(project.get("updated_at"), str)
        )
        stored = json.loads(project_path.read_text(encoding="utf-8")) if project_path.is_file() else {}
        checks["stored"] = (
            stored.get("format") == 1
            and stored.get("base_color") == [0.4, 0.6, 0.2, 1.0]
            and stored.get("base_channels", {}).get("ior") == 1.6
            and stored.get("base_channels", {}).get("coat_weight") == 0.2
            and stored.get("layers", [{}])[0].get("mask", {}).get("type") == "noise"
            and stored.get("layers", [{}])[0].get("channels", {}).get("emission_color") == [1.0, 0.2, 0.1, 1.0]
        )

        list_result, listed = call("list_paint_projects", {"limit": 10})
        checks["list"] = (
            not list_result.get("isError")
            and (listed.get("data") or {}).get("count") == 1
            and (listed.get("data") or {}).get("total") == 1
            and (listed.get("data") or {}).get("projects", [{}])[0].get("project_name") == "Skin Preset"
        )

        load_result, loaded = call(
            "load_paint_project",
            {"project_name": "Skin Preset", "object_id": "ProjectTarget", "material_name": "LoadedSkin"},
        )
        material_data = (loaded.get("data") or {}).get("material") or {}
        layers = {entry.get("name"): entry for entry in material_data.get("layers") or []}
        skin = layers.get("Skin") or {}
        plain = layers.get("Plain") or {}
        material = bpy.data.materials.get("LoadedSkin")
        principled = next((node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED"), None) if material else None
        checks["load"] = (
            not load_result.get("isError")
            and material is not None
            and target.material_slots
            and target.material_slots[0].material == material
            and material_data.get("base_color") == [0.4, 0.6, 0.2, 1.0]
            and material_data.get("base_channels", {}).get("ior") == 1.6
            and material_data.get("base_channels", {}).get("coat_weight") == 0.2
            and material_data.get("base_channels", {}).get("roughness") == 0.4
            and material_data.get("base_channels", {}).get("metallic") == 0.1
            and skin.get("color") == [0.8, 0.5, 0.3, 1.0]
            and skin.get("factor") == 0.7
            and skin.get("blend_type") == "MULTIPLY"
            and (skin.get("mask") or {}).get("type") == "noise"
            and (skin.get("mask") or {}).get("scale") == 9.0
            and (skin.get("mask") or {}).get("contrast") == 0.7
            and (skin.get("mask") or {}).get("detail") == 3.0
            and (skin.get("channels") or {}).get("roughness", {}).get("value") == 0.3
            and (skin.get("channels") or {}).get("emission_color", {}).get("value") == [1.0, 0.2, 0.1, 1.0]
            and (skin.get("normal") or {}).get("strength") == 0.4
            and (skin.get("normal") or {}).get("distance") == 0.2
            and plain.get("factor") == 0.2
            and principled is not None
            and principled.inputs["Roughness"].is_linked
            and principled.inputs["Emission Color"].is_linked
            and abs(float(principled.inputs["Coat Weight"].default_value) - 0.2) < 1e-6
            and abs(float(principled.inputs["IOR"].default_value) - 1.6) < 1e-6
        )

        call("set_paint_layer", {"material_id": "ProjectSourceMat", "layer_name": "Plain", "factor": 0.9})
        updated_result, updated = call(
            "save_paint_project",
            {"material_id": "ProjectSourceMat", "project_name": "Skin Preset"},
        )
        updated_data = json.loads(project_path.read_text(encoding="utf-8")) if project_path.is_file() else {}
        _, listed_after = call("list_paint_projects", {})
        checks["update"] = (
            not updated_result.get("isError")
            and (listed_after.get("data") or {}).get("count") == 1
            and (updated_data.get("layers") or [{}])[1].get("factor") == 0.9
        )

        missing_result, missing = call(
            "load_paint_project", {"project_name": "No Such Project", "object_id": "ProjectTarget"}
        )
        checks["missing"] = missing_result.get("isError") is True and code(missing) == "PROJECT_NOT_FOUND"
        bad_name_result, bad_name = call("save_paint_project", {"material_id": "ProjectSourceMat", "project_name": "../evil"})
        checks["bad_name"] = bad_name_result.get("isError") is True and code(bad_name) == "INVALID_INPUT"

        remove_result, removed = call("remove_paint_project", {"project_name": "Skin Preset"})
        _, listed_empty = call("list_paint_projects", {})
        checks["remove"] = (
            not remove_result.get("isError")
            and (removed.get("data") or {}).get("removed") is True
            and (listed_empty.get("data") or {}).get("count") == 0
            and not project_path.is_file()
        )
        checks["parent_unchanged"] = (
            len(bpy.context.scene.objects) == object_count
            and bpy.data.filepath == filepath
            and bpy.data.objects.get("ProjectSource") is source
            and bpy.data.objects.get("ProjectTarget") is target
        )
    finally:
        paint_projects.PAINT_PROJECTS_ROOT = previous
        shutil.rmtree(directory, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("PAINT_PROJECTS_OK" if all(checks.values()) else "PAINT_PROJECTS_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

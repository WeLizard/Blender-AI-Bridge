"""Native isolated render acceptance: distinct views, visibility and pixels."""

import hashlib
import json
from pathlib import Path
import sys
import unittest
import uuid
import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))
from blender_ai_bridge.tools import slot_render as render, slots

EVIDENCE = ROOT / ".studio-cache/s2-typed-20261104" / ("render-" + uuid.uuid4().hex)
EVIDENCE.mkdir()


def read_pixels(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        return tuple(image.size), list(image.pixels[:])
    finally:
        bpy.data.images.remove(image)


class Rendering(unittest.TestCase):
    def test_views_cleanup_cancellation_and_failure(self):
        slots.CHILD = {"directory": str(EVIDENCE)}
        scene = bpy.context.scene
        cube = scene.objects["Cube"]
        cube.scale = (1.4, 0.6, 1)
        material = bpy.data.materials.new("RenderTestRed")
        material.use_nodes = True
        shader = material.node_tree.nodes.get("Principled BSDF")
        shader.inputs["Base Color"].default_value = (1, 0.01, 0.01, 1)
        shader.inputs["Emission Color"].default_value = (1, 0.01, 0.01, 1)
        shader.inputs["Emission Strength"].default_value = 1
        cube.data.materials.clear()
        cube.data.materials.append(material)
        scene.render.film_transparent = True
        scene.render.use_compositing = True
        scene.render.use_sequencer = True
        scene.render.use_border = True
        scene.render.use_crop_to_border = True
        scene.render.resolution_percentage = 67
        scene.render.pixel_aspect_x = 1.4
        scene.render.image_settings.file_format = "OPEN_EXR"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "32"
        scene.cycles.samples = 13
        scene.eevee.taa_render_samples = 7
        scene.frame_set(37, subframe=0.5)
        render_fields = (
            "engine",
            "filepath",
            "resolution_x",
            "resolution_y",
            "resolution_percentage",
            "film_transparent",
            "use_compositing",
            "use_sequencer",
            "use_file_extension",
            "use_border",
            "use_crop_to_border",
            "pixel_aspect_x",
            "pixel_aspect_y",
            "use_multiview",
        )
        image_fields = ("file_format", "color_mode", "color_depth")

        def snapshot():
            return {
                "camera": scene.camera,
                "frame": (scene.frame_current, scene.frame_subframe),
                "render": {p: getattr(scene.render, p) for p in render_fields},
                "image": {
                    p: getattr(scene.render.image_settings, p) for p in image_fields
                },
                "samples": (scene.cycles.samples, scene.eevee.taa_render_samples),
                "visibility": {o.name: o.hide_render for o in scene.objects},
                "objects": set(bpy.data.objects),
                "cameras": set(bpy.data.cameras),
                "lights": set(bpy.data.lights),
                "images": {i for i in bpy.data.images if i.type != "RENDER_RESULT"},
            }

        before = snapshot()
        view_a = {
            "generated_camera": {
                "projection": "ORTHO",
                "target": [0, 0, 0],
                "direction": [0, -8, 0],
                "ortho_scale": 6,
            },
            "hide_render": {"Cube": False},
        }
        view_b = {
            "generated_camera": {
                "projection": "ORTHO",
                "target": [0, 0, 0],
                "direction": [-8, 0, 0],
                "ortho_scale": 6,
            },
            "hide_render": {"Cube": False},
        }
        hidden = {**view_a, "hide_render": {"Cube": True}}
        specification = {
            "views": [view_a, view_b, hidden] * 6,
            "width": 64,
            "height": 48,
            "samples": 1,
            "engine": "BLENDER_EEVEE",
            "lighting_preset": "studio",
        }
        frozen = render.validate_spec(specification)
        json.dumps(frozen, allow_nan=False)
        for bad in (
            {**specification, "views": [{"camera": "Missing"}]},
            {
                **specification,
                "views": [
                    {"camera": "Camera", "generated_camera": view_a["generated_camera"]}
                ],
            },
        ):
            with self.assertRaises(ValueError):
                render.validate_spec(bad)
        for kind in ("keyframe", "driver"):
            if kind == "keyframe":
                cube.keyframe_insert(data_path="hide_render", frame=37)
            else:
                cube.driver_add("hide_render").driver.expression = "0"
            with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
                render.validate_spec(specification)
            directory = EVIDENCE / ("render_conflict_" + kind)
            directory.mkdir()
            with self.assertRaisesRegex(ValueError, "ANIMATED_CHANNEL_CONFLICT"):
                render.render_batch(frozen, directory, lambda: False, lambda _: None)
            self.assertFalse(any(directory.iterdir()))
            cube.animation_data_clear()
        self.assertEqual(snapshot(), before)
        directory = EVIDENCE / "render_native_full"
        directory.mkdir()
        progress = []

        def observed_progress(value):
            self.assertFalse(scene.render.use_compositing)
            self.assertFalse(scene.render.use_sequencer)
            index = value["completed"] - 1
            self.assertEqual(cube.hide_render, index % 3 == 2)
            progress.append(value)

        result = render.render_batch(
            frozen, directory, lambda: False, observed_progress
        )
        self.assertEqual(result["completed"], 18)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["artifacts"]), 19)
        self.assertEqual(len(progress), 18)
        sheet = result["contact_sheet"]
        self.assertEqual((sheet["width"], sheet["height"]), (1152, 576))
        self.assertEqual(len(sheet["cells"]), 18)
        sheet_size, sheet_pixels = read_pixels(sheet["path"])
        self.assertEqual(sheet_size, (1152, 576))
        frame_pixels = []
        for index, artifact in enumerate(result["artifacts"]):
            self.assertEqual(
                hashlib.sha256(Path(artifact["path"]).read_bytes()).hexdigest(),
                artifact["sha256"],
            )
            if artifact["kind"] != "view":
                continue
            size, pixels = read_pixels(artifact["path"])
            self.assertEqual(size, (64, 48))
            rgb = [pixels[i + j] for i in range(0, len(pixels), 4) for j in range(3)]
            foreground = sum(
                pixels[i] > 0.5 and pixels[i] > pixels[i + 1] * 2
                for i in range(0, len(pixels), 4)
            )
            if index % 3 == 2:
                self.assertEqual(foreground, 0)
            else:
                self.assertGreater(max(rgb), 0.3)
                self.assertGreater(foreground, 30)
            frame_pixels.append(rgb)
            cell = sheet["cells"][index]
            self.assertEqual(cell["view_index"], index)
            self.assertEqual(cell["camera"], frozen["views"][index]["camera"])
            image = bpy.data.images.load(artifact["path"], check_existing=False)
            try:
                image.scale(192, 144)
                scaled = list(image.pixels[:])
            finally:
                bpy.data.images.remove(image)
            # Compare the actual resized frame to the corresponding sheet tile.
            x0 = cell["column"] * 192
            y0 = (2 - cell["row_from_top"]) * 192 + 24
            for y in range(0, 144, 11):
                for x in range(0, 192, 13):
                    a = (y * 192 + x) * 4
                    b = ((y0 + y) * 1152 + x0 + x) * 4
                    for channel in range(4):
                        self.assertAlmostEqual(
                            scaled[a + channel], sheet_pixels[b + channel], delta=0.025
                        )
        self.assertNotEqual(frame_pixels[0], frame_pixels[1])
        self.assertNotEqual(frame_pixels[0], frame_pixels[2])
        (EVIDENCE / "render_native_result.json").write_text(
            json.dumps(result, indent=2)
        )
        self.assertEqual(snapshot(), before)
        directory = EVIDENCE / "render_native_cancel"
        directory.mkdir()
        progress = []
        cancelled = render.render_batch(
            frozen, directory, lambda: len(progress) >= 2, progress.append
        )
        self.assertEqual(
            (cancelled["status"], cancelled["completed"]), ("cancelled", 2)
        )
        self.assertEqual(len(cancelled["contact_sheet"]["cells"]), 2)
        self.assertEqual(snapshot(), before)
        directory = EVIDENCE / "render_native_failure"
        directory.mkdir()

        def failure(_):
            raise RuntimeError("injected progress failure")

        with self.assertRaisesRegex(RuntimeError, "injected"):
            render.render_batch(frozen, directory, lambda: False, failure)
        self.assertEqual(snapshot(), before)
        existing = render.validate_spec(
            {**specification, "views": [{"camera": "Camera"}]}
        )
        self.assertEqual(existing["views"][0]["camera"]["projection"], "PERSP")


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(Rendering)
    )
    print(
        "SLOT_RENDER_RESULT "
        + json.dumps({"tests": result.testsRun, "success": result.wasSuccessful()})
    )
    if not result.wasSuccessful():
        raise RuntimeError("Render helper native acceptance failed")

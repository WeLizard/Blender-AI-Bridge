"""Focused regression tests for legacy render operator cancellation."""

import ast
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools/render.py"


class Attrs:
    def __init__(self, **values):
        self.__dict__.update(values)


def load_render_final(operator_result):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_render_final")
    namespace = {
        "Path": Path,
        "ToolError": ValueError,
        "_resolve_engine": lambda engine: "BLENDER_EEVEE_NEXT",
        "bpy": Attrs(
            context=Attrs(scene=Attrs(
                render=Attrs(resolution_x=64, resolution_y=48, resolution_percentage=75,
                             engine="CYCLES", filepath="original", image_settings=Attrs(file_format="OPEN_EXR", compression=7)),
                cycles=Attrs(samples=9),
            )),
            ops=Attrs(render=Attrs(render=lambda **kwargs: operator_result)),
        ),
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace["_render_final"], namespace["bpy"].context.scene


def load_render_opengl(operator_result, operator=None):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_render_opengl")
    class Region:
        def __init__(self):
            self._perspective = "PERSP"
            self.view_rotation = [1, 2, 3, 4]
            self.view_location = [5, 6, 7]
            self.view_distance = 9
            self.view_camera_offset = [0.2, -0.3]
            self.view_camera_zoom = 4
        @property
        def view_perspective(self): return self._perspective
        @view_perspective.setter
        def view_perspective(self, value):
            self._perspective = value
            self.view_rotation = [99]
            self.view_location = [99]
            self.view_distance = 99
            self.view_camera_offset = [99]
            self.view_camera_zoom = 99
    region_3d = Region()
    area = Attrs(type="VIEW_3D", regions=[Attrs(type="WINDOW")],
                 spaces=Attrs(active=Attrs(region_3d=region_3d)))
    scene = Attrs(camera=object(), render=Attrs(filepath="original", resolution_x=1920,
                  resolution_y=1080, resolution_percentage=75,
                  image_settings=Attrs(file_format="OPEN_EXR")))
    def strict_opengl(write_still, view_context):
        return operator_result
    def view_camera():
        region_3d.view_perspective = "CAMERA"
    bpy = Attrs(context=Attrs(window=Attrs(screen=Attrs(areas=[area])),
                             scene=scene, temp_override=lambda **kw: nullcontext()),
                ops=Attrs(render=Attrs(opengl=operator or strict_opengl),
                          view3d=Attrs(view_camera=view_camera)))
    namespace={"Path":Path,"ToolError":ValueError,"bpy":bpy}
    exec(compile(ast.Module(body=[function], type_ignores=[]),str(SOURCE),"exec"),namespace)
    return namespace["_render_opengl"], bpy, region_3d


class LegacyRenderCancellation(unittest.TestCase):
    def test_existing_output_is_preserved_and_operator_is_not_called(self):
        render, scene = load_render_final({"CANCELLED"})
        def unexpected(**kwargs):
            self.fail("operator called for existing output")
        render.__globals__["bpy"].ops.render.render = unexpected
        original = (scene.render.resolution_x, scene.render.engine, scene.render.filepath,
                    scene.render.image_settings.file_format, scene.cycles.samples)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "old.png"
            target.write_bytes(b"stale image")
            with self.assertRaisesRegex(ValueError, "OUTPUT_EXISTS"):
                render(target, 128, 96, "auto", 4)
            self.assertEqual(target.read_bytes(), b"stale image")
        self.assertEqual((scene.render.resolution_x, scene.render.engine, scene.render.filepath,
                          scene.render.image_settings.file_format, scene.cycles.samples), original)

    def test_cancelled_new_output_raises_restoring_settings(self):
        render, scene = load_render_final({"CANCELLED"})
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "new.png"
            with self.assertRaisesRegex(ValueError, "cancelled by Blender"):
                render(target, 128, 96, "auto", 4)
            self.assertFalse(target.exists())
        self.assertEqual(scene.render.filepath, "original")
        self.assertEqual(scene.render.resolution_x, 64)
        self.assertEqual(scene.render.engine, "CYCLES")
        self.assertEqual(scene.cycles.samples, 9)

    def test_viewport_preserves_existing_output_without_operator_call(self):
        render, bpy, region = load_render_opengl({"FINISHED"})
        def unexpected(**kwargs): self.fail("viewport operator called for existing output")
        bpy.ops.render.opengl = unexpected
        bpy.ops.view3d.view_camera = unexpected
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"old.png"; target.write_bytes(b"owner image")
            with self.assertRaisesRegex(ValueError,"OUTPUT_EXISTS"):
                render(target,"current")
            self.assertEqual(target.read_bytes(),b"owner image")
        self.assertEqual(region.view_perspective,"PERSP")

    def test_viewport_cancellation_refuses_success(self):
        render, bpy, region = load_render_opengl({"CANCELLED"})
        scene = bpy.context.scene
        before = (scene.render.filepath, scene.render.image_settings.file_format)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError,"cancelled by Blender"):
                render(Path(directory)/"new.png","current")
        self.assertEqual((scene.render.filepath, scene.render.image_settings.file_format), before)
        self.assertEqual(region.view_perspective,"PERSP")

    def test_viewport_uses_scene_path_png_and_restores_settings_on_success(self):
        render, bpy, region = load_render_opengl({"FINISHED"})
        scene = bpy.context.scene
        before = (vars(scene.render).copy(), vars(scene.render.image_settings).copy(), vars(region).copy())
        observed = {}

        def strict_opengl(write_still, view_context):
            observed.update(write_still=write_still, view_context=view_context,
                            filepath=scene.render.filepath,
                            file_format=scene.render.image_settings.file_format,
                            resolution=(scene.render.resolution_x, scene.render.resolution_y,
                                        scene.render.resolution_percentage))
            Path(scene.render.filepath).write_bytes(b"PNG output")
            return {"FINISHED"}

        bpy.ops.render.opengl = strict_opengl
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "requested.png"
            self.assertTrue(render(target, "camera", 256, 256))
            self.assertEqual(target.read_bytes(), b"PNG output")
            self.assertEqual(observed, {"write_still": True, "view_context": True,
                                        "filepath": str(target), "file_format": "PNG",
                                        "resolution": (256, 256, 100)})
        self.assertEqual(vars(scene.render), before[0])
        self.assertEqual(vars(scene.render.image_settings), before[1])
        self.assertEqual(region.view_perspective, "PERSP")
        for key in ("view_rotation", "view_location", "view_distance", "view_camera_offset", "view_camera_zoom"):
            self.assertEqual(getattr(region, key), before[2][key])

    def test_viewport_restores_settings_when_operator_raises(self):
        render, bpy, region = load_render_opengl({"FINISHED"})
        scene = bpy.context.scene
        before = (vars(scene.render).copy(), vars(scene.render.image_settings).copy(), vars(region).copy())

        def broken_opengl(write_still, view_context):
            self.assertEqual(scene.render.filepath, self.target)
            self.assertEqual(scene.render.image_settings.file_format, "PNG")
            raise RuntimeError("operator failure")

        bpy.ops.render.opengl = broken_opengl
        with tempfile.TemporaryDirectory() as directory:
            self.target = str(Path(directory) / "requested.png")
            with self.assertRaisesRegex(RuntimeError, "operator failure"):
                render(Path(self.target), "camera", 256, 256)
        self.assertEqual(vars(scene.render), before[0])
        self.assertEqual(vars(scene.render.image_settings), before[1])
        self.assertEqual(region.view_perspective, "PERSP")
        for key in ("view_rotation", "view_location", "view_distance", "view_camera_offset", "view_camera_zoom"):
            self.assertEqual(getattr(region, key), before[2][key])

    def test_viewport_cancelled_restores_all_view_and_render_fields(self):
        render, bpy, region = load_render_opengl({"CANCELLED"})
        scene = bpy.context.scene
        before = (vars(scene.render).copy(), vars(scene.render.image_settings).copy(), vars(region).copy())
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "cancelled by Blender"):
                render(Path(directory) / "cancel.png", "camera", 256, 256)
        self.assertEqual(vars(scene.render), before[0])
        self.assertEqual(vars(scene.render.image_settings), before[1])
        self.assertEqual(region.view_perspective, "PERSP")
        for key in ("view_rotation", "view_location", "view_distance", "view_camera_offset", "view_camera_zoom"):
            self.assertEqual(getattr(region, key), before[2][key])

    def test_unknown_final_result_raises_restoring_all_settings(self):
        render, scene = load_render_final({"PASS_THROUGH"})
        before = (vars(scene.render).copy(), vars(scene.render.image_settings).copy(), scene.cycles.samples)
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"new.png"
            with self.assertRaisesRegex(ValueError,"did not finish"):
                render(target,128,96,"auto",4)
            self.assertFalse(target.exists())
        self.assertEqual(vars(scene.render),before[0])
        self.assertEqual(vars(scene.render.image_settings),before[1])
        self.assertEqual(scene.cycles.samples,before[2])

    def test_unknown_viewport_result_raises_restoring_perspective(self):
        render, bpy, region = load_render_opengl({"PASS_THROUGH"})
        scene = bpy.context.scene
        before_render = (vars(scene.render).copy(), vars(scene.render.image_settings).copy())
        before_view = {name: (getattr(region, name).copy() if hasattr(getattr(region, name), "copy")
                              else getattr(region, name)) for name in
                       ("view_perspective", "view_rotation", "view_location", "view_distance",
                        "view_camera_offset", "view_camera_zoom")}
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"new.png"
            with self.assertRaisesRegex(ValueError,"did not finish"):
                render(target,"camera",256,256)
            self.assertFalse(target.exists())
        self.assertEqual(vars(scene.render), before_render[0])
        self.assertEqual(vars(scene.render.image_settings), before_render[1])
        for name, value in before_view.items():
            self.assertEqual(getattr(region, name), value)

    def test_finished_result_returns_engine(self):
        render, _scene = load_render_final({"FINISHED"})
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(render(Path(directory) / "new.png", 0, 0, "auto", 0), "BLENDER_EEVEE_NEXT")

    def test_fast_viewport_forwards_dimensions_without_final_fallback(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in
                     {"render_viewport", "_preflight_render_viewport", "_preflight_empty_compositor"}]
        calls = []
        scene = Attrs(camera=object(), render=Attrs(engine="BLENDER_EEVEE_NEXT"))
        namespace = {
            "VIEW_DIRECTIONS": set(), "ToolError": ValueError,
            "bpy": Attrs(context=Attrs(scene=scene)),
            "_unique_path": lambda _prefix: Path("unused.png"),
            "_render_opengl": lambda *args: calls.append(args) or True,
            "_render_final": lambda *args: self.fail("unexpected final fallback"),
            "_image_result": lambda path, metadata: (path, metadata),
            "_overlay_snapshot": lambda path, capture=None, camera=None: None,
        }
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(SOURCE), "exec"), namespace)
        namespace["render_viewport"](width=256, height=256, view="current", quality="fast")
        self.assertEqual(calls, [(Path("unused.png"), "current", 256, 256, {})])


if __name__ == "__main__":
    unittest.main()

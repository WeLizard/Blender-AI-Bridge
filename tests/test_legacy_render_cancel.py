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


def load_render_opengl(operator_result):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_render_opengl")
    region_3d = Attrs(view_perspective="PERSP")
    area = Attrs(type="VIEW_3D", regions=[Attrs(type="WINDOW")],
                 spaces=Attrs(active=Attrs(region_3d=region_3d)))
    bpy = Attrs(context=Attrs(window=Attrs(screen=Attrs(areas=[area])),
                             scene=Attrs(camera=None), temp_override=lambda **kw: nullcontext()),
                ops=Attrs(render=Attrs(opengl=lambda **kw: operator_result)))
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
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"old.png"; target.write_bytes(b"owner image")
            with self.assertRaisesRegex(ValueError,"OUTPUT_EXISTS"):
                render(target,"current")
            self.assertEqual(target.read_bytes(),b"owner image")
        self.assertEqual(region.view_perspective,"PERSP")

    def test_viewport_cancellation_refuses_success(self):
        render, _bpy, region = load_render_opengl({"CANCELLED"})
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError,"cancelled by Blender"):
                render(Path(directory)/"new.png","current")
        self.assertEqual(region.view_perspective,"PERSP")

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
        render, _bpy, region = load_render_opengl({"PASS_THROUGH"})
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"new.png"
            with self.assertRaisesRegex(ValueError,"did not finish"):
                render(target,"current")
            self.assertFalse(target.exists())
        self.assertEqual(region.view_perspective,"PERSP")

    def test_finished_result_returns_engine(self):
        render, _scene = load_render_final({"FINISHED"})
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(render(Path(directory) / "new.png", 0, 0, "auto", 0), "BLENDER_EEVEE_NEXT")


if __name__ == "__main__":
    unittest.main()

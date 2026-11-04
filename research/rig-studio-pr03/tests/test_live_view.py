"""Contract tests for exact region addressing and atomic offscreen publication."""

from contextlib import contextmanager, nullcontext
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from rig_studio import live_view
from rig_studio.core import StudioError


class Fake:
    def __init__(self, pointer, **attributes):
        self.pointer = pointer
        self.__dict__.update(attributes)

    def as_pointer(self):
        return self.pointer


class View(Fake):
    def update(self):
        self.updates += 1


class Area(Fake):
    def tag_redraw(self):
        self.redraws += 1


class Context(Fake):
    @contextmanager
    def temp_override(self, **kwargs):
        previous = getattr(self, "region_data", None)
        self.region_data = kwargs["region"].view
        try:
            yield
        finally:
            self.region_data = previous


def fixture():
    views = [View(40 + i, view_perspective="PERSP", view_rotation=(1, 0, 0, 0),
                  view_location=(0, 0, 0), view_distance=5.0, updates=0,
                  show_sync_view=False, lock_rotation=False)
             for i in range(4)]
    regions = [Fake(30 + i, type="WINDOW", x=i * 320, y=0, width=320,
                    height=240, view=views[i]) for i in range(4)]
    space = Fake(70, overlay=Fake(71, show_overlays=True),
                 shading=Fake(72, type="SOLID"), region_quadviews=views,
                 region_3d=views[0], lock_camera=False, lock_object=None, clip_start=0.01,
                 clip_end=1000.0, lens=50.0)
    area = Area(20, type="VIEW_3D", x=0, y=0, width=1280, height=240,
                regions=regions, spaces=Fake(73, active=space), redraws=0)
    scene = Fake(80, name="Scene")
    window = Fake(1, scene=scene, workspace=Fake(2, name="Rig Studio"),
                  screen=Fake(3, name="Screen", areas=[area]))
    context = Context(99, window_manager=Fake(100, windows=[window]), view_layer=Fake(101))
    return context, area, regions, views


class Vector(tuple):
    def __new__(cls, values):
        return super().__new__(cls, values)

    def __sub__(self, other):
        return Vector(a - b for a, b in zip(self, other))


class Quaternion(tuple):
    def __new__(cls, values, *_args):
        return super().__new__(cls, values)

    @property
    def magnitude(self):
        return sum(x * x for x in self) ** .5

    def inverted(self):
        return self

    def __matmul__(self, other):
        return Vector(other)


def mathutils_stub():
    return types.SimpleNamespace(Vector=Vector, Quaternion=Quaternion, Euler=object)


class LiveViewTests(unittest.TestCase):
    def setUp(self):
        self.bpy_patch = patch.dict(sys.modules, {"bpy": types.SimpleNamespace(
            app=types.SimpleNamespace(background=False))})
        self.bpy_patch.start()
        self.addCleanup(self.bpy_patch.stop)

    def test_inspect_maps_each_region_to_its_actual_view(self):
        context, target_area, _, views = fixture()
        views[1].view_distance = 13
        views[1].lock_rotation = True
        views[2].show_sync_view = True
        target_area.spaces.active.lock_object = Fake(88, name="CameraTarget")
        target_area.spaces.active.lock_camera = True
        area = live_view.inspect(context)["windows"][0]["areas"][0]
        self.assertEqual(area["area_id"], "0x14")
        self.assertEqual([item["region_id"] for item in area["regions"]], ["0x1e", "0x1f", "0x20", "0x21"])
        self.assertEqual([item["view"]["distance"] for item in area["regions"]], [5, 13, 5, 5])
        self.assertEqual(area["views"][1]["distance"], 13)
        self.assertTrue(area["regions"][1]["lock_rotation"])
        self.assertTrue(area["regions"][2]["show_sync_view"])
        self.assertTrue(area["lock_camera"])
        self.assertEqual(area["lock_object"], "CameraTarget")

    def test_zoom_only_changes_exact_region_and_rejects_stale_region(self):
        context, area, _, views = fixture()
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1f", "action": "zoom", "factor": 2}
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}):
            result = live_view.navigate(context, command)
            self.assertEqual(result["before"]["distance"], 5)
            self.assertEqual(result["after"]["distance"], 2.5)
            self.assertEqual([item.view_distance for item in views], [5, 2.5, 5, 5])
            self.assertEqual(area.redraws, 1)
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, {**command, "region_id": "0xbad"})
            self.assertEqual(error.exception.code, "stale_region")

    def test_invalid_action_does_not_mutate_view_or_display(self):
        context, area, _, views = fixture()
        base = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                "region_id": "0x1e"}
        invalid = [
            {"action": "zoom", "factor": True},
            {"action": "zoom", "factor": float("nan")},
            {"action": "zoom", "factor": 0.001},
            {"action": "zoom", "factor": 2, "extra": 1},
            {"action": "orbit", "yaw_degrees": 1, "pitch_degrees": 200},
            {"action": "display", "shading": "RENDERED"},
            {"action": "display"},
        ]
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}):
            for item in invalid:
                with self.subTest(item=item), self.assertRaises(StudioError):
                    live_view.navigate(context, {**base, **item})
        self.assertEqual([view.view_distance for view in views], [5, 5, 5, 5])
        self.assertEqual(area.redraws, 0)
        self.assertEqual(area.spaces.active.shading.type, "SOLID")

    def test_display_is_explicitly_shared_by_area(self):
        context, area, _, views = fixture()
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "action": "display", "overlays": False,
                   "shading": "WIREFRAME"}
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}):
            result = live_view.navigate(context, command)
        self.assertEqual(result["display_before"], {"overlays": True, "shading": "SOLID"})
        self.assertEqual(result["display_after"], {"overlays": False, "shading": "WIREFRAME"})
        self.assertEqual([item.view_distance for item in views], [5, 5, 5, 5])
        self.assertEqual(area.redraws, 1)

    def test_synced_quad_and_camera_locks_reject_navigation_without_mutation(self):
        context, area, _, views = fixture()
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "action": "zoom", "factor": 2}
        space = area.spaces.active
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}):
            views[3].show_sync_view = True
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, command)
            self.assertEqual(error.exception.code, "view_locked")
            views[3].show_sync_view = False
            space.lock_camera = True
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, command)
            self.assertEqual(error.exception.code, "view_locked")
            space.lock_camera = False
            views[0].view_perspective = "CAMERA"
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, command)
            self.assertEqual(error.exception.code, "view_locked")
        self.assertEqual(views[0].view_distance, 5)
        self.assertEqual(area.redraws, 0)

    def test_region_view_must_belong_to_exact_area(self):
        context, area, regions, _ = fixture()
        regions[0].view = View(99, view_perspective="PERSP", view_rotation=(1, 0, 0, 0),
                               view_location=(0, 0, 0), view_distance=5, updates=0)
        command = {"window_id": "0x1", "area_id": "0x14", "region_id": "0x1e"}
        with self.assertRaises(StudioError) as error:
            live_view._target(context, command)
        self.assertEqual(error.exception.code, "context")
        self.assertEqual(area.redraws, 0)

    def test_frame_distance_uses_actual_projection_for_perspective_and_ortho(self):
        corners = [(x, y, z) for x in (-1, 1) for y in (-2, 2) for z in (-0.5, 0.5)]
        perspective = live_view._frame_distance("PERSP", 2, 1, 10, 0.01, corners)
        orthographic = live_view._frame_distance("ORTHO", 0.2, 0.5, 10, 0.01, corners)
        self.assertAlmostEqual(perspective, 2.8)
        self.assertAlmostEqual(orthographic, 11.5)
        # A small bbox under a wide lens must zoom much closer than a sphere fit.
        self.assertLess(perspective, 3)

    def test_frame_distance_rejects_invalid_projection_and_unbounded_result(self):
        cases = [
            ("PERSP", 0, 1, 10, 0.01, [(1, 1, 1)], "context"),
            ("ORTHO", 1, 1, 0, 0.01, [(1, 1, 1)], "context"),
            ("PERSP", 1, 1, 10, 0.01, [(1e12, 0, 0)], "range"),
            ("PERSP", 1, 1, 10, 0.01, [(float("nan"), 0, 0)], "source_invalid"),
        ]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(StudioError) as error:
                live_view._frame_distance(*args[:-1])
            self.assertEqual(error.exception.code, args[-1])

    def test_frame_projection_failure_rolls_back_view(self):
        context, area, _, views = fixture()
        view = views[0]
        view.view_rotation = Quaternion((1, 0, 0, 0))
        view.window_matrix = ((1, 0), (0, 1))
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "action": "frame",
                   "character_id": "00000000-0000-0000-0000-000000000001"}
        corners = [Vector((-1, -1, -1)), Vector((1, 1, 1))]
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}), patch.object(
                live_view, "_model_bounds", return_value=(Vector((0, 0, 0)), corners)), patch.object(
                live_view, "_validate_frame", side_effect=StudioError("clipping", "outside")):
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, command)
        self.assertEqual(error.exception.code, "clipping")
        self.assertEqual(view.view_distance, 5)
        self.assertEqual(tuple(view.view_location), (0, 0, 0))
        self.assertEqual(area.redraws, 1)

    def test_state_cannot_enter_camera_view(self):
        context, area, _, views = fixture()
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "action": "state",
                   "state": {"perspective": "CAMERA", "rotation_wxyz": [1, 0, 0, 0],
                             "location": [0, 0, 0], "distance": 5}}
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}):
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, command)
        self.assertEqual(error.exception.code, "schema")
        self.assertEqual(views[0].view_perspective, "PERSP")
        self.assertEqual(area.redraws, 0)

    def test_state_accepts_unit_quaternion_using_mathutils_magnitude(self):
        context, area, _, views = fixture()
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "action": "state",
                   "state": {"perspective": "ORTHO", "rotation_wxyz": [1, 0, 0, 0],
                             "location": [1, 2, 3], "distance": 7}}
        with patch.dict(sys.modules, {"mathutils": mathutils_stub()}):
            result = live_view.navigate(context, command)
        self.assertEqual(result["after"], command["state"])
        self.assertEqual(views[0].updates, 1)
        self.assertEqual(area.redraws, 1)

    def test_background_navigation_rejected_before_view_update(self):
        context, area, _, views = fixture()
        command = {"command": "view.navigate", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "action": "zoom", "factor": 2}
        background_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=True))
        with patch.dict(sys.modules, {"bpy": background_bpy}):
            with self.assertRaises(StudioError) as error:
                live_view.navigate(context, command)
        self.assertEqual(error.exception.code, "context")
        self.assertEqual(views[0].view_distance, 5)
        self.assertEqual(views[0].updates, 0)
        self.assertEqual(area.redraws, 0)

    def test_observe_collision_preserves_existing_file_and_cleans_temp(self):
        context, _, _, _ = fixture()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "image.png")
            command = {"command": "view.observe", "window_id": "0x1", "area_id": "0x14",
                       "region_id": "0x1e", "path": path}

            def race(*args):
                with open(args[-1], "wb") as file:
                    file.write(b"new image")
                with open(path, "wb") as file:
                    file.write(b"other writer")

            with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(live_view, "_render", side_effect=race):
                with self.assertRaises(StudioError) as error:
                    live_view.observe(context, command)
            self.assertEqual(error.exception.code, "file_exists")
            with open(path, "rb") as file:
                self.assertEqual(file.read(), b"other writer")
            self.assertEqual(os.listdir(directory), ["image.png"])

    def test_observe_render_failure_creates_no_output(self):
        context, _, _, _ = fixture()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "image.png")
            command = {"command": "view.observe", "window_id": "0x1", "area_id": "0x14",
                       "region_id": "0x1e", "path": path}
            with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(
                    live_view, "_render", side_effect=StudioError("capture_failed", "GPU error")):
                with self.assertRaises(StudioError) as error:
                    live_view.observe(context, command)
            self.assertEqual(error.exception.code, "capture_failed")
            self.assertEqual(os.listdir(directory), [])

    def test_observe_rejects_action_field_before_capture(self):
        context, _, _, _ = fixture()
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        command = {"command": "view.observe", "window_id": "0x1", "area_id": "0x14",
                   "region_id": "0x1e", "path": "C:\\temp\\capture.png", "action": "zoom"}
        with patch.dict(sys.modules, {"bpy": fake_bpy}), patch.object(live_view, "_render") as render:
            with self.assertRaises(StudioError) as error:
                live_view.observe(context, command)
        self.assertEqual(error.exception.code, "schema")
        render.assert_not_called()

    def test_observe_legacy_response_and_annotated_publication(self):
        from rig_studio import agent_view
        context, _, _, _ = fixture()
        context.scene = context.window_manager.windows[0].scene
        fake_bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=False))
        prepared = {"character_id": "character", "revision": 3, "scene_token": "token",
                    "source_fingerprint": "a" * 64, "points": []}
        rendered = {"matrices": {"view_matrix": [[1] * 4] * 4,
                                 "projection_matrix": [[1] * 4] * 4}, "points": []}

        def render(*args, **kwargs):
            with open(args[7], "wb") as image:
                image.write(b"png")
            return rendered

        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"bpy": fake_bpy}), \
                patch.object(live_view, "_render", side_effect=render) as draw, \
                patch.object(agent_view, "prepare", return_value=prepared), \
                patch.object(agent_view, "publish", return_value=("snapshot", {"width": 320})) as publish:
            command = {"command": "view.observe", "window_id": "0x1", "area_id": "0x14",
                       "region_id": "0x1e", "path": os.path.join(directory, "legacy.png")}
            legacy = live_view.observe(context, command)
            self.assertNotIn("annotations", legacy)
            self.assertNotIn("snapshot_token", legacy)
            self.assertEqual(len(draw.call_args.args), 8)
            annotated = live_view.observe(context, {**command, "path": os.path.join(directory, "marked.png"),
                                                     "annotations": "landmarks_v1", "character_id": "character"})
            self.assertEqual(annotated["snapshot_token"], "snapshot")
            self.assertEqual(annotated["annotations"]["points"], [])
            self.assertEqual(draw.call_args.kwargs["annotations"], [])
            publish.assert_called_once()

    def test_gpu_failure_releases_offscreen(self):
        context, area, regions, views = fixture()
        context.view_layer.update = lambda: None
        views[0].view_matrix = types.SimpleNamespace(copy=lambda: object())
        views[0].window_matrix = types.SimpleNamespace(copy=lambda: object())
        freed = []

        class Offscreen:
            def __init__(self, *_args, **_kwargs):
                pass

            def bind(self):
                return nullcontext()

            def draw_view3d(self, *_args, **_kwargs):
                raise RuntimeError("GPU draw failed")

            def free(self):
                freed.append(True)

        fake_gpu = types.SimpleNamespace(types=types.SimpleNamespace(GPUOffScreen=Offscreen))
        fake_bpy = types.SimpleNamespace(data=types.SimpleNamespace(images=object()))
        with patch.dict(sys.modules, {"gpu": fake_gpu, "bpy": fake_bpy}):
            with self.assertRaises(StudioError) as error:
                live_view._render(context, context.window_manager.windows[0], area,
                                  regions[0], views[0], 32, 24, "unused.png")
        self.assertEqual(error.exception.code, "capture_failed")
        self.assertEqual(freed, [True])


if __name__ == "__main__":
    unittest.main()

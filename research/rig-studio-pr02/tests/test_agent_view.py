"""Read-only image coordinate and snapshot contracts without a Blender process."""
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from rig_studio import agent_view, live_view
from rig_studio.core import StudioError
from tests.test_live_view import fixture


IDENTITY = [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]
CHARACTER = "01234567-89ab-4cde-8fab-0123456789ab"


class Matrix:
    def __init__(self, values=IDENTITY):
        self.values = values

    def __iter__(self):
        return iter(self.values)

    def inverted(self):
        return self

    def __matmul__(self, value):
        return value


class AgentViewTests(unittest.TestCase):
    def setUp(self):
        agent_view.clear()
        self.addCleanup(agent_view.clear)

    def test_projection_top_left_edges_scales_and_clips(self):
        point = {"world_position": [0, 0, 0]}
        self.assertEqual(agent_view.project(point, IDENTITY, IDENTITY, 640, 480), [320, 240])
        self.assertEqual(agent_view.project(point, IDENTITY, IDENTITY, 1280, 720), [640, 360])
        point["world_position"] = [-1, 1, 0]
        self.assertEqual(agent_view.project(point, IDENTITY, IDENTITY, 640, 480), [0, 0])
        point["world_position"] = [1, 0, 0]
        self.assertIsNone(agent_view.project(point, IDENTITY, IDENTITY, 640, 480))
        point["world_position"] = [0, -1, 0]
        self.assertIsNone(agent_view.project(point, IDENTITY, IDENTITY, 640, 480))
        point["world_position"] = [0, 0, 2]
        self.assertIsNone(agent_view.project(point, IDENTITY, IDENTITY, 640, 480))
        behind = [row[:] for row in IDENTITY]
        behind[3] = [0, 0, 0, -1]
        self.assertIsNone(agent_view.project(point, IDENTITY, behind, 640, 480))

    def test_annotation_rows_are_numbered_and_point_limit_is_explicit(self):
        points = [{"id": str(i), "name": "point", "role": None, "locked": False,
                   "position": [0, 0, 0], "world_position": [0, 0, 0]} for i in range(2)]
        rows = agent_view.annotated_points(points, IDENTITY, IDENTITY, 640, 480)
        self.assertEqual([row["index"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["pixel_xy"], [320, 240])
        context = types.SimpleNamespace()
        profile = {"revision": 1, "settings": {"model": {"source": {"fingerprint": "a" * 64}}}}
        with patch.object(agent_view, "_profile", return_value=(profile, "token")), \
                patch.object(agent_view.landmarks, "inspect", return_value={"compatible": True,
                                                                             "points": points * 65}):
            with self.assertRaises(StudioError) as error:
                agent_view.prepare(context, CHARACTER)
        self.assertEqual(error.exception.code, "limit")

    def snapshot(self, path):
        context, area, regions, views = fixture()
        context.scene = context.window_manager.windows[0].scene
        views[0].view_matrix = Matrix()
        views[0].window_matrix = Matrix()
        prepared = {"character_id": CHARACTER, "revision": 4, "scene_token": "scene-token",
                    "source_fingerprint": "a" * 64}
        token, _ = agent_view.publish(context, context.window_manager.windows[0], area,
                                      regions[0], views[0], path, self.digest(path), 320, 240,
                                      {"view_matrix": IDENTITY, "projection_matrix": IDENTITY}, prepared)
        return context, area, regions[0], views[0], token

    @staticmethod
    def digest(path):
        import hashlib
        with open(path, "rb") as image:
            return hashlib.file_digest(image, "sha256").hexdigest()

    def located(self, context, area, region, view, token, pixel=None, depth=None):
        profile = {"revision": 4, "settings": {"model": {"source": {"fingerprint": "a" * 64}}}}
        anchor = types.SimpleNamespace(matrix_world=Matrix())
        coords = Mock(side_effect=lambda _region, _view, xy, _depth: [xy[0], xy[1], 3])
        mathutils = types.SimpleNamespace(Vector=lambda values: values)
        views = types.SimpleNamespace(region_2d_to_location_3d=coords)
        modules = {"mathutils": mathutils, "bpy_extras.view3d_utils": views}
        command = {"command": "view.locate", "snapshot_token": token,
                   "pixel_xy": pixel if pixel is not None else [160, 120],
                   "depth_world": depth if depth is not None else [0, 0, 3]}
        with patch.dict(sys.modules, modules), \
                patch.object(live_view, "_target", return_value=(context.window_manager.windows[0], area, region, view)), \
                patch.object(agent_view, "_profile", return_value=(profile, "scene-token")), \
                patch.object(agent_view.landmarks, "preflight", return_value=anchor):
            return agent_view.locate(context, command), coords

    def test_locate_inverse_pixel_and_command_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "a.png")
            with open(path, "wb") as image:
                image.write(b"png")
            context, area, region, view, token = self.snapshot(path)
            result, coords = self.located(context, area, region, view, token, [80, 60])
        self.assertEqual(coords.call_args.args[2], (80, 180))
        self.assertEqual(result["world_xyz"], [80, 180, 3])
        self.assertEqual(result["local_xyz"], [80, 180, 3])
        self.assertEqual(result["character_id"], CHARACTER)
        self.assertEqual(result["expected_revision"], 4)
        self.assertEqual(result["expected_scene_token"], "scene-token")

    def test_locate_rejects_bad_coordinates_and_stale_image_view(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "a.png")
            with open(path, "wb") as image:
                image.write(b"png")
            context, area, region, view, token = self.snapshot(path)
            for pixel, depth in (([-1, 0], [0, 0, 3]), ([320, 0], [0, 0, 3]),
                                 ([0, float("nan")], [0, 0, 3]), ([0, 0], [0, 0, float("inf")])):
                with self.assertRaises(StudioError):
                    self.located(context, area, region, view, token, pixel, depth)
            view.view_matrix = Matrix([[2, 0, 0, 0], *IDENTITY[1:]])
            with self.assertRaises(StudioError) as error:
                self.located(context, area, region, view, token)
            self.assertEqual(error.exception.code, "stale_snapshot")
            view.view_matrix = Matrix()
            with open(path, "wb") as image:
                image.write(b"changed")
            with self.assertRaises(StudioError) as error:
                self.located(context, area, region, view, token)
            self.assertEqual(error.exception.code, "stale_snapshot")

    def test_locate_rejects_stale_profile_source_and_rectangle(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "a.png")
            with open(path, "wb") as image:
                image.write(b"png")
            context, area, region, view, token = self.snapshot(path)
            region.width += 1
            with self.assertRaises(StudioError):
                self.located(context, area, region, view, token)
            region.width -= 1
            area.spaces.active.shading.type = "MATERIAL"
            with self.assertRaises(StudioError) as error:
                self.located(context, area, region, view, token)
            self.assertEqual(error.exception.code, "stale_snapshot")
            area.spaces.active.shading.type = "SOLID"
            profile = {"revision": 5, "settings": {"model": {"source": {"fingerprint": "a" * 64}}}}
            with patch.dict(sys.modules, {"mathutils": types.SimpleNamespace(Vector=lambda value: value),
                                          "bpy_extras.view3d_utils": types.SimpleNamespace()}), \
                    patch.object(agent_view, "_profile", return_value=(profile, "scene-token")), \
                    patch.object(live_view, "_target", return_value=(context.window_manager.windows[0], area, region, view)):
                with self.assertRaises(StudioError):
                    agent_view.locate(context, {"command": "view.locate", "snapshot_token": token,
                                                "pixel_xy": [10, 10], "depth_world": [0, 0, 0]})
            profile["revision"] = 4
            profile["settings"]["model"]["source"]["fingerprint"] = "b" * 64
            with patch.dict(sys.modules, {"mathutils": types.SimpleNamespace(Vector=lambda value: value),
                                          "bpy_extras.view3d_utils": types.SimpleNamespace()}), \
                    patch.object(agent_view, "_profile", return_value=(profile, "scene-token")), \
                    patch.object(live_view, "_target", return_value=(context.window_manager.windows[0], area, region, view)):
                with self.assertRaises(StudioError) as error:
                    agent_view.locate(context, {"command": "view.locate", "snapshot_token": token,
                                                "pixel_xy": [10, 10], "depth_world": [0, 0, 0]})
            self.assertEqual(error.exception.code, "stale_snapshot")

    def test_cache_ttl_eviction_and_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "a.png")
            with open(path, "wb") as image:
                image.write(b"png")
            context, area, region, view, first = self.snapshot(path)
            for _ in range(16):
                self.snapshot(path)
            self.assertEqual(len(agent_view._SNAPSHOTS), 16)
            self.assertNotIn(first, agent_view._SNAPSHOTS)
            token = next(iter(agent_view._SNAPSHOTS))
            agent_view._SNAPSHOTS[token]["created"] -= 301
            with self.assertRaises(StudioError) as error:
                self.located(context, area, region, view, token)
            self.assertEqual(error.exception.code, "stale_snapshot")
            agent_view.clear()
            self.assertFalse(agent_view._SNAPSHOTS)


if __name__ == "__main__":
    unittest.main()

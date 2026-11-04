"""Camera math, command schema, and stale-image safety without Blender."""
import hashlib
import math
import os
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from rig_studio import agent_camera
from rig_studio.core import StudioError

I = [[1., 0., 0., 0.], [0., 1., 0., 0.],
     [0., 0., 1., 0.], [0., 0., 0., 1.]]


class CameraTests(unittest.TestCase):
    def tearDown(self):
        agent_camera._SHOTS.clear()

    def test_projection_uses_top_left_origin_and_clips(self):
        self.assertEqual(agent_camera._project((0, 0, 0), I, I, 640, 480)["pixel_xy"], [320., 240.])
        self.assertEqual(agent_camera._project((-1, 1, 0), I, I, 640, 480)["pixel_xy"], [0., 0.])
        self.assertFalse(agent_camera._project((1, 0, 0), I, I, 640, 480)["in_frame"])
        self.assertFalse(agent_camera._project((0, 0, 2), I, I, 640, 480)["in_frame"])
        self.assertEqual(agent_camera._project((0, 0, 0), I, [[1, 0, 0, 0],
            [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, -1]], 640, 480)["pixel_xy"], None)

    def test_validate_is_strict_and_rejects_nonfinite(self):
        for cmd in ({"command": "camera.pose", "position": [0, 0, 0]},
                    {"command": "camera.ensure", "arbitrary_python": "exec('x')"},
                    {"command": "camera.made_up"}):
            with self.assertRaises(StudioError):
                agent_camera._validate(cmd)
        for bad in (True, float("nan"), float("inf"), "1"):
            with self.assertRaises(StudioError):
                agent_camera._number(bad, "bad")
        with self.assertRaises(StudioError):
            agent_camera._xyz([1, 2, False], "a")
        with self.assertRaises(StudioError):
            agent_camera._size(4096, "width")

    def test_measure_obeys_scene_unit_scale(self):
        context = types.SimpleNamespace(scene=types.SimpleNamespace(
            unit_settings=types.SimpleNamespace(scale_length=0.001)))
        result = agent_camera.execute(context, {"command": "camera.measure",
            "a": [0, 0, 0], "b": [3, 4, 0]})
        self.assertAlmostEqual(result["distance_blender_units"], 5)
        self.assertAlmostEqual(result["distance_m"], 0.005)
        self.assertAlmostEqual(result["distance_mm"], 5)

    def test_snapshots_require_identical_png_and_geometry(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "shot.png")
            with open(path, "wb") as output:
                output.write(b"capture-01")
            sha = hashlib.sha256(b"capture-01").hexdigest()
            scene = types.SimpleNamespace(as_pointer=lambda: 991)
            context = types.SimpleNamespace(scene=scene)
            agent_camera._SHOTS["s"] = {"time": time.monotonic(), "scene_id": 991,
                "path": path, "sha": sha, "geometry": "mesh-digest"}
            with patch.object(agent_camera, "_geometry_digest", return_value="mesh-digest"):
                self.assertEqual(agent_camera._shot(context, "s", True)["sha"], sha)
            with patch.object(agent_camera, "_geometry_digest", return_value="changed"):
                with self.assertRaises(StudioError):
                    agent_camera._shot(context, "s", True)
            with open(path, "wb") as output:
                output.write(b"replaced capture")
            with self.assertRaises(StudioError):
                agent_camera._shot(context, "s", False)
            agent_camera._SHOTS["s"]["time"] -= 301
            with self.assertRaises(StudioError):
                agent_camera._shot(context, "s", False)

    def test_capture_tokens_cannot_be_used_in_other_scene(self):
        context = types.SimpleNamespace(scene=types.SimpleNamespace(as_pointer=lambda: 22))
        agent_camera._SHOTS["s"] = {"time": time.monotonic(), "scene_id": 11}
        with self.assertRaises(StudioError):
            agent_camera._shot(context, "s")


if __name__ == "__main__":
    unittest.main()

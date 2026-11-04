"""Workspace operator context contracts independent of a live Blender UI."""

from contextlib import contextmanager
from types import SimpleNamespace
import unittest

from rig_studio import workspace
from rig_studio.core import StudioError


class ReorderOperator:
    def __init__(self, status):
        self.status = status
        self.calls = 0

    def poll(self):
        return True

    def __call__(self):
        self.calls += 1
        return self.status


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.overrides = []

        @contextmanager
        def temp_override(**kwargs):
            self.overrides.append(kwargs)
            yield

        self.context = SimpleNamespace(temp_override=temp_override)
        self.window = object()
        self.workspace = object()

    def test_reorders_new_workspace_in_override_before_activation(self):
        operator = ReorderOperator({"INTERFACE"})
        bpy = SimpleNamespace(ops=SimpleNamespace(workspace=SimpleNamespace(
            reorder_to_back=operator)))

        workspace._reorder_workspace_to_back(self.context, self.window, self.workspace, bpy)

        self.assertEqual(operator.calls, 1)
        self.assertEqual(self.overrides, [{"window": self.window, "workspace": self.workspace}])

    def test_accepts_finished_for_host_variation(self):
        operator = ReorderOperator({"FINISHED"})
        bpy = SimpleNamespace(ops=SimpleNamespace(workspace=SimpleNamespace(
            reorder_to_back=operator)))

        workspace._reorder_workspace_to_back(self.context, self.window, self.workspace, bpy)

        self.assertEqual(operator.calls, 1)

    def test_rejects_unexpected_operator_status(self):
        operator = ReorderOperator({"CANCELLED"})
        bpy = SimpleNamespace(ops=SimpleNamespace(workspace=SimpleNamespace(
            reorder_to_back=operator)))

        with self.assertRaises(StudioError):
            workspace._reorder_workspace_to_back(self.context, self.window, self.workspace, bpy)


if __name__ == "__main__":
    unittest.main()

"""Blender-free checks for the module unbinding dialog's captured guards."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_landmark_ui import load_ui, load_main_ui


class ModuleUnbindUITests(unittest.TestCase):
    def setUp(self):
        self.ui = load_main_ui(load_ui())
        self.profile = {"id": "original-character", "revision": 7,
                        "modules": {"arm": {"module_type": "arm", "landmark_refs": {"elbow": "point"}}},
                        "landmarks": {"point": {"name": "Мой локоть"}}}
        self.ui.adapter.execute.return_value = {"ok": True, "result": {
            "profile": self.profile, "scene_token": "captured-token"}}
        self.context = SimpleNamespace(window_manager=SimpleNamespace(
            invoke_props_dialog=Mock(return_value={"RUNNING_MODAL"})))
        self.operator = self.ui.RIGSTUDIO_OT_unbind_joint()
        self.operator.module_id = "arm"

    def test_dialog_lists_only_bound_slots_and_captures_session(self):
        with patch.object(self.ui, "_active", return_value="original-character"):
            self.assertEqual(self.operator.invoke(self.context, None), {"RUNNING_MODAL"})
            choices = self.ui._bound_slots(self.operator, self.context)
        self.assertEqual([item[0] for item in choices], ["NONE", "elbow"])
        self.assertIn("Мой локоть", choices[1][1])
        self.operator.slot = "elbow"
        # Selecting another character while the dialog is open must not redirect its write.
        with patch.object(self.ui, "_active", return_value="other-character"), \
                patch.object(self.ui, "_run", return_value={"FINISHED"}) as run:
            self.assertEqual(self.operator.execute(self.context), {"FINISHED"})
        self.assertEqual(run.call_args.args[1], {
            "command": "module.unbind", "character_id": "original-character",
            "expected_revision": 7, "expected_scene_token": "captured-token",
            "module_id": "arm", "slot": "elbow"})
        self.operator.layout = SimpleNamespace(prop=Mock(), label=Mock())
        self.operator.draw(self.context)
        self.assertIn("Точка на модели сохраняется",
                      [call.kwargs["text"] for call in self.operator.layout.label.call_args_list])
        self.assertIn(self.ui.RIGSTUDIO_OT_unbind_joint, self.ui.CLASSES)

    def test_empty_module_cannot_open_dialog(self):
        self.profile["modules"]["arm"]["landmark_refs"] = {}
        with patch.object(self.ui, "_active", return_value="original-character"):
            self.assertEqual(self.operator.invoke(self.context, None), {"CANCELLED"})
        self.context.window_manager.invoke_props_dialog.assert_not_called()


if __name__ == "__main__":
    unittest.main()

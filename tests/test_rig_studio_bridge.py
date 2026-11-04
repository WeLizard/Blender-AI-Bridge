"""The typed bridge must preserve RigStudio's response contract."""

import importlib.util
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import patch


class BridgeRigStudioTests(unittest.TestCase):
    def setUp(self):
        self.saved = {key: sys.modules.get(key) for key in ("bpy", "bridge_test", "bridge_test.errors")}
        bpy = types.ModuleType("bpy")
        bpy.context = types.SimpleNamespace(
            preferences=types.SimpleNamespace(addons={"rig_studio": object()}), scene=object()
        )
        sys.modules["bpy"] = bpy
        package = types.ModuleType("bridge_test")
        package.__path__ = []
        sys.modules["bridge_test"] = package
        errors = types.ModuleType("bridge_test.errors")
        errors.ToolError = type("ToolError", (ValueError,), {})
        sys.modules["bridge_test.errors"] = errors
        path = Path(__file__).resolve().parents[1] / "addon" / "blender_ai_bridge" / "tools" / "rig_studio.py"
        spec = importlib.util.spec_from_file_location("bridge_test.rig_studio", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def tearDown(self):
        for name, original in self.saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    def test_preserves_full_stale_response(self):
        expected = {"ok": False, "api_version": 1, "error": {"code": "workflow_stale", "message": "old", "details": {"revision": 2}}}
        fake = types.SimpleNamespace(API_VERSION=1, execute=lambda command, context: expected)
        with patch.object(self.module.importlib, "import_module", return_value=fake):
            response = self.module.rig_studio_command({"command": "workflow.build", "expected_workflow_token": "old"})
        self.assertEqual(response["structuredContent"], expected)
        self.assertTrue(response["isError"])

    def test_rejects_missing_or_wrong_api(self):
        sys.modules["bpy"].context.preferences.addons.clear()
        missing = self.module.rig_studio_command({"command": "capabilities"})
        self.assertEqual(missing["structuredContent"]["error"]["code"], "addon_unavailable")
        sys.modules["bpy"].context.preferences.addons["rig_studio"] = object()
        with patch.object(self.module.importlib, "import_module", return_value=types.SimpleNamespace(API_VERSION=2)):
            wrong = self.module.rig_studio_command({"command": "capabilities"})
        self.assertEqual(wrong["structuredContent"]["error"]["code"], "api_version")

    def test_contract_tool_is_read_only_and_passes_describe(self):
        expected = {"ok": True, "api_version": 1, "result": {"command_count": 3}}
        seen = []
        def execute(command, context):
            seen.append(command)
            return expected
        fake = types.SimpleNamespace(API_VERSION=1, execute=execute)
        with patch.object(self.module.importlib, "import_module", return_value=fake):
            response = self.module.TOOLS["rig_studio_contract"]["fn"]()
        self.assertEqual(seen, [{"command": "agent.describe"}])
        self.assertEqual(response["structuredContent"], expected)
        self.assertFalse(response["isError"])
        self.assertTrue(self.module.TOOLS["rig_studio_contract"]["annotations"]["readOnlyHint"])

    def test_command_runs_only_on_main_thread(self):
        responses = []
        thread = threading.Thread(target=lambda: responses.append(self.module.rig_studio_command({"command": "capabilities"})))
        thread.start()
        thread.join(1)
        self.assertEqual(responses[0]["structuredContent"]["error"]["code"], "thread")


if __name__ == "__main__":
    unittest.main()

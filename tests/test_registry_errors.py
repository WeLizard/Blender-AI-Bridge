"""Actual registry wrapping preserves domain failure and successful status reads."""
import ast
from contextlib import nullcontext
import json
from pathlib import Path
import time
import traceback
import types
import unittest
ROOT = Path(__file__).resolve().parents[1]/"addon/blender_ai_bridge/tools"
class RegistryErrors(unittest.TestCase):
    def call(self, returned):
        tree = ast.parse((ROOT/"__init__.py").read_text(encoding="utf8"))
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in {"call_tool", "_text"}]
        from s3_test_support import WRAPPING_AUTHORITY
        namespace = {"nullcontext":nullcontext,"authority_guard":WRAPPING_AUTHORITY,"json": json, "time": time, "traceback": traceback, "ToolError": ValueError,
            "schema": types.SimpleNamespace(validate=lambda *_: []), "CONTRACT_TOOLS": set(),
            "TOOLS": {"test": {"fn": lambda **_: returned, "inputSchema": {"type": "object"}}},
            "_log_operation": lambda *_: None,
            "slots": types.SimpleNamespace(initialize=lambda: None, admission=lambda name: nullcontext())}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT/"__init__.py"), "exec"), namespace)
        return namespace["call_tool"]("test", {})
    def test_top_level_plain_failure_is_mcp_error(self):
        response = self.call({"success": False, "errors": ["NameError: missing"]})
        self.assertTrue(response["isError"])
    def test_success_and_nested_failed_job_are_successful_reads(self):
        for body in ({"success": True}, {"job": {"state": "failed", "success": False}}):
            self.assertFalse(self.call(body)["isError"])
    def test_existing_mcp_error_is_unchanged(self):
        original = {"content": [], "isError": True, "structuredContent": {"status": "error"}}
        self.assertIs(self.call(original), original)
if __name__ == "__main__": unittest.main()

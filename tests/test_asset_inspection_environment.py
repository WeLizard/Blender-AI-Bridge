"""CPU-only environment and lifecycle tests for child asset inspection."""

import ast
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "addon/blender_ai_bridge/tools/assets.py"
USER_PATHS = (
    "BLENDER_USER_CONFIG",
    "BLENDER_USER_SCRIPTS",
    "BLENDER_USER_DATAFILES",
    "BLENDER_USER_EXTENSIONS",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
)


def load_inspect_asset():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "inspect_asset"
    )
    namespace = {
        "Path": Path,
        "os": os,
        "shutil": __import__("shutil"),
        "subprocess": subprocess,
        "tempfile": tempfile,
        "time": __import__("time"),
        "json": json,
        "TYPES": {"OBJECT": "objects"},
        "_request": lambda: "request-id",
        "_error": lambda code, message, details, request_id: {
            "error": code, "message": message, "details": details, "request_id": request_id,
        },
        "_result": lambda result: result,
        "_type_names": lambda asset_type, path: ["Cube"],
        "_preview_output": lambda *args: None,
        "ASSET_INSPECT_SCRIPT": "# fake inspection body",
        "bpy": SimpleNamespace(app=SimpleNamespace(binary_path="blender-test")),
        "CREATE_NO_WINDOW": 0,
        "envelope": lambda request_id, status, data, errors: {
            "request_id": request_id, "status": status, "data": data, "errors": errors,
        },
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace["inspect_asset"]


class AssetInspectionEnvironment(unittest.TestCase):
    def _call(self, behavior, inherited=None):
        with tempfile.TemporaryDirectory() as outer:
            root = Path(outer)
            blend = root / "library.blend"
            blend.write_bytes(b"test placeholder")
            jobs = []

            def make_job(prefix):
                job = root / f"job-{len(jobs)}"
                job.mkdir()
                jobs.append(job)
                return str(job)

            inspect_asset = load_inspect_asset()
            captured = {}

            def fake_run(command, **kwargs):
                captured.update(command=command, kwargs=kwargs)
                return behavior(command, kwargs, jobs[-1])

            with patch.dict(os.environ, inherited or {}, clear=False):
                parent_before = dict(os.environ)
                with patch("tempfile.mkdtemp", side_effect=make_job), patch("subprocess.run", side_effect=fake_run):
                    result = inspect_asset(blend, "Cube")
                self.assertEqual(dict(os.environ), parent_before)
            self.assertEqual(len(jobs), 1)
            self.assertFalse(jobs[0].exists(), "inspect_asset must remove its exact job directory")
            return result, captured, jobs[0]

    def test_child_flags_and_environment_are_isolated(self):
        inherited = {
            "BLENDER_AI_BRIDGE_CLIENT_KEY": "fake-secret",
            "BLENDER_AI_BRIDGE_CREDENTIAL_FILE": "C:/private/token.json",
            "BLENDER_AI_BRIDGE_DISCOVERY_DIR": "C:/parent/discovery",
            "BLENDER_AI_BRIDGE_OPERATIONS_LOG": "C:/parent/operations.jsonl",
            "BLENDER_AI_BRIDGE_CANDIDATE_ROOT": "C:/parent/candidates",
            "BLENDER_AI_BRIDGE_SLOT_ROOT": "C:/parent/slots",
            "BLENDER_AI_BRIDGE_SHARED_GPU_ROOT": "C:/parent/shared-gpu",
            "BLENDER_AI_BRIDGE_OT_PARENT_CONTROL": "must-not-propagate",
        }
        observed = {}

        def success(command, kwargs, job):
            args = command
            self.assertEqual(args[:6], [
                "blender-test", "--background", "--factory-startup", "--disable-autoexec",
                "--python-exit-code", "1",
            ])
            self.assertEqual(Path(args[6]).suffix.lower(), ".blend")
            self.assertLess(args.index("--disable-autoexec"), args.index(args[6]))
            self.assertEqual(args[-2], "--python")
            env = kwargs["env"]
            for key in set(inherited) - {
                "BLENDER_AI_BRIDGE_DISCOVERY_DIR", "BLENDER_AI_BRIDGE_OPERATIONS_LOG",
            }:
                self.assertNotIn(key, env)
            for key in USER_PATHS:
                path = Path(env[key])
                self.assertTrue(path.is_relative_to(job), (key, path, job))
                self.assertTrue(path.is_dir())
            self.assertEqual(len({env[key] for key in USER_PATHS}), len(USER_PATHS))
            for key in ("TEMP", "TMP", "TMPDIR"):
                self.assertTrue(Path(env[key]).is_relative_to(job))
            self.assertTrue(Path(env["BLENDER_AI_BRIDGE_DISCOVERY_DIR"]).is_relative_to(job))
            self.assertTrue(Path(env["BLENDER_AI_BRIDGE_DISCOVERY_DIR"]).is_dir())
            operations = Path(env["BLENDER_AI_BRIDGE_OPERATIONS_LOG"])
            self.assertTrue(operations.is_relative_to(job))
            self.assertTrue(operations.parent.is_dir())
            self.assertFalse(operations.exists())
            script_path = Path(args[-1])
            parsed = ast.parse(script_path.read_text(encoding="utf-8"))
            config = json.loads(ast.literal_eval(parsed.body[0].value))
            self.assertTrue(Path(config["output"]).is_relative_to(job))
            Path(config["output"]).write_text(json.dumps({"ok": True, "asset": {"name": "Cube"}}), encoding="utf-8")
            observed.update(env=env, job=job)
            return subprocess.CompletedProcess(command, 0, stdout="metadata ready")

        result, captured, job = self._call(success, inherited)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["data"]["asset"]["name"], "Cube")
        self.assertEqual(captured["kwargs"]["timeout"], 60)
        self.assertEqual(observed["job"], job)

    def test_missing_metadata_reports_error_and_cleans_job(self):
        def missing(command, kwargs, job):
            return subprocess.CompletedProcess(command, 7, stdout="inspection failed")

        result, captured, _job = self._call(missing)
        self.assertEqual(result["error"], "CAPABILITY_UNAVAILABLE")
        self.assertIn("did not write asset metadata", result["message"])
        self.assertIn("--disable-autoexec", captured["command"])
        self.assertIn("env", captured["kwargs"])

    def test_timeout_reports_error_and_cleans_job(self):
        def timeout(command, kwargs, job):
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])

        result, captured, _job = self._call(timeout)
        self.assertEqual(result["error"], "CAPABILITY_UNAVAILABLE")
        self.assertIn("exceeded 60 seconds", result["message"])
        self.assertIn("env", captured["kwargs"])


if __name__ == "__main__":
    unittest.main()

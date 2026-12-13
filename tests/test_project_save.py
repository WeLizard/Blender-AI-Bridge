# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable tests for in-place document saving with a Blender operator double."""

import importlib
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1] / "addon" / "blender_ai_bridge"


class ProjectSaveTest(unittest.TestCase):
    def setUp(self):
        package = ModuleType("project_save_fixture")
        package.__path__ = [str(ROOT)]
        tools = ModuleType(f"{package.__name__}.tools")
        tools.__path__ = [str(ROOT / "tools")]
        checkpoints = ModuleType(f"{tools.__name__}.checkpoints")
        checkpoints.PENDING = {}
        contract = ModuleType(f"{tools.__name__}.contract")
        scene = SimpleNamespace(session_uid=1)
        self.path = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "active.blend"
        )
        self.path.write_bytes(b"old state")
        self.operator = Mock(side_effect=self._save)
        self.operator.poll.return_value = True
        self.bpy = ModuleType("bpy")
        self.bpy.context = SimpleNamespace(
            scene=scene, view_layer=SimpleNamespace(update=lambda: None)
        )
        self.bpy.data = SimpleNamespace(filepath=str(self.path), is_dirty=True)
        self.bpy.ops = SimpleNamespace(wm=SimpleNamespace(save_mainfile=self.operator))
        self.enterContext(
            patch.dict(
                sys.modules,
                {
                    package.__name__: package,
                    tools.__name__: tools,
                    checkpoints.__name__: checkpoints,
                    contract.__name__: contract,
                    "bpy": self.bpy,
                    "mathutils": SimpleNamespace(Matrix=object),
                },
            )
        )

        def load(name):
            return importlib.import_module(f"{package.__name__}.{name}")

        response = load("tools.vision_contract")
        contract._request = lambda: "test-save"
        contract._result = lambda env: {
            "structuredContent": env,
            "isError": env["status"] == "error",
        }
        contract._error = lambda code, reason, details, rid: contract._result(
            response.error(rid, code, reason, details)
        )
        self.checkpoints = checkpoints
        self.auth = load("principal_auth")
        self.auth.AUTHORITY = self.auth.Authority("fixture-admin")
        self.leases = load("write_leases")
        self.leases.MANAGER = self.leases.LeaseManager(self.auth.AUTHORITY.validate)
        self.revisions = load("revision_context")
        self.revisions.TRACKER = self.revisions.RevisionTracker(
            self.auth.AUTHORITY.host_epoch, lambda: [scene], lambda _: "evidence"
        )
        self.guard = load("authority_guard")
        self.effects = load("effect_manifest")
        self.policy = load("tools.slot_policy")
        self.tool = load("tools.project_save")
        self.lease_tools = load("tools.lease_tools")
        self.schema = load("tools.schema")
        self.writer = self._principal("writer")
        observed = self.lease_tools.observe_write_context()
        self.acquire(observed)
        self.arguments = {
            "expected_filepath": observed["filepath"],
            "expected_revision": observed["revision"],
            "file_token": observed["file_token"],
            "confirm": True,
        }

    def acquire(self, target):
        self.leases.MANAGER.acquire(
            self.writer, target, target["revision"], 60, "save-nonce"
        )
        self.lease_context = self.leases.MANAGER.private_delivery(
            self.writer, "save-nonce"
        )

    def _principal(self, role):
        return self.auth.AUTHORITY.authenticate(
            self.auth.AUTHORITY.grant(role)["credential"]
        )

    def _save(self, context, *, filepath, **_):
        self.assertEqual(context, "EXEC_DEFAULT")
        self.assertEqual(filepath, str(self.path))
        self.path.write_bytes(b"latest document contents")
        return {"FINISHED"}

    def call(self, **overrides):
        with self.auth.scope(self.writer), self.leases.scope(self.lease_context):
            with self.guard.admit("save_current_blend") as receipt:
                result = self.tool.save_current_blend(**(self.arguments | overrides))
                receipt["success"] = not result["isError"]
                return result["structuredContent"]

    def assertRefused(self, result, code):
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["errors"][0]["code"], code)
        self.operator.assert_not_called()

    def test_registered_authority_policy_and_strict_schema(self):
        declaration = self.effects.MANIFEST["save_current_blend"]
        self.assertTrue(self.effects.requires_lease(declaration))
        for principal, code in (
            (self._principal("reader"), "ROLE_FORBIDDEN"),
            (self.writer, "LEASE_REQUIRED"),
        ):
            with self.auth.scope(principal), self.assertRaisesRegex(ValueError, code):
                self.guard.fast_check("save_current_blend")
        child = dict(self.writer, scope="slot")
        with self.assertRaisesRegex(ValueError, "CREDENTIAL_SCOPE_FORBIDDEN"):
            self.effects.authorize("save_current_blend", child)
        self.assertEqual(self.policy.classify("save_current_blend"), "cpu_sync")
        self.assertEqual(
            self.policy.classify("save_current_blend", child=True), "forbidden"
        )
        schema = self.tool.TOOLS["save_current_blend"]["inputSchema"]
        self.assertEqual(self.schema.validate(self.arguments, schema), [])
        for key in self.arguments:
            self.assertTrue(
                self.schema.validate(
                    {k: v for k, v in self.arguments.items() if k != key}, schema
                ),
                key,
            )
        self.assertTrue(
            self.schema.validate(
                self.arguments | {"new_filepath": "other.blend"}, schema
            )
        )

    def test_saves_current_document_and_returns_disk_evidence(self):
        receipt = self.call()
        self.assertEqual(receipt["status"], "complete")
        saved = receipt["data"]
        self.assertEqual(
            saved,
            {
                "filepath": str(self.path),
                "scope": "entire_document",
                "byte_size": self.path.stat().st_size,
                "file_token_before": self.arguments["file_token"],
                "file_token_after": self.lease_tools.observe_write_context()[
                    "file_token"
                ],
            },
        )
        self.assertNotEqual(saved["file_token_before"], saved["file_token_after"])
        self.operator.assert_called_once_with(
            "EXEC_DEFAULT",
            filepath=str(self.path),
            check_existing=False,
            exit=False,
            incremental=False,
            show_save_modified_images_dialog=False,
        )

    def test_refuses_unconfirmed_wrong_or_relative_path_and_revision(self):
        self.assertRefused(self.call(confirm=False), "INVALID_INPUT")
        self.assertRefused(self.call(expected_filepath="active.blend"), "INVALID_INPUT")
        self.assertRefused(
            self.call(expected_filepath=str(self.path.with_name("other.blend"))),
            "STALE_OBSERVATION",
        )
        self.assertRefused(
            self.call(expected_revision="prior revision"), "STALE_OBSERVATION"
        )
        self.assertEqual(self.path.read_bytes(), b"old state")

    def test_refuses_disk_replacement_and_missing_file(self):
        replacement = self.path.with_name("replacement.blend")
        replacement.write_bytes(b"external changes")
        replacement.replace(self.path)
        self.assertRefused(self.call(), "STALE_OBSERVATION")
        self.assertEqual(self.path.read_bytes(), b"external changes")
        self.path.unlink()
        self.assertRefused(self.call(), "FILE_UNAVAILABLE")

    def test_refuses_pending_open_and_untitled(self):
        self.checkpoints.PENDING["path"] = "pending.blend"
        self.assertRefused(self.call(), "BUSY")
        self.checkpoints.PENDING.clear()
        self.bpy.data.filepath = ""
        self.assertRefused(self.call(), "UNSAVED_BLEND")
        observed = self.lease_tools.observe_write_context()
        self.assertEqual(observed["filepath"], "")
        self.assertEqual(observed["file_token"], "")
        self.assertTrue(observed["file_is_dirty"])

    def test_operator_unavailable_cancelled_or_unverified(self):
        self.operator.poll.return_value = False
        self.assertRefused(self.call(), "CAPABILITY_UNAVAILABLE")
        self.operator.poll.return_value = True
        self.operator.side_effect = None
        self.operator.return_value = {"CANCELLED"}
        self.assertEqual(self.call()["errors"][0]["code"], "BLEND_SAVE_FAILED")
        self.operator.return_value = object()
        self.assertEqual(self.call()["errors"][0]["code"], "BLEND_SAVE_FAILED")
        self.operator.side_effect = TypeError("unsupported operator property")
        self.assertEqual(self.call()["errors"][0]["code"], "BLEND_SAVE_FAILED")
        self.operator.side_effect = None
        self.operator.return_value = {"FINISHED"}
        self.assertEqual(self.call()["errors"][0]["code"], "BLEND_SAVE_UNVERIFIED")

        def removes_target(*_args, **_kwargs):
            self.path.unlink()
            return {"FINISHED"}

        self.operator.side_effect = removes_target
        self.assertEqual(self.call()["errors"][0]["code"], "BLEND_SAVE_UNVERIFIED")


if __name__ == "__main__":
    unittest.main()

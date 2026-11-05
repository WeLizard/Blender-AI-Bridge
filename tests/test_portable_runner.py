"""Focused invariants for the explicit portable test runner."""

from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path
import unittest


RUNNER_PATH = Path(__file__).with_name("run_portable.py")
SPEC = importlib.util.spec_from_file_location("portable_runner_under_test", RUNNER_PATH)
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class PortableRunnerTests(unittest.TestCase):
    def test_allowlist_contains_unique_flat_test_modules(self):
        self.assertEqual(len(RUNNER.ALLOWED_MODULES), len(set(RUNNER.ALLOWED_MODULES)))
        self.assertIn("test_portable_runner", RUNNER.ALLOWED_MODULES)
        tests_root = RUNNER.TESTS.resolve()
        for module_name in RUNNER.ALLOWED_MODULES:
            with self.subTest(module=module_name):
                self.assertTrue(module_name.isidentifier())
                self.assertTrue(module_name.startswith("test_"))
                module_path = RUNNER.TESTS / (module_name + ".py")
                self.assertEqual(module_path.resolve().parent, tests_root)
                self.assertTrue(module_path.is_file())

    def test_summary_counts_outcomes_not_subtest_events_as_passes(self):
        result = RUNNER.PortableResult()
        failed_case = unittest.FunctionTestCase(lambda: None)
        result.startTest(failed_case)
        for label in ("first", "second"):
            subtest = unittest.case._SubTest(failed_case, label, {})
            try:
                raise AssertionError(label)
            except AssertionError:
                import sys
                result.addSubTest(failed_case, subtest, sys.exc_info())
        result.stopTest(failed_case)

        expected_case = unittest.FunctionTestCase(lambda: None)
        result.startTest(expected_case)
        result.addExpectedFailure(expected_case, (AssertionError, AssertionError("expected"), None))
        result.stopTest(expected_case)

        unexpected_case = unittest.FunctionTestCase(lambda: None)
        result.startTest(unexpected_case)
        result.addUnexpectedSuccess(unexpected_case)
        result.stopTest(unexpected_case)

        passed_case = unittest.FunctionTestCase(lambda: None)
        result.startTest(passed_case)
        result.addSuccess(passed_case)
        result.stopTest(passed_case)

        summary = RUNNER._outcome_summary(result, 0.0)
        self.assertEqual(summary["run"], 4)
        self.assertEqual(summary["passed"], 1)  # only an actual addSuccess
        self.assertEqual(summary["failure_events"], 2)
        self.assertEqual(summary["failure_cases"], 1)
        self.assertEqual(summary["expected_failures"], 1)
        self.assertEqual(summary["unexpected_successes"], 1)
        self.assertFalse(summary["was_successful"])

    def test_atomic_json_collision_preserves_existing_temp_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            collision = root / ("report.json.%s.%s.tmp" % (RUNNER.os.getpid(), 123456))
            collision.write_bytes(b"foreign sentinel\n")
            original_time_ns = RUNNER.time.time_ns
            RUNNER.time.time_ns = lambda: 123456
            try:
                with self.assertRaises(FileExistsError):
                    RUNNER._atomic_json(report, {"ok": True})
            finally:
                RUNNER.time.time_ns = original_time_ns

            self.assertEqual(collision.read_bytes(), b"foreign sentinel\n")
            self.assertFalse(report.exists())


if __name__ == "__main__":
    unittest.main()

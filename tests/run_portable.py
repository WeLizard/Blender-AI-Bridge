"""Run only the Bridge portable test modules from the checked-in allowlist."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

# Explicit portable-only allowlist. Do not replace with discovery or filesystem scans.
CORE_MODULES = (
    "test_agent_slots",
    "test_asset_inspection_environment",
    "test_bab_cli",
    "test_candidate_control",
    "test_candidate_storage",
    "test_candidate_tasks",
    "test_client_context",
    "test_discovery_latency",
    "test_execution",
    "test_legacy_render_cancel",
    "test_project_save",
    "test_registry_errors",
    "test_render_job_ownership",
    "test_rig_studio_bridge",
    "test_s3_authority",
    "test_s3_child_control",
    "test_s3_dispatch",
    "test_s3_regressions",
    "test_scene_revision_numbers",
    "test_shared_gpu_child_environment",
    "test_shared_gpu_dispatch",
    "test_shared_gpu_faults",
    "test_shared_gpu_prior",
    "test_shared_gpu_process",
    "test_shared_gpu_reconfigure",
    "test_shared_gpu_scheduler",
    "test_stage_own_hunks",
    "test_texture_alignment",
    "test_viewport_focus",
)
EXTRA_MODULES = (
    "test_conformance_phases",
    "test_portable_runner",
    "test_recovery_callbacks",
    "test_recovery",
    "test_s3_preflight",
    "test_revision_receipt",
)
ALLOWED_MODULES = CORE_MODULES + EXTRA_MODULES


def _atomic_json(path: Path, payload: dict) -> None:
    temporary = path.with_name("%s.%s.%s.tmp" % (path.name, os.getpid(), time.time_ns()))
    created = False
    try:
        stream = temporary.open("x", encoding="utf-8", newline="\n")
        created = True
        with stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        if created:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _contract_check(addon_root: Path) -> dict:
    source = TESTS / "contract_conformance.py"
    spec = importlib.util.spec_from_file_location("portable_contract_conformance", source)
    if spec is None or spec.loader is None:
        raise RuntimeError("portable contract module could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
        code = module.portable_check(addon_root)
    try:
        result = json.loads(output.getvalue())
    except json.JSONDecodeError:
        result = {"ok": False, "runner_output_invalid": True}
    return {"exit_code": code, **result}


class PortableResult(unittest.TestResult):
    """Track actual test outcomes; subtest events can outnumber test cases."""

    def __init__(self):
        super().__init__()
        self.success_count = 0
        self.expected_failure_ids = []
        self.unexpected_success_ids = []

    def addSuccess(self, test):
        self.success_count += 1
        super().addSuccess(test)

    def addExpectedFailure(self, test, err):
        self.expected_failure_ids.append(test.id())
        super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test):
        self.unexpected_success_ids.append(test.id())
        super().addUnexpectedSuccess(test)

    def wasSuccessful(self):
        return super().wasSuccessful() and not self.unexpected_success_ids


def _outcome_summary(result, elapsed_seconds):
    def event_ids(events):
        return [test.id() for test, _detail in events]

    def owning_test(test):
        return getattr(test, "test_case", test)

    def case_ids(events):
        return sorted({owning_test(test).id() for test, _detail in events})

    return {
        "run": result.testsRun,
        "passed": result.success_count,
        "failures": len(result.failures),
        "failure_events": len(result.failures),
        "failure_cases": len(case_ids(result.failures)),
        "failure_test_ids": case_ids(result.failures),
        "failure_event_test_ids": event_ids(result.failures),
        "errors": len(result.errors),
        "error_events": len(result.errors),
        "error_cases": len(case_ids(result.errors)),
        "error_test_ids": case_ids(result.errors),
        "error_event_test_ids": event_ids(result.errors),
        "skipped": len(result.skipped),
        "skipped_test_ids": event_ids(result.skipped),
        "expected_failures": len(result.expected_failure_ids),
        "expected_failure_test_ids": list(result.expected_failure_ids),
        "unexpected_successes": len(result.unexpected_success_ids),
        "unexpected_success_test_ids": list(result.unexpected_success_ids),
        "was_successful": result.wasSuccessful(),
        "elapsed_seconds": elapsed_seconds,
    }


def run(modules: tuple[str, ...], addon_root: Path, temp_root: Path | None) -> tuple[dict, int]:
    report = {
        "runner": "explicit portable allowlist",
        "modules": list(modules),
        "module_count": len(modules),
        "unit_tests": {"run": 0, "passed": 0, "failures": 0, "errors": 0, "skipped": 0},
        "contract_portable": {"ok": False, "not_run": True},
        "result": "failed",
    }
    previous_env = {key: os.environ.get(key) for key in ("TEMP", "TMP", "TMPDIR")}
    tempfile_module = None
    previous_tempfile_dir = None
    try:
        if temp_root is not None:
            resolved_temp = temp_root.resolve(strict=True)
            if not resolved_temp.is_dir():
                raise ValueError("--temp-root must be an existing directory")
            for key in previous_env:
                os.environ[key] = str(resolved_temp)
            report["temp_root"] = str(resolved_temp)
            import tempfile

            tempfile_module = tempfile
            previous_tempfile_dir = tempfile.tempdir
            tempfile.tempdir = str(resolved_temp)
        else:
            report["temp_environment"] = {key: os.environ.get(key) for key in previous_env}

        if not addon_root.is_dir():
            raise ValueError("--addon-root must name an existing add-on source directory")
        sys.path.insert(0, str(TESTS))
        try:
            loader = unittest.TestLoader()
            suite = loader.loadTestsFromNames(list(modules))
            for name in modules:
                imported = sys.modules.get(name)
                if imported is None:
                    # TestLoader represents import failures as _FailedTest entries,
                    # which must remain visible in the errors count below.
                    continue
                module_file = Path(getattr(imported, "__file__", "")).resolve()
                if not module_file.is_relative_to(TESTS.resolve()):
                    raise RuntimeError("allowlisted module resolved outside tests directory")
            result = PortableResult()
            start = time.monotonic()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                suite.run(result)
            elapsed = time.monotonic() - start
            report["unit_tests"] = _outcome_summary(result, elapsed)
        finally:
            sys.path.remove(str(TESTS))

        contract = _contract_check(addon_root)
        report["contract_portable"] = contract
        success = result.wasSuccessful() and contract.get("exit_code") == 0 and contract.get("ok") is True
        report["result"] = "passed" if success else "failed"
        return report, 0 if success else 1
    except Exception as exc:
        report["runner_error_type"] = type(exc).__name__
        return report, 1
    finally:
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if tempfile_module is not None:
            tempfile_module.tempdir = previous_tempfile_dir


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-file", required=True, type=Path, help="fresh caller-owned JSON report path")
    parser.add_argument("--temp-root", type=Path, help="existing directory inherited as TEMP/TMP/TMPDIR by child processes")
    parser.add_argument("--addon-root", type=Path, default=ROOT / "addon", help="add-on source root for the portable contract phase")
    parser.add_argument("--module", action="append", choices=ALLOWED_MODULES, help="optional subset from the fixed allowlist; repeat as needed")
    args = parser.parse_args(argv)

    report_path = args.report_file.absolute()
    if not report_path.parent.is_dir():
        parser.error("--report-file parent directory must already exist")
    if report_path.exists() or report_path.is_symlink():
        parser.error("--report-file must name a fresh path")
    modules = tuple(args.module) if args.module else ALLOWED_MODULES
    report, exit_code = run(modules, args.addon_root.resolve(), args.temp_root)
    report["report_complete"] = True
    report["exit_code"] = exit_code
    try:
        _atomic_json(report_path, report)
    except Exception as exc:
        print(json.dumps({"result": "failed", "runner_error_type": type(exc).__name__}, ensure_ascii=True), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, separators=(",", ":")), flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

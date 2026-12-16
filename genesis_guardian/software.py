"""A pinned unittest verifier for a trusted, synthetic pricing project."""

import json
from pathlib import Path
from secrets import token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory

from .core import sha

APPLICATION = "app.py"
TEST_SOURCE = "unittest.tests"
RUNNER_SOURCE = "unittest.runner"
REQUIRED_TEST = "test_demo.Demo.test_total"

_TEST_FILE = "test_demo.py"
_RUNNER_FILE = "runner.py"
_VERIFIER = ("unittest", "1")
_TIMEOUT = 5
_LIMITATION = "Coverage is limited to the pinned tests for the synthetic pricing project."

_CORRECT_APP = b"def total(count):\n    return 21 * count\n"
_BROKEN_APP = b"def total(count):\n    return 20 * count\n"
_APPROVED_APPS = (_CORRECT_APP, _BROKEN_APP)
_BASE_TEST = b"""import unittest
from app import total


class Demo(unittest.TestCase):
    def test_smoke(self):
        self.assertTrue(callable(total))

"""
_PASSING_TEST = b"""    def test_total(self):
        self.assertEqual(total(100), 2100)
"""
_APPROVED_TESTS = {
    "passed": _BASE_TEST + _PASSING_TEST,
    "required_skipped": _BASE_TEST + b'    @unittest.skip("required")\n' + _PASSING_TEST,
    "missing": _BASE_TEST + _PASSING_TEST.replace(b"test_total", b"check_total"),
    "test_error": _BASE_TEST + b'    def test_total(self):\n        raise RuntimeError("fixture")\n',
    "expected_failure": _BASE_TEST + b"    @unittest.expectedFailure\n" + _PASSING_TEST.replace(
        b"2100", b"2200"
    ),
    "optional_skipped": _BASE_TEST + _PASSING_TEST + b"""
    @unittest.skip("optional")
    def test_optional(self):
        pass
""",
    "assertion_failure": _BASE_TEST + _PASSING_TEST.replace(b"2100", b"2200"),
    "zero_tests": b"# This approved scenario has no tests.\n",
}
_RUNNER = b"""import hashlib
import io
import json
from pathlib import Path
import sys
import unittest


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = []
        self.passed = []

    def startTest(self, test):
        super().startTest(test)
        self.started.append(test.id())

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())


files = ("app.py", "test_demo.py", "runner.py")
snapshot = {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in files}
suite = unittest.defaultTestLoader.discover(".")
result = unittest.TextTestRunner(stream=io.StringIO(), resultclass=RecordingResult).run(suite)
events = {
    "started": result.started,
    "passed": result.passed,
    "skipped": [test.id() for test, _ in result.skipped],
    "expected_failures": [test.id() for test, _ in result.expectedFailures],
    "unexpected_successes": [test.id() for test in result.unexpectedSuccesses],
    "errors": [test.id() for test, _ in result.errors],
    "failures": [test.id() for test, _ in result.failures],
}
print(json.dumps({
    "run_id": sys.argv[1], "invocation": sys.argv[2], "files": snapshot, "events": events,
}))
raise SystemExit(0 if result.wasSuccessful() else 1)
"""
_EVENT_KEYS = {
    "started", "passed", "skipped", "expected_failures", "unexpected_successes",
    "errors", "failures",
}


def sample_sources(scenario: str = "passed") -> dict[str, bytes]:
    """Provide stage 4's trusted test module and runner for a named lab scenario."""
    return {TEST_SOURCE: _APPROVED_TESTS[scenario], RUNNER_SOURCE: _RUNNER}


def sample_files(*, broken: bool = False) -> dict[str, bytes]:
    """Provide stage 4's correct or deliberately broken synthetic application."""
    return {APPLICATION: _BROKEN_APP if broken else _CORRECT_APP}


def make_contract(sources: dict[str, bytes], *, task: str) -> dict:
    """Pin the approved test and runner before the trusted host accepts output."""
    if (sources.keys() != {TEST_SOURCE, RUNNER_SOURCE}
            or sources[RUNNER_SOURCE] != _RUNNER
            or sources[TEST_SOURCE] not in _APPROVED_TESTS.values()):
        raise ValueError("Only the pinned synthetic unittest sources can be used")
    return {
        "task": task,
        "version": 1,
        "authority": "Guardian stage 4 synthetic software lab",
        "date": "2026-12-16",
        "outputs": [APPLICATION],
        "sources": {name: sha(content) for name, content in sources.items()},
        "requirements": [{
            "id": "software.required_test",
            "required": True,
            "severity": "critical",
            "verifier": _VERIFIER[0],
            "version": _VERIFIER[1],
            "expected": REQUIRED_TEST,
        }],
    }


def verifiers() -> dict:
    """Return the verifier registry for the trusted host."""
    return {_VERIFIER: _verify_test}


def _verify_test(requirement, files, sources, run_id):
    observed = {"required_test": REQUIRED_TEST, "violations": [REQUIRED_TEST]}

    def outcome(status, reason):
        return {
            "status": status,
            "observed": observed,
            "location": REQUIRED_TEST,
            "reason": reason,
            "limitations": [_LIMITATION],
        }

    if requirement["expected"] != REQUIRED_TEST or sources.get(RUNNER_SOURCE) != _RUNNER:
        return outcome("ERROR", "The contract or runner differs from the approved unittest setup")
    tests = next((test for test in _APPROVED_TESTS.values() if test == sources.get(TEST_SOURCE)), None)
    if tests is None:
        return outcome("ERROR", "The test module is outside the approved fixture set")
    app = next((item for item in _APPROVED_APPS if item == files.get(APPLICATION)), None)
    if app is None:
        return outcome("FAIL", "The application is outside the approved synthetic fixture set")

    staged = {APPLICATION: app, _TEST_FILE: tests, _RUNNER_FILE: _RUNNER}
    expected_hashes = {name: sha(data) for name, data in staged.items()}
    observed["files"] = expected_hashes
    invocation = token_hex(16)
    try:
        with TemporaryDirectory(prefix="guardian-unittest-") as directory:
            workspace = Path(directory)
            for name, data in staged.items():
                (workspace / name).write_bytes(data)
            process = subprocess.run(
                [sys.executable, "-ISB", _RUNNER_FILE, run_id, invocation],
                cwd=workspace,
                env={},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                timeout=_TIMEOUT,
                check=False,
            )
            observed["returncode"] = process.returncode
            if any(
                not (workspace / name).is_file()
                or (workspace / name).read_bytes() != data
                for name, data in staged.items()
            ):
                return outcome("STALE", "The application, tests, or runner changed during execution")
    except subprocess.TimeoutExpired:
        return outcome("ERROR", "The pinned unittest runner timed out")
    except (OSError, UnicodeError):
        return outcome("ERROR", "The pinned unittest runner could not be staged or read")

    try:
        report = json.loads(process.stdout)
    except (TypeError, ValueError):
        return outcome("ERROR", "The pinned unittest runner did not produce a valid receipt")
    if not isinstance(report, dict) or report.keys() != {"run_id", "invocation", "files", "events"}:
        return outcome("ERROR", "The unittest receipt has an invalid structure")
    if (
        report["run_id"] != run_id or report["invocation"] != invocation
        or report["files"] != expected_hashes
    ):
        return outcome("STALE", "The unittest receipt belongs to a different run or file version")

    events = report["events"]
    if (
        not isinstance(events, dict) or events.keys() != _EVENT_KEYS
        or any(not isinstance(ids, list) or any(not isinstance(id_, str) for id_ in ids)
               for ids in events.values())
        or process.returncode not in (0, 1)
        or (process.returncode == 0) != (not any(
            events[key] for key in ("failures", "errors", "unexpected_successes")
        ))
    ):
        return outcome("ERROR", "The unittest receipt is inconsistent with the process outcome")
    observed["events"] = events
    observed["receipt_run_id"] = report["run_id"]

    if events["failures"] or events["errors"]:
        observed["violations"] = sorted(set(events["failures"] + events["errors"]))
        if events["failures"]:
            return outcome("FAIL", "A unittest assertion failed")
        return outcome("ERROR", "A unittest error prevented verification")
    if (
        events["started"].count(REQUIRED_TEST) != 1
        or events["passed"].count(REQUIRED_TEST) != 1
        or process.returncode != 0
        or any(REQUIRED_TEST in events[key] for key in ("skipped", "expected_failures"))
    ):
        return outcome("UNKNOWN", "The required unittest has no single observed successful execution")
    observed["violations"] = []
    return outcome("PASS", "The required unittest started and succeeded once")

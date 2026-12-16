import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from genesis_guardian.software import (
    APPLICATION,
    REQUIRED_TEST,
    RUNNER_SOURCE,
    TEST_SOURCE,
    make_contract,
    sample_files,
    sample_sources,
    verifiers,
)
from genesis_guardian.host import Host


class SoftwareTests(unittest.TestCase):
    def setUp(self):
        self.workspace = TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)

    def create_host(self, scenario="passed"):
        sources = sample_sources(scenario)
        contract = make_contract(sources, task=f"software.{scenario}")
        return Host(contract, verifiers(), source_reader=lambda: sources), sources

    def verify_and_deliver(self, scenario, verdict, event, *, broken=False):
        host, _ = self.create_host(scenario)
        files = sample_files(broken=broken)
        run_id = f"run.{scenario}"
        result = host.verify(files, run_id=run_id)
        self.assertEqual(result["verdict"], verdict)
        observed = result["checks"][0]["observed"]
        self.assertEqual(observed["required_test"], REQUIRED_TEST)
        if event is not None:
            self.assertEqual(observed["events"][event], [REQUIRED_TEST])
        self.assertEqual(observed["violations"], [] if verdict == "ACCEPT" else [REQUIRED_TEST])
        destination = self.root / scenario
        delivered = host.deliver(files, destination, run_id=run_id)
        self.assertEqual(delivered["delivered"], verdict == "ACCEPT")
        if delivered["delivered"]:
            self.assertEqual(list(destination.iterdir()), [destination / APPLICATION])
            self.assertEqual((destination / APPLICATION).read_bytes(), files[APPLICATION])
        else:
            self.assertFalse(destination.exists())
        return observed

    def test_required_test_passes(self):
        observed = self.verify_and_deliver("passed", "ACCEPT", None)
        self.assertEqual(observed["events"]["started"].count(REQUIRED_TEST), 1)
        self.assertEqual(observed["events"]["passed"].count(REQUIRED_TEST), 1)
        self.assertEqual(observed["returncode"], 0)

    def test_required_test_skipped_despite_zero_exit(self):
        observed = self.verify_and_deliver("required_skipped", "INCONCLUSIVE", "skipped")
        self.assertEqual(observed["returncode"], 0)
        self.assertTrue(observed["events"]["passed"])

    def test_required_test_not_discovered_despite_a_passing_test(self):
        observed = self.verify_and_deliver("missing", "INCONCLUSIVE", None)
        self.assertNotIn(REQUIRED_TEST, observed["events"]["started"])
        self.assertTrue(observed["events"]["passed"])

    def test_report_for_previous_application_bytes_cannot_deliver(self):
        host, _ = self.create_host()
        files = sample_files()
        self.assertEqual(host.verify(files, run_id="run.original")["verdict"], "ACCEPT")
        files[APPLICATION] += b"# revision B\n"
        destination = self.root / "revised"
        result = host.deliver(files, destination, run_id="run.original")
        self.assertEqual(result["verdict"], "STALE")
        self.assertFalse(result["delivered"])
        self.assertFalse(destination.exists())

    def test_fixture_runtime_error_blocks_delivery(self):
        self.verify_and_deliver("test_error", "BLOCKED", "errors")

    def test_expected_failure_does_not_count_as_a_pass(self):
        observed = self.verify_and_deliver("expected_failure", "INCONCLUSIVE", "expected_failures")
        self.assertEqual(observed["returncode"], 0)

    def test_optional_skip_does_not_block_delivery(self):
        observed = self.verify_and_deliver("optional_skipped", "ACCEPT", None)
        self.assertEqual(observed["events"]["skipped"], ["test_demo.Demo.test_optional"])
        self.assertEqual(observed["events"]["passed"].count(REQUIRED_TEST), 1)

    def test_required_assertion_failure_rejects_delivery(self):
        self.verify_and_deliver("assertion_failure", "REJECT", "failures")

    def test_no_tests_discovered_despite_zero_exit(self):
        observed = self.verify_and_deliver("zero_tests", "INCONCLUSIVE", None)
        self.assertEqual(observed["returncode"], 0)
        self.assertEqual(observed["events"]["started"], [])

    def test_test_content_change_invalidates_accept_even_with_same_test_id(self):
        host, sources = self.create_host()
        files = sample_files()
        self.assertEqual(host.verify(files, run_id="run.tests")["verdict"], "ACCEPT")
        sources[TEST_SOURCE] = sources[TEST_SOURCE].replace(
            b"self.assertEqual(total(100), 2100)", b"pass"
        )
        self.assertIn(b"def test_total(self):", sources[TEST_SOURCE])
        destination = self.root / "changed-tests"
        result = host.deliver(files, destination, run_id="run.tests")
        self.assertEqual(result["verdict"], "STALE")
        self.assertFalse(result["delivered"])
        self.assertFalse(destination.exists())

    def assert_replayed_receipt_is_stale(self, run_id):
        host, _ = self.create_host()
        files = sample_files()
        real_run = subprocess.run
        recorded = []

        def record(*args, **kwargs):
            report = real_run(*args, **kwargs)
            recorded.append(report)
            return report

        with patch("genesis_guardian.software.subprocess.run", side_effect=record):
            self.assertEqual(host.verify(files, run_id="run.first")["verdict"], "ACCEPT")
        self.assertEqual(len(recorded), 1)
        with patch("genesis_guardian.software.subprocess.run", return_value=recorded[0]):
            result = host.verify(files, run_id=run_id)
        self.assertEqual(result["verdict"], "STALE")
        destination = self.root / "replayed-report"
        self.assertFalse(host.deliver(files, destination, run_id=run_id)["delivered"])
        self.assertFalse(destination.exists())

    def test_report_from_a_different_run_is_stale(self):
        self.assert_replayed_receipt_is_stale("run.other")

    def test_receipt_replay_is_stale_even_when_run_id_is_reused(self):
        self.assert_replayed_receipt_is_stale("run.first")

    def test_same_required_test_catches_deliberately_broken_application(self):
        self.verify_and_deliver("passed", "REJECT", "failures", broken=True)

    def test_changed_runner_cannot_be_executed(self):
        host, sources = self.create_host()
        sources[RUNNER_SOURCE] += b"# revision\n"
        with patch("genesis_guardian.software.subprocess.run") as child:
            result = host.verify(sample_files(), run_id="run.altered-runner")
        self.assertEqual(result["verdict"], "STALE")
        child.assert_not_called()
        with self.assertRaises(ValueError):
            make_contract(sources, task="software.altered-runner")

    def test_arbitrary_producer_python_cannot_be_executed_or_delivered(self):
        host, _ = self.create_host()
        files = {APPLICATION: b"raise RuntimeError('this must never be executed')\n"}
        with patch("genesis_guardian.software.subprocess.run") as child:
            self.assertEqual(host.verify(files, run_id="run.untrusted")["verdict"], "REJECT")
        child.assert_not_called()
        destination = self.root / "untrusted"
        self.assertFalse(host.deliver(files, destination, run_id="run.untrusted")["delivered"])
        self.assertFalse(destination.exists())

    def test_test_bytes_outside_the_approved_set_cannot_be_pinned(self):
        sources = sample_sources()
        sources[TEST_SOURCE] += b"# revision\n"
        with self.assertRaises(ValueError):
            make_contract(sources, task="software.altered-test")

    def test_subprocess_timeout_is_blocked(self):
        host, _ = self.create_host()
        with patch(
            "genesis_guardian.software.subprocess.run",
            side_effect=subprocess.TimeoutExpired("pinned runner", 1),
        ):
            result = host.verify(sample_files(), run_id="run.timeout")
        self.assertEqual(result["verdict"], "BLOCKED")

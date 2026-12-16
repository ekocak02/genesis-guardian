"""Trusted local orchestration, using only synthetic in-memory inputs."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from genesis_guardian.host import ApprovalRequired, Host


def fingerprint(data):
    return sha256(data).hexdigest()


def check(rule, files, sources, run_id):
    value = files["quote"] == sources["approved"]
    return dict(status="PASS" if value else "FAIL", observed=value,
                location="quote", reason="exact copy", limitations=[])


class HostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "out"
        self.files = {"quote": b"approved", "note": b"public"}
        self.sources = {"approved": b"approved"}
        self.contract = dict(
            task="task", version=1, authority="owner", date="2026-12-16",
            outputs=["quote", "note"], sources={"approved": fingerprint(b"approved")},
            requirements=[dict(id="copy", required=True, severity="critical",
                               verifier="same", version="1", expected=True)])
        self.registry = {("same", "1"): check}
        self.host = self.build()

    def build(self, **options):
        return Host(self.contract, self.registry, source_reader=lambda: self.sources, **options)

    def verify(self, **changes):
        return self.host.verify(self.files | changes, run_id="r")

    def publish(self, **changes):
        return self.host.deliver(self.files | changes, self.dest, run_id="r")

    def test_group_decisions_before_work(self):
        with self.assertRaises(ApprovalRequired) as error:
            self.build(pending=["Which currency?", "Approve margin?", "Which currency?"])
        self.assertEqual(error.exception.questions, ("Which currency?", "Approve margin?"))
        self.registry.clear()
        with self.assertRaises(ValueError):
            self.build()

    def test_pinned_and_single_use(self):
        self.contract["requirements"].clear()
        self.registry.clear()
        report = self.verify()
        self.assertEqual(report["verdict"], "ACCEPT")
        report.clear()
        self.assertTrue(self.publish()["delivered"])
        self.assertEqual({p.name: p.read_bytes() for p in self.dest.iterdir()}, self.files)
        self.dest = self.root / "again"
        self.assertFalse(self.publish()["delivered"])
        self.assertFalse(self.dest.exists())

    def test_forged_or_superseded(self):
        self.verify()
        self.verify(quote=b"invalid")["verdict"] = "ACCEPT"
        self.assertFalse(self.publish()["delivered"])
        self.verify()
        with self.assertRaises(ValueError):
            self.verify(note=123)
        self.assertFalse(self.publish()["delivered"])
        self.verify()
        self.host = self.build()
        self.assertFalse(self.publish()["delivered"])
        self.assertFalse(self.dest.exists())

    def test_stale_copy_run_sources_and_policy(self):
        self.verify()
        self.assertEqual(self.publish(note=b"changed")["verdict"], "STALE")
        self.assertFalse(self.publish()["delivered"])
        self.verify()
        self.assertEqual(self.host.deliver(self.files, self.dest, run_id="x")["verdict"], "STALE")
        self.verify()
        self.sources["approved"] = b"next"
        self.assertEqual(self.publish()["verdict"], "STALE")
        self.sources["approved"] = b"approved"
        self.host = self.build(contract_reader=lambda: self.contract)
        self.verify()
        self.contract["task"] = "new"
        self.assertEqual(self.publish()["verdict"], "STALE")
        self.assertFalse(self.dest.exists())

    def test_verifier_fault_and_injection(self):
        for callback in [Mock(side_effect=RuntimeError()), Mock(return_value={"status": "PASS"}),
                         Mock(return_value=check(None, self.files, self.sources, "r") | {"binding": "fake"})]:
            self.registry["same", "1"] = callback
            self.host = self.build()
            self.assertEqual(self.verify()["verdict"], "BLOCKED")
            self.assertFalse(self.publish()["delivered"])

    def test_failure_then_retry(self):
        self.verify()
        with patch("os.fsync", side_effect=OSError("disk")):
            attempt = self.publish()
        self.assertEqual(attempt["verdict"], "ACCEPT")
        self.assertFalse(attempt["delivered"])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(self.publish()["delivered"])

    def test_no_replace_even_empty_or_link(self):
        self.verify()
        self.dest.mkdir()
        self.assertFalse(self.publish()["delivered"])
        self.assertEqual(list(self.dest.iterdir()), [])
        self.dest.rmdir()
        self.dest.symlink_to("missing")
        self.assertFalse(self.publish()["delivered"])
        self.assertTrue(self.dest.is_symlink())

    def test_concurrent_delivery_once(self):
        self.verify()
        def attempt(i):
            return self.host.deliver(self.files, self.root / str(i), run_id="r")["delivered"]
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 1)
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_source_update_during_staging(self):
        self.verify()
        with patch("os.fsync", side_effect=lambda _: self.sources.clear()):
            self.assertEqual(self.publish()["verdict"], "STALE")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_one_authorized_repair(self):
        bad = self.files | {"quote": b"incorrect"}
        for allowed, result, verdict in [(set(), self.files, "REJECT"),
                                         ({"copy"}, bad, "REJECT"),
                                         ({"copy"}, self.files, "ACCEPT")]:
            repair = Mock(return_value=result)
            report, files = self.host.verify_with_repair(
                bad, run_id="r", repair=repair, allowed=allowed)
            self.assertEqual(repair.call_count, int(bool(allowed)))
            self.assertEqual(report["verdict"], verdict)
            self.assertEqual(report["run_id"], "r-repair" if allowed else "r")
            delivered = self.host.deliver(files, self.dest, run_id=report["run_id"])
            self.assertEqual(delivered["delivered"], verdict == "ACCEPT")
        self.assertEqual(self.dest.joinpath("quote").read_bytes(), b"approved")

    def test_no_grant_for_missing_or_extra_files(self):
        for files in [{"quote": b"approved"}, self.files | {"private": b"log"}]:
            report = self.host.verify(files, run_id="r")
            self.assertEqual(report["verdict"], "REJECT")
            self.assertFalse(self.publish()["delivered"])

    def test_repair_fails_closed_for_protected_files_or_mixed_failures(self):
        bad = self.files | {"quote": b"wrong"}
        repair = Mock(return_value=self.files | {"note": b"changed"})
        with self.assertRaises(ValueError):
            self.host.verify_with_repair(bad, run_id="r", repair=repair,
                                         allowed={"copy"}, protected={"note"})
        self.assertFalse(self.publish()["delivered"])
        self.contract["requirements"].append(dict(
            self.contract["requirements"][0], id="second", verifier="broken"))
        self.registry["broken", "1"] = Mock(side_effect=RuntimeError())
        self.host = self.build()
        repair.reset_mock()
        result, final = self.host.verify_with_repair(
            bad, run_id="r", repair=repair, allowed={"copy", "second"})
        self.assertEqual([r["status"] for r in result["checks"]], ["FAIL", "ERROR"])
        self.assertEqual(final, bad)
        repair.assert_not_called()

    def test_private_staging_and_source_lock(self):
        guard = threading.Lock()
        stage = self.root / "private"
        stage.mkdir(mode=0o700)
        self.host = self.build(source_lock=guard, staging_root=stage)
        self.verify()
        from genesis_guardian.host import _publish

        def observe(payload, destination):
            self.assertTrue(guard.locked())
            self.assertEqual(payload.parent.parent, stage)
            self.assertEqual(payload.parent.stat().st_mode & 0o777, 0o700)
            self.assertFalse(self.dest.exists())
            _publish(payload, destination)

        with patch("genesis_guardian.host._publish", side_effect=observe):
            self.assertTrue(self.publish()["delivered"])
        self.assertEqual(list(stage.iterdir()), [])

    def test_private_staging_rejects_readable_directory(self):
        self.host = self.build(staging_root=self.root)
        self.verify()
        self.root.chmod(0o755)
        self.assertFalse(self.publish()["delivered"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_opaque_reader_failure_revokes_authority(self):
        self.verify()
        self.host._reader = Mock(side_effect=PermissionError("private path"))
        result = self.publish()
        self.assertFalse(result["delivered"])
        self.assertEqual(result["verdict"], "BLOCKED")
        self.assertNotIn("private path", result["reason"])
        self.assertFalse(self.publish()["delivered"])

    def test_racing_hosts_cannot_both_win(self):
        hosts = [self.build(), self.build()]
        for i, host in enumerate(hosts):
            host.verify(self.files | {"note": bytes([i])}, run_id="r")
        barrier = threading.Barrier(2)
        def attempt(i):
            barrier.wait(timeout=5)
            return hosts[i].deliver(self.files | {"note": bytes([i])},
                                    self.dest, run_id="r")["delivered"]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(sum(results), 1)
        self.assertEqual((self.dest / "note").read_bytes(), bytes([results.index(True)]))

    def test_default_staging_requires_private_destination_parent(self):
        self.verify()
        self.root.chmod(0o755)
        self.assertFalse(self.publish()["delivered"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_repair_keeps_first_failure(self):
        report, _ = self.host.verify_with_repair(
            self.files | {"quote": b"wrong"}, run_id="r", repair=lambda f, r: self.files,
            allowed={"copy"})
        self.assertEqual(report["verdict"], "ACCEPT")
        initial, = report["repair_history"]
        self.assertEqual(initial["verdict"], "REJECT")
        self.assertEqual(initial["run_id"], "r")
        self.assertNotEqual(initial["binding"], report["binding"])

    def test_bad_status_does_not_hide_known_failure(self):
        self.contract["requirements"].append(dict(
            self.contract["requirements"][0], id="second", verifier="broken"))
        self.registry["broken", "1"] = Mock(
            return_value=check(None, self.files, self.sources, "r") | {"status": "INVALID"})
        self.host = self.build()
        report = self.verify(quote=b"wrong")
        self.assertEqual(report["verdict"], "REJECT")
        self.assertEqual([item["status"] for item in report["checks"]], ["FAIL", "ERROR"])

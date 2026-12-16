"""Independent fixtures for the decision protocol."""
import hashlib
import json
import subprocess
import sys
import unittest

from genesis_guardian import digest, run, sha


def fingerprint(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def fixture(*statuses):
    sources = {"catalog": "1" * 64}
    requirements = [
        dict(id=f"r{i}", required=True, severity="critical", verifier="compare",
             version="2", expected={"value": i})
        for i in range(len(statuses))
    ]
    contract = dict(task="örnek", authority="team", version=1, date="2026-12-16",
                    outputs=["report"], sources=sources.copy(), requirements=requirements)
    inputs = dict(run_id="a", artifacts={"report": "a" * 64}, sources=sources)
    binding = fingerprint(dict(contract_hash=fingerprint(contract), **inputs))
    rows = [
        dict(requirement=f"r{i}", verifier="compare", version="2",
             binding=fingerprint(dict(binding=binding, requirement=f"r{i}")),
             status=status, observed=i, location=f"row {i}", reason="comparison", limitations=[])
        for i, status in enumerate(statuses)
    ]
    return dict(contract=contract, evidence=rows, **inputs)


def cli(command, payload):
    return subprocess.run([sys.executable, "-B", "-m", "genesis_guardian", command],
                          input=payload, capture_output=True, timeout=10)


class Protocol(unittest.TestCase):
    def test_python_cli(self):
        data = fixture("PASS", "PASS")
        contract = data["contract"]
        self.assertEqual(sha(b"abc"), hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(digest(contract), fingerprint(contract))
        for cmd, request in [("validate", dict(contract=contract)), ("verify", data)]:
            result = run(cmd, request)
            self.assertEqual(result["contract_hash"], fingerprint(contract))
            p = cli(cmd, json.dumps(request).encode())
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(p.stdout), result)
        self.assertEqual(result["verdict"], "ACCEPT")
        self.assertEqual(result["binding"], fingerprint(dict(
            contract_hash=fingerprint(contract), run_id=data["run_id"],
            sources=data["sources"], artifacts=data["artifacts"])))
        self.assertNotEqual(data["evidence"][0]["binding"], data["evidence"][1]["binding"])

    def test_cli_rejects_malformed_json(self):
        raw = json.dumps({"contract": fixture("PASS")["contract"]}).encode()
        for bad in (raw.replace(b'"value":', b'"value":2,"value":'), raw + b"{}", b"\xff",
                    raw.replace(b'"value": 0', b'"value": NaN'), b"[" * 2000,
                    raw.replace(b'"value": 0', b'"value": 1e-400'),
                    raw.replace(b'"value": 0', b'"value": 1.0000000000000001')):
            p = cli("validate", bad)
            self.assertEqual(p.returncode, 2)
            self.assertFalse(p.stdout)
            self.assertIn("error", json.loads(p.stderr))

    def test_closed_contract(self):
        valid = fixture("PASS")["contract"]
        first = valid["requirements"][0]
        for field, candidates in {
            "version": [True, 1.0, "1", 2], "task": [" ", 2], "authority": [None],
            "date": ["2026-02-29", "20261216"], "sources": [{"x": "1" * 63}],
            "outputs": [[], ["x", "x"], [".."], ["../x"], ["a\\b"], ["a\0"]],
            "requirements": [[], [first, dict(first, expected=99)], [dict(first, required=False)],
                             [dict(first, required=1)], [dict(first, waiver=True)], [dict(first, severity="anything")]],
            "extra": [True],
        }.items():
            for value in candidates:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    run("validate", {"contract": dict(valid, **{field: value})})

    def test_evidence_errors(self):
        data = fixture("PASS")
        row = data["evidence"][0]
        for patch in (dict(version="1"), dict(verifier="other"), dict(requirement="other"),
                      dict(status="NOT_APPLICABLE"), dict(binding="abc"), dict(status=[]),
                      dict(location=""), dict(reason=False), dict(limitations=""),
                      dict(extra=True), dict(observed={1: 2}), dict(observed=(1,)),
                      dict(observed=float("inf")), dict(observed="\ud800")):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                run("verify", dict(data, evidence=[dict(row, **patch)]))
        with self.assertRaises(ValueError):
            run("verify", dict(data, evidence=[row, row]))
        with self.assertRaises(ValueError):
            run("verify", dict(data, verdict="ACCEPT"))

    def test_priority_and_coverage(self):
        statuses = ["STALE", "FAIL", "CONFLICT", "ERROR", "SKIPPED", "UNKNOWN", "PASS"]
        for i, verdict in enumerate(["STALE", "REJECT", "NEEDS_REVIEW", "BLOCKED",
                                     "INCONCLUSIVE", "INCONCLUSIVE", "ACCEPT"]):
            data = fixture(*statuses[i:])
            data["evidence"].reverse()
            report = run("verify", data)
            self.assertEqual(report["verdict"], verdict)
            self.assertEqual([c["status"] for c in report["checks"]], statuses[i:])
        data = fixture("PASS", "PASS")
        data["evidence"].pop()
        report = run("verify", data)
        self.assertEqual(report["verdict"], "INCONCLUSIVE")
        self.assertEqual(report["checks"][1]["status"], "UNKNOWN")
        self.assertIn("r1", report["card"])
        data["contract"]["requirements"][1]["required"] = False
        binding = fingerprint(dict(
            contract_hash=fingerprint(data["contract"]), run_id=data["run_id"],
            sources=data["sources"], artifacts=data["artifacts"]))
        data["evidence"][0]["binding"] = fingerprint(dict(binding=binding, requirement="r0"))
        self.assertEqual(run("verify", data)["verdict"], "ACCEPT")

    def test_stale_and_scope(self):
        data = fixture("FAIL", "PASS")
        contract = data["contract"]
        for patch in (dict(run_id="b"), dict(contract=dict(contract, task="other")),
                      dict(contract=dict(contract, requirements=contract["requirements"][:1]),
                           evidence=data["evidence"][:1]),
                      dict(artifacts={"report": "b" * 64}), dict(sources={})):
            self.assertEqual(run("verify", dict(data, **patch))["verdict"], "STALE")
        for artifacts in ({}, {"report": "a" * 64, "log": "c" * 64}):
            self.assertEqual(run("verify", dict(data, artifacts=artifacts, evidence=[]))
                             ["verdict"], "REJECT")

    def test_single_failure(self):
        report = run("verify", fixture(*(["PASS"] * 99 + ["FAIL"])))
        self.assertEqual(report["verdict"], "REJECT")
        self.assertEqual(len(report["checks"]), 100)
        self.assertIn("r99", report["card"])
        self.assertIn("row 99", report["card"])

    def test_bounded_card(self):
        report = run("verify", fixture(*(["ERROR"] * 20 + ["FAIL"])))
        self.assertEqual(len(report["checks"]), 21)
        self.assertLessEqual(len(report["card"].splitlines()), 8)
        self.assertIn("16 more", report["card"])
        self.assertIn("r20", report["card"])

    def test_card_quotes_unicode_controls(self):
        data = fixture("FAIL")
        data["evidence"][0]["reason"] = "Invalid\u2028ACCEPT\u202e"
        report = run("verify", data)
        self.assertEqual(len(report["card"].splitlines()), 3)
        self.assertNotIn("\u202e", report["card"])
        self.assertEqual(report["checks"][0]["reason"], data["evidence"][0]["reason"])

    def test_renamed_pass_cannot_replace_failure(self):
        data = fixture("PASS", "FAIL")
        data["evidence"][1] = dict(data["evidence"][0], requirement="r1")
        report = run("verify", data)
        self.assertEqual(report["verdict"], "STALE")
        self.assertEqual([c["status"] for c in report["checks"]], ["PASS", "STALE"])
        self.assertEqual(report["checks"][1]["reported_status"], "PASS")
        self.assertEqual(json.loads(cli("verify", json.dumps(data).encode()).stdout), report)

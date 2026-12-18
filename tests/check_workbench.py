"""Mandatory HANDS integration gate, run separately from standalone discovery."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from examples.tribunal import build_workbench, load_glassbox
from genesis_guardian.host import Host
from genesis_guardian.tribunal import make_contract, make_sources, verifiers

HERE = Path(__file__).resolve().parents[1] / "examples"
FIXTURES = HERE / "glassbox"


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.private = self.root / "private"
        self.destination = self.root / "receiver"

    def cli(self, price, cost, expected):
        result = subprocess.run([
            sys.executable, "-B", HERE / "tribunal.py", "--fixtures", FIXTURES,
            "--private", self.private, "--recipient", self.destination,
            "--price-usd", price, "--cost-cents", str(cost),
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        if expected == 2:
            self.assertFalse(self.private.exists())
            self.assertFalse(self.destination.exists())
            return
        producer = self.private / "producer"
        receipt = json.loads((producer / "receipt.json").read_bytes())
        self.assertEqual(receipt["version"], "1+2")
        self.assertEqual(receipt["status"], "completed")
        self.assertIs(receipt["verification"]["ok"], True)
        self.assertEqual(receipt["verification"]["unit_price_usd"], price if "." in price else int(price))
        self.assertEqual(len(list((producer / "workbench").iterdir())), 5)
        authority = self.private / "authority"
        return tuple(json.loads((authority / name).read_bytes()) for name in ("decision.json", "delivery.json"))

    def test_2571_rejected_by_margin_only(self):
        decision, delivery = self.cli("25.71", 1800, 1)
        self.assertEqual(decision["verdict"], "REJECT")
        self.assertEqual([c["id"] for c in decision["checks"] if c["status"] != "PASS"], ["gross-margin"])
        self.assertFalse(delivery["delivered"])
        self.assertFalse(self.destination.exists())

    def test_2572_accepted_and_read_back(self):
        decision, delivery = self.cli("25.72", 1800, 0)
        self.assertEqual(decision["verdict"], "ACCEPT")
        self.assertEqual([c["status"] for c in decision["checks"]], ["PASS"] * 3)
        self.assertTrue(delivery["delivered"])
        original = self.private / "producer/workbench"
        expected = {name: (original / name).read_bytes() for name in ("sales.xlsx", "offer-revised.pdf")}
        self.assertEqual({p.name: p.read_bytes() for p in self.destination.iterdir()}, expected)
        self.assertEqual(delivery["receiver_sha256"], {k: sha256(v).hexdigest() for k, v in expected.items()})

    def test_integer_receipt(self):
        decision, delivery = self.cli("21", 1470, 0)
        self.assertEqual(decision["verdict"], "ACCEPT")
        self.assertTrue(delivery["delivered"])

    def test_invalid_prices(self):
        for token in ("25.7", "25.711", "25,72", "2e1", "NaN", "-25.72", "3.99", "1000004.01"):
            with self.subTest(token=token):
                self.cli(token, 1800, 2)

    def test_stale_and_one_use(self):
        archive = load_glassbox(FIXTURES)
        sources = make_sources(cost_cents=1800, price_cents=2572, extra_sources=archive)
        host = Host(make_contract(sources, task="boundary"), verifiers(),
                    source_reader=sources.copy, staging_root=self.root)
        files, _ = build_workbench(FIXTURES, self.private, price_usd="25.72")
        self.assertEqual(host.verify(files, run_id="first")["verdict"], "ACCEPT")
        sources.update(make_sources(cost_cents=1801, price_cents=2572))
        stale = host.deliver(files, self.destination, run_id="first")
        self.assertEqual(stale["verdict"], "STALE")
        self.assertFalse(stale["delivered"])
        self.assertFalse(self.destination.exists())
        sources.update(make_sources(cost_cents=1800, price_cents=2572))
        self.assertEqual(host.verify(files, run_id="fresh")["verdict"], "ACCEPT")
        self.assertTrue(host.deliver(files, self.destination, run_id="fresh")["delivered"])
        self.assertEqual({p.name: p.read_bytes() for p in self.destination.iterdir()}, files)
        second = self.root / "second"
        retry = host.deliver(files, second, run_id="fresh")
        self.assertEqual(retry["verdict"], "BLOCKED")
        self.assertFalse(retry["delivered"])
        self.assertFalse(second.exists())
        self.assertEqual(load_glassbox(FIXTURES), archive)


if __name__ == "__main__":
    unittest.main()

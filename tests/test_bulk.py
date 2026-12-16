"""End-to-end checks against the independent large quote generator."""
from copy import deepcopy
import io
from zipfile import ZipFile, ZipInfo
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from genesis_guardian import bulk
from genesis_guardian.host import Host
from examples.bulk_fixture import files, sources

PDF = Path("/usr/bin/pdftotext")


def products(first, last):
    return [f"SKU{i:04d}" for i in range(first, last + 1)]


def host_for(data):
    return Host(bulk.make_contract(data, task="bulk-test"), bulk.verifiers(),
                source_reader=lambda: data)


class CatalogTests(unittest.TestCase):
    def test_reject_ambiguous_or_incomplete_approval(self):
        original = json.loads(sources()["catalog.json"])
        for change in (
            lambda x: x["rows"].pop(),
            lambda x: x["rows"][0].update(sku=x["rows"][1]["sku"]),
            lambda x: x["rows"][0].update(quantity=True),
            lambda x: x["rows"][0].pop("cost"),
            lambda x: x["rows"][0].update(price=21.0),
            lambda x: x.update(tax="unknown"),
            lambda x: x.update(margin_bps=-1),
        ):
            data = deepcopy(original)
            change(data)
            with self.assertRaises(ValueError):
                host_for({"catalog.json": json.dumps(data).encode()})


@unittest.skipUnless(PDF.is_file(), "bulk acceptance requires Poppler pdftotext")
class BulkTests(unittest.TestCase):
    def setUp(self):
        self.data = sources()
        self.host = host_for(self.data)

    def test_full_scope(self):
        for case in ("valid", "reordered"):
            report = self.host.verify(files(case), run_id=case)
            self.assertEqual(report["verdict"], "ACCEPT", report["card"])
            self.assertEqual(len(report["checks"]), 3)
            for check in report["checks"]:
                self.assertEqual(check["observed"]["rows"], 1000)
                self.assertEqual(check["observed"]["issues"], [])

    def test_exact_failures(self):
        for case, affected, field in (
            ("margin-first", ["SKU0001"], "margin_bps"),
            ("margin-middle", ["SKU0500"], "margin_bps"),
            ("margin-last", ["SKU1000"], "margin_bps"),
            ("margin-many", products(101, 147), "margin_bps"),
            ("price-swap", products(1, 2), "price"),
            ("shipping-change", ["SKU0500"], "shipping"),
            ("duplicate-replaces-missing", ["SKU0001", "SKU0500"], "occurrences"),
            ("extra-product", ["SKU1001"], "occurrences"),
            ("missing-pdf-page", products(481, 520), "occurrences"),
            ("bad-version", [], "version"),
            ("bad-formula", ["SKU0500"], "formula"),
            ("stale-formula-cache", ["SKU0500"], "cache"),
            ("wrong-total", [], "total"),
        ):
            with self.subTest(case=case):
                report = self.host.verify(files(case), run_id=case)
                self.assertEqual(report["verdict"], "REJECT", report["card"])
                observations = [c["observed"] for c in report["checks"]]
                actual = sorted({s for o in observations for s in o["affected"]})
                self.assertEqual(actual, affected)
                self.assertIn(field, {i["field"] for o in observations for i in o["issues"]})
                if field == "margin_bps":
                    for o in observations:
                        if o["affected"]:
                            self.assertEqual(sorted(i["sku"] for i in o["issues"]
                                                    if i["field"] == field), affected)
                self.assertIn("REJECT", report["card"])

    def test_bad_inputs_never_pass(self):
        for name in ("quote.pdf", "quote.xlsx"):
            report = self.host.verify({**files(), name: b"unsupported"}, run_id="broken")
            self.assertEqual(report["verdict"], "INCONCLUSIVE")

    def test_cache_only_repair_and_delivery(self):
        valid = files()
        for case, replacement, verdict in (
            ("stale-formula-cache", valid, "ACCEPT"),
            ("stale-formula-cache", {**valid, "quote.xlsx": files("shipping-change")["quote.xlsx"]}, "REJECT"),
            ("margin-middle", valid, "REJECT"),
        ):
            attempts = []
            def repair(old, report):
                attempts.append(report["binding"])
                return replacement

            result, final = self.host.verify_with_repair(
                files(case), run_id="batch", repair=repair, allowed={"bulk-cache"},
                protected={"quote.pdf"})
            self.assertEqual(result["verdict"], verdict, result["card"])
            self.assertEqual(len(attempts), int(case == "stale-formula-cache"))
            self.assertNotIn(result["binding"], attempts)
            with TemporaryDirectory() as folder:
                target = Path(folder) / "buyer"
                status = self.host.deliver(final, target, run_id=result["run_id"])
                self.assertEqual(status["delivered"], verdict == "ACCEPT")
                if status["delivered"]:
                    self.assertEqual({p.name: p.read_bytes() for p in target.iterdir()}, valid)
                else:
                    self.assertFalse(target.exists())

    def test_pdf_only_currency_and_quantity(self):
        artifacts = files()
        raw = artifacts["quote.pdf"]
        item = next(line for line in raw.splitlines() if b"SKU0001" in line)
        altered = item.replace(b"USD", b"EUR").replace(b" 1 ", b" 2 ")
        artifacts["quote.pdf"] = raw.replace(item, altered)
        result = self.host.verify(artifacts, run_id="pdf-quantity")
        self.assertEqual(result["verdict"], "REJECT")
        failed, = [c for c in result["checks"] if c["status"] == "FAIL"]
        self.assertEqual(failed["id"], "bulk-pdf")
        self.assertEqual(failed["observed"]["affected"], ["SKU0001"])
        self.assertEqual({i["field"] for i in failed["observed"]["issues"]},
                         {"currency", "quantity", "amount", "sum"})
        self.assertIn("SKU0001", result["card"])

    def test_cost_margin_and_stale_approval(self):
        artifacts = files()
        self.assertEqual(self.host.verify(artifacts, run_id="a")["verdict"], "ACCEPT")
        data = json.loads(self.data["catalog.json"])
        data["rows"][999]["cost"] = 1471
        self.data["catalog.json"] = json.dumps(data).encode()
        with TemporaryDirectory() as folder:
            destination = Path(folder) / "buyer"
            self.assertEqual(self.host.deliver(artifacts, destination, run_id="a")["verdict"],
                             "STALE")
            self.assertFalse(destination.exists())
        result = host_for(self.data).verify(artifacts, run_id="b")
        self.assertEqual(result["verdict"], "REJECT")
        for check in result["checks"]:
            if check["id"] != "bulk-cache":
                issue, = check["observed"]["issues"]
                self.assertEqual((issue["sku"], issue["field"]), ("SKU1000", "margin_bps"))

    def test_missing_reader_blocks_valid_pair(self):
        from unittest.mock import patch
        with patch.object(bulk, "_PDF_TOOL", "/nonexistent/guardian/pdftotext"):
            result = self.host.verify(files(), run_id="no-reader")
        self.assertEqual(result["verdict"], "BLOCKED")

    def test_source_change_during_correction_cannot_pass(self):
        def change_source(original, report):
            self.data["catalog.json"] += b" "
            return files()

        result, _ = self.host.verify_with_repair(
            files("stale-formula-cache"), run_id="change", allowed={"bulk-cache"},
            repair=change_source, protected={"quote.pdf"})
        self.assertEqual(result["verdict"], "STALE")

    def test_closed_container_before_delivery(self):
        original = files()
        xlsx = original["quote.xlsx"]
        pdf = original["quote.pdf"]
        note = b"synthetic internal costs"
        types = "[Content_Types].xml"

        def repack(case):
            out = io.BytesIO()
            with ZipFile(io.BytesIO(xlsx)) as src, ZipFile(out, "w") as dst:
                for name in src.namelist():
                    part = ZipInfo(name)
                    content = src.read(name)
                    if name == types:
                        if case == "override":
                            content = content.replace(b"Override PartName=", b"Override Extension=")
                        if case == "entry-note":
                            part.comment = note
                        if case == "xml-attribute":
                            content = content.replace(b"<Types ", b'<Types internal="costs" ')
                    dst.writestr(part, content)
                if case == "archive-note":
                    dst.comment = note
                if case == "extra":
                    dst.writestr("costs.json", note)
            return out.getvalue()

        cases = {case: {"quote.xlsx": repack(case)}
                 for case in ("override", "archive-note", "entry-note", "xml-attribute", "extra")}
        cases.update({
            "zip-prefix": {"quote.xlsx": note + xlsx},
            "zip-suffix": {"quote.xlsx": xlsx + note},
            "pdf-appendix": {"quote.pdf": pdf + note},
            "pdf-appended-eof": {"quote.pdf": pdf + note + b"\n%%EOF\n"},
            "pdf-comment": {"quote.pdf": pdf.replace(b"%%EOF", b"%" + note + b"\n%%EOF")},
        })
        with TemporaryDirectory() as folder:
            for case, update in cases.items():
                with self.subTest(case=case):
                    target = Path(folder) / case
                    candidate = original | update
                    report = self.host.verify(candidate, run_id=case)
                    delivered = self.host.deliver(candidate, target, run_id=case)
                    self.assertFalse(delivered["delivered"])
                    self.assertFalse(target.exists())
                    self.assertEqual(report["verdict"], "INCONCLUSIVE")

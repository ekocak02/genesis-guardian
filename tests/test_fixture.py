"""Check the independent bulk fixture's inputs, file contents and example flow."""

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from examples.bulk import run_case
from examples.bulk_fixture import CASES, files, repair_cached_total, sources


_NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_PDFTOTEXT = Path("/usr/bin/pdftotext")


def _sheet(payload):
    with ZipFile(io.BytesIO(payload)) as archive:
        if archive.testzip() is not None:
            raise AssertionError("Bad ZIP checksum")
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rows = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    if workbook.find("x:sheets/x:sheet", _NS).get("name") != "Quote":
        raise AssertionError("Missing Quote sheet")
    return [
        [(
            cell.attrib["r"],
            cell.findtext("x:is/x:t", default=None, namespaces=_NS),
            cell.findtext("x:f", default=None, namespaces=_NS),
            cell.findtext("x:v", default=None, namespaces=_NS),
        ) for cell in row]
        for row in rows.findall("x:sheetData/x:row", _NS)
    ]


def _pages(payload):
    extracted = subprocess.run(
        [str(_PDFTOTEXT), "-raw", "-", "-"], input=payload,
        capture_output=True, check=True, timeout=10,
    )
    if extracted.stderr or not extracted.stdout.endswith(b"\f"):
        raise AssertionError(f"Incomplete PDF extraction: {extracted.stderr}")
    return [page.splitlines() for page in extracted.stdout.decode("utf-8").split("\f")[:-1]]


class FixtureTest(unittest.TestCase):
    def test_approved_manifest_and_recipient_workbook(self):
        manifest = json.loads(sources()["catalog.json"])
        self.assertEqual((manifest["version"], manifest["tax"], manifest["margin_bps"]), ("V1", "excluded", 3000))
        self.assertEqual([row["sku"] for row in manifest["rows"]], [f"SKU{n:04}" for n in range(1, 1001)])
        self.assertEqual((manifest["rows"][0]["price"], manifest["rows"][0]["cost"]), (2100, 1470))
        workbook = _sheet(files()["quote.xlsx"])
        self.assertEqual(workbook[0], [("A1", "V1", None, None)])
        self.assertEqual([cell[1] for cell in workbook[1]], ["SKU", "Currency", "Price", "Quantity", "Shipping", "Total"])
        self.assertEqual([row[0][1] for row in workbook[2:-1]], [row["sku"] for row in manifest["rows"]])
        self.assertEqual(workbook[2][-1], ("F3", None, "C3*D3+E3", "2200"))
        self.assertEqual(workbook[501][-1], ("F502", None, "C502*D502+E502", "10624"))
        self.assertEqual(workbook[-1][-1], ("F1003", None, "SUM(F3:F1002)", "10601510"))

    def test_corpus_bytes_and_mutations(self):
        expected_rows = {
            "margin-first": (0,),
            "margin-middle": (499,),
            "margin-last": (999,),
            "price-swap": (0, 1),
            "margin-many": tuple(range(100, 147)),
            "duplicate-replaces-missing": (499,),
            "shipping-change": (499,),
            "stale-formula-cache": (499,),
            "bad-formula": (499,),
            "bad-version": (),
            "wrong-total": (),
            "missing-pdf-page": (),
        }
        original = sources()
        base = files()
        self.assertEqual(files(), base)
        self.assertEqual(set(base), {"quote.xlsx", "quote.pdf"})
        self.assertEqual(set(CASES), expected_rows.keys() | {"valid", "reordered", "extra-product"})
        baseline = _sheet(base["quote.xlsx"])
        for case, row_numbers in expected_rows.items():
            with self.subTest(case=case):
                sheet = _sheet(files(case)["quote.xlsx"])
                self.assertEqual(len(sheet), len(baseline))
                self.assertEqual(tuple(
                    index for index, (old, new) in enumerate(zip(baseline[2:-1], sheet[2:-1]))
                    if old != new
                ), row_numbers)
        swapped = _sheet(files("price-swap")["quote.xlsx"])
        self.assertEqual((swapped[2][2][-1], swapped[3][2][-1]), ("2110", "2100"))
        self.assertEqual(swapped[-1], baseline[-1])
        extra = _sheet(files("extra-product")["quote.xlsx"])
        self.assertEqual(len(extra), len(baseline) + 1)
        self.assertEqual(extra[-2][0][1], "SKU1001")
        duplicate = _sheet(files("duplicate-replaces-missing")["quote.xlsx"])
        self.assertEqual(duplicate[501][0][1], "SKU0001")
        reordered = _sheet(files("reordered")["quote.xlsx"])
        self.assertEqual([row[0][1] for row in reordered[2:-1]], [row[0][1] for row in baseline[2:-1]][::-1])
        self.assertEqual(sources(), original)

    def test_cache_repair_changes_one_cell_and_preserves_other_members(self):
        original = files("stale-formula-cache")
        repaired = repair_cached_total(original["quote.xlsx"], "SKU0500")
        self.assertEqual(repaired, files()["quote.xlsx"])
        self.assertEqual(original["quote.pdf"], files()["quote.pdf"])
        with self.assertRaisesRegex(ValueError, "product total formula"):
            repair_cached_total(files("bad-formula")["quote.xlsx"], "SKU0500")

    @unittest.skipUnless(_PDFTOTEXT.is_file(), "Poppler PDF reader is required")
    def test_pdf_pages_and_line_values(self):
        pages = _pages(files()["quote.pdf"])
        self.assertEqual(len(pages), 25)
        self.assertEqual([page[0] for page in pages], [f"V1 PAGE {n} OF 25" for n in range(1, 26)])
        self.assertEqual([len(page) for page in pages], [42] * 24 + [43])
        entries = [line.split() for page in pages for line in page[2:] if line.startswith("SKU")]
        self.assertEqual([entry[0] for entry in entries], [f"SKU{n:04}" for n in range(1, 1001)])
        self.assertEqual(entries[499], ["SKU0500", "USD", "2100", "5", "124", "10624"])
        self.assertEqual(pages[-1][-1], "TOTAL 10601510")
        missing = _pages(files("missing-pdf-page")["quote.pdf"])
        self.assertEqual(missing, pages[:12] + pages[13:])
        self.assertEqual(_pages(files("reordered")["quote.pdf"])[0][2].split()[0], "SKU0501")
        self.assertEqual(_pages(files("wrong-total")["quote.pdf"])[-1][-1], "TOTAL 10601511")

    @unittest.skipUnless(_PDFTOTEXT.is_file() and sys.platform == "linux", "Linux and Poppler are required")
    def test_example_delivery_and_scoped_repair(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "recipient"
            rejected = run_case("stale-formula-cache", destination=destination)
            self.assertEqual(rejected["report"]["verdict"], "REJECT")
            self.assertFalse(rejected["delivery"]["delivered"])
            self.assertFalse(destination.exists())

            repaired = run_case("stale-formula-cache", repair=True, destination=destination)
            self.assertEqual(repaired["report"]["verdict"], "ACCEPT")
            self.assertEqual(repaired["report"]["run_id"], "bulk-stale-formula-cache-repair")
            self.assertTrue(repaired["delivery"]["delivered"])
            self.assertEqual({path.name: path.read_bytes() for path in destination.iterdir()}, files())

            rejected = run_case("bad-formula", repair=True, destination=Path(folder) / "other")
            self.assertEqual(rejected["report"]["verdict"], "REJECT")
            self.assertEqual(rejected["report"]["run_id"], "bulk-bad-formula")
            self.assertFalse(rejected["delivery"]["delivered"])
            self.assertFalse((Path(folder) / "other").exists())


if __name__ == "__main__":
    unittest.main()

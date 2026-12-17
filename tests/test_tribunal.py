from base64 import b64decode
import io
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from genesis_guardian.host import Host
from genesis_guardian.tribunal import OUTPUTS, make_contract, make_sources, verifiers


# A fresh synthetic WORKBENCH package from the archived Glassbox inputs.
# The fixture keeps the Reader tests runnable in the standalone source distribution.
_BOOK = b64decode(
    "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"
)


def _dollars(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def _book(*, price=2100, quantity=100, currency="USD", formula="D42*E42", cached_total=None):
    output = io.BytesIO()
    with ZipFile(io.BytesIO(_BOOK)) as fixture:
        parts = {name: fixture.read(name) for name in fixture.namelist()}
    name = "xl/worksheets/sheet1.xml"
    total = price * quantity
    values = {b"C42": _dollars(price - 400), b"D42": str(quantity), b"E42": _dollars(price),
              b"F42": _dollars(total if cached_total is None else cached_total)}
    for cell, value in values.items():
        expression = rb'(<c r="' + cell + rb'"[^>]*>(?:<f>[^<]+</f>)?<v>)[0-9]+(</v></c>)'
        parts[name] = re.sub(expression, lambda m: m[1] + value.encode() + m[2], parts[name])
    parts[name] = parts[name].replace(b"<f>D42*E42</f>", f"<f>{formula}</f>".encode())
    name = "xl/styles.xml"
    parts[name] = parts[name].replace(b"&quot;USD&quot;", f"&quot;{currency}&quot;".encode())
    name = "xl/worksheets/sheet2.xml"
    parts[name] = parts[name].replace(b"Sales!F42</f><v>2100", f"Sales!F42</f><v>{_dollars(total)}".encode())
    name = "xl/charts/chart1.xml"
    parts[name] = parts[name].replace(b'idx="0"><c:v>21', f'idx="0"><c:v>{_dollars(price)}'.encode())
    with ZipFile(output, "w") as archive:
        for name, value in sorted(parts.items()):
            entry = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, value, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def _pdf(*, price=2100, quantity=100, currency="USD"):
    lines = ("Revised Offer", f"Unit price: {_dollars(price)} {currency}",
             f"Quantity: {quantity}", f"Total: {_dollars(price * quantity)} {currency}")
    stream = b"\n".join(
        f"BT /F1 {size} Tf 0 g 1 0 0 1 72 {height} Tm ({line}) Tj ET".encode()
        for line, size, height in zip(lines, (22, 14, 14, 14), (721, 670, 635, 600))
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    body = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body += str(index).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    entries = b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return (body + b"xref\n0 6\n0000000000 65535 f \n" + entries
            + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(len(body)).encode() + b"\n%%EOF\n")


class TribunalTests(unittest.TestCase):
    def observe(self, check, *, sources=None, files=None):
        if sources is None:
            sources = make_sources()
        if files is None:
            files = {"sales.xlsx": _book(), "offer-revised.pdf": _pdf()}
        contract = make_contract(sources, task="tri-tests")
        requirement = next(row for row in contract["requirements"] if row["id"] == check)
        verifier = verifiers()[(requirement["verifier"], requirement["version"])]
        evidence = verifier(requirement, files, sources, "test-run")
        self.assertEqual(set(evidence), {"status", "observed", "location", "reason", "limitations"})
        return evidence

    def test_recipient_allowlist_and_source_immutability(self):
        sources = make_sources(extra_sources={"source-original.xlsx": b"pinned"})
        contract = make_contract(sources, task="tri-tests")
        self.assertEqual(tuple(contract["outputs"]), OUTPUTS)
        self.assertEqual(set(contract["sources"]), {"approval.json", "costs.json", "source-original.xlsx"})
        self.assertTrue(all(row["required"] for row in contract["requirements"]))

    def test_workbook_recomputes_price_and_total(self):
        check = self.observe("sales-workbook")
        self.assertEqual(check["status"], "PASS")
        self.assertEqual(check["observed"]["price_cents"], 2100)
        self.assertEqual(check["observed"]["total_cents"], 210000)
        for changes, violation in (({"price": 2200}, "price_cents"),
                                   ({"quantity": 101}, "quantity"),
                                   ({"currency": "EUR"}, "currency"),
                                   ({"formula": "D42*E43"}, "F42.formula"),
                                   ({"cached_total": 200000}, "F42.cache")):
            with self.subTest(changes=changes):
                files = {"sales.xlsx": _book(**changes)}
                check = self.observe("sales-workbook", files=files)
                self.assertEqual(check["status"], "FAIL")
                self.assertIn(violation, check["observed"]["violations"])

    @unittest.skipUnless(Path("/usr/bin/pdftotext").is_file(), "Poppler is unavailable")
    def test_pdf_matches_authorized_quote_independently(self):
        check = self.observe("offer-pdf", files={"offer-revised.pdf": _pdf()})
        self.assertEqual(check["status"], "PASS")
        self.assertEqual(check["observed"]["price_cents"], 2100)
        for changes, violation in (({"price": 2200}, "price_cents"), ({"currency": "EUR"}, "currency"),
                                   ({"quantity": 99}, "quantity")):
            with self.subTest(changes=changes):
                check = self.observe("offer-pdf", files={"offer-revised.pdf": _pdf(**changes)})
                self.assertEqual(check["status"], "FAIL")
                self.assertIn(violation, check["observed"]["violations"])

    def test_template_reason_distinguishes_unchanged_and_wrong_terms(self):
        for price in (2100, 2200):
            with self.subTest(price=price):
                # Move the heading one point without changing any extracted text.
                pdf = _pdf(price=price).replace(b"72 721 Tm", b"72 720 Tm")
                check = self.observe("offer-pdf", files={"offer-revised.pdf": pdf})
                self.assertEqual(check["status"], "FAIL")
                self.assertIn("offer-pdf.template", check["observed"]["violations"])
                self.assertIn("template", check["reason"])
                self.assertEqual("price_cents" in check["observed"]["violations"], price != 2100)
                self.assertEqual("price_cents" in check["reason"], price != 2100)

    def test_missing_pdf_reader_is_an_error(self):
        with patch("genesis_guardian.tribunal._PDFTOTEXT", "/nonexistent/guardian/pdftotext"):
            result = self.observe("offer-pdf")
        self.assertEqual(result["status"], "ERROR")

    def test_margin_uses_unrounded_sale_price_denominator(self):
        for cents, status, lhs, rhs in ((1470, "PASS", 63000, 63000),
                                        (1471, "FAIL", 62900, 63000),
                                        (1500, "FAIL", 60000, 63000)):
            with self.subTest(cents=cents):
                check = self.observe("gross-margin", sources=make_sources(cost_cents=cents))
                self.assertEqual(check["status"], status)
                self.assertEqual(check["observed"]["scaled_profit"], lhs)
                self.assertEqual(check["observed"]["scaled_threshold"], rhs)
                self.assertEqual(check["observed"]["cost_version"], "1")
                self.assertEqual(check["observed"]["sku"], "GLASSBOX-001")

    @unittest.skipUnless(Path("/usr/bin/pdftotext").is_file(), "Poppler is unavailable")
    def test_rejection_card_shows_observed_margin_and_minimum(self):
        for cents, percentage in ((1500, "28.57%"), (1471, "29.95%")):
            with self.subTest(cents=cents):
                sources = make_sources(cost_cents=cents)
                contract = make_contract(sources, task="margin-card")
                host = Host(contract, verifiers(), source_reader=lambda: sources.copy())
                report = host.verify({"sales.xlsx": _book(), "offer-revised.pdf": _pdf()}, run_id="card")
                self.assertEqual(report["verdict"], "REJECT")
                self.assertIn(f"Gross margin {percentage} (minimum 30%)", report["card"])
                self.assertNotIn("Gross margin 30.00%", report["card"])

        near = make_sources(price_cents=100000, cost_cents=70001)
        result = self.observe("gross-margin", sources=near)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("Gross margin <30.00% (minimum 30%)", result["reason"])

    def test_missing_or_conflicting_cost_never_passes(self):
        cases = ((None, "UNKNOWN"), ("wrong SKU", "UNKNOWN"), ("old version", "STALE"),
                 ("second cost", "CONFLICT"), ("currency", "FAIL"), ("unit", "FAIL"),
                 ("tax basis", "FAIL"), ("negative", "FAIL"))
        for case, expected in cases:
            with self.subTest(case=case):
                sources = make_sources(cost_cents=1470 if case else None)
                rows = json.loads(sources["costs.json"])
                if case == "wrong SKU":
                    rows[0]["sku"] = "ANOTHER-001"
                elif case == "old version":
                    rows[0]["version"] = "0"
                elif case == "second cost":
                    rows.append(rows[0] | {"cost_cents": 1500})
                elif case == "currency":
                    rows[0]["currency"] = "EUR"
                elif case == "unit":
                    rows[0]["unit"] = "carton"
                elif case == "tax basis":
                    rows[0]["tax_basis"] = "tax-inclusive"
                elif case == "negative":
                    rows[0]["cost_cents"] = -1
                sources["costs.json"] = json.dumps(rows).encode()
                self.assertEqual(self.observe("gross-margin", sources=sources)["status"], expected)

    def test_unmapped_product_and_locations_never_pass(self):
        for field in ("sku", "sales_location", "offer_location", "cost_version"):
            with self.subTest(field=field):
                sources = make_sources()
                approval = json.loads(sources["approval.json"])
                approval[field] = None
                sources["approval.json"] = json.dumps(approval).encode()
                result = self.observe("gross-margin", sources=sources)
                self.assertEqual(result["status"], "UNKNOWN")
                self.assertIn(field, result["observed"]["violations"])

    @unittest.skipUnless(Path("/usr/bin/pdftotext").is_file(), "Poppler is unavailable")
    def test_modified_contract_expectations_cannot_open_delivery(self):
        for check_id, key, value in (("sales-workbook", "base_cents", 9900),
                                     ("offer-pdf", "currency", "EUR"),
                                     ("gross-margin", "minimum_margin_percent", 20)):
            with self.subTest(check=check_id), TemporaryDirectory() as tmp:
                sources = make_sources(cost_cents=1500 if check_id == "gross-margin" else 1470)
                contract = make_contract(sources, task="modified-contract")
                rule = next(row for row in contract["requirements"] if row["id"] == check_id)
                rule["expected"][key] = value
                host = Host(contract, verifiers(), source_reader=lambda: sources.copy())
                files = {"sales.xlsx": _book(), "offer-revised.pdf": _pdf()}
                report = host.verify(files, run_id="modified")
                check = next(row for row in report["checks"] if row["id"] == check_id)
                self.assertEqual(check["status"], "FAIL")
                self.assertIn("contract.expected", check["observed"]["violations"])
                self.assertFalse(host.deliver(files, Path(tmp) / "recipient", run_id="modified")["delivered"])

    @unittest.skipUnless(Path("/usr/bin/pdftotext").is_file(), "Poppler is unavailable")
    def test_delivery_blocks_unclosed_recipient_documents(self):
        for case in ("incomplete-package", "cost-member", "zip-comment", "pdf-tail"):
            with self.subTest(case=case), TemporaryDirectory() as tmp:
                sources = make_sources()
                contract = make_contract(sources, task=case)
                host = Host(contract, verifiers(), source_reader=lambda: sources.copy())
                workbook, pdf = _book(), _pdf()
                if case == "incomplete-package":
                    reduced = io.BytesIO()
                    with ZipFile(io.BytesIO(workbook)) as original, ZipFile(reduced, "w") as output:
                        for name in original.namelist():
                            if name not in ("[Content_Types].xml", "_rels/.rels"):
                                output.writestr(name, original.read(name))
                    workbook = reduced.getvalue()
                elif case == "pdf-tail":
                    pdf += b"private synthetic cost 1470"
                else:
                    modified = io.BytesIO(workbook)
                    with ZipFile(modified, "a") as archive:
                        if case == "cost-member":
                            archive.writestr("costs.json", sources["costs.json"])
                        else:
                            archive.comment = b"private synthetic cost 1470"
                    workbook = modified.getvalue()
                files = {"sales.xlsx": workbook, "offer-revised.pdf": pdf}
                target = Path(tmp) / "recipient"
                report = host.verify(files, run_id=case)
                self.assertNotEqual(report["verdict"], "ACCEPT")
                self.assertFalse(host.deliver(files, target, run_id=case)["delivered"])
                self.assertFalse(target.exists())

    def test_approval_rejects_extra_or_duplicate_fields(self):
        sources = make_sources()
        for injected in (b'"approved_by_producer":true,', b'"price_cents":2200,'):
            invalid = sources | {"approval.json": b"{" + injected + sources["approval.json"][1:]}
            with self.subTest(injected=injected), self.assertRaises(ValueError):
                make_contract(invalid, task="tri-tests")


if __name__ == "__main__":
    unittest.main()

"""Independent verifier for the 1,000-line fixed-format quote pilot."""
from collections import Counter
from dataclasses import dataclass, field
import io
import json
import re
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib

from .core import sha

_HEADER = ["SKU", "Currency", "Price", "Quantity", "Shipping", "Total"]
_FIELDS = ("currency", "price", "quantity", "shipping")
_RULES = {
    "bulk-xlsx": "Quote sheet, all approved lines, formulas and grand total",
    "bulk-cache": "Each line formula cache equals its recomputed value",
    "bulk-pdf": "Every page, all approved lines and grand total",
}
_PDF_TOOL = "/usr/bin/pdftotext"
_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CONTENT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_PARTS = {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml",
          "xl/_rels/workbook.xml.rels", "xl/worksheets/sheet1.xml"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate catalog key")
    return result


def _catalog(sources):
    _require(set(sources) == {"catalog.json"}, "expected one approved catalog")
    data = json.loads(sources["catalog.json"].decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(data, dict) and set(data) == {"version", "tax", "margin_bps", "rows"}
             and isinstance(data["version"], str) and re.fullmatch(r"V[0-9]+", data["version"])
             and data["tax"] == "excluded" and type(data["margin_bps"]) is int
             and 0 <= data["margin_bps"] <= 10000 and isinstance(data["rows"], list)
             and len(data["rows"]) == 1000, "unsupported catalog or terms")
    approved = {}
    for row in data["rows"]:
        _require(isinstance(row, dict) and set(row) == {"sku", "cost", *_FIELDS}
                 and isinstance(row["sku"], str) and re.fullmatch(r"SKU[0-9]{4}", row["sku"])
                 and row["sku"] not in approved and row["currency"] == "USD",
                 "incomplete, duplicate or unsupported approved SKU")
        for key in ("price", "quantity", "shipping", "cost"):
            minimum = int(key in ("price", "quantity"))
            _require(type(row[key]) is int and minimum <= row[key] <= 999999,
                     f"invalid approved {key}")
        approved[row["sku"]] = row
    return data["version"], data["margin_bps"], approved


def make_contract(sources, *, task):
    """Pin the authority's approved synthetic inputs before output generation."""
    return _contract(task, sources, _catalog(sources))


def _contract(task, sources, terms):
    version, margin, rows = terms
    manifest = {"catalog.json": sha(sources["catalog.json"])}
    return {
        "task": task, "version": 1, "authority": "Approved synthetic quote catalog",
        "date": "2026-12-16", "sources": manifest, "outputs": ["quote.xlsx", "quote.pdf"],
        "requirements": [
            {"id": key, "required": True, "severity": "critical", "verifier": key,
             "version": "1", "expected": {"scope": scope, "version": version,
             "rows": len(rows), "tax": "excluded", "margin_bps": margin,
             "catalog": manifest["catalog.json"]}}
            for key, scope in _RULES.items()
        ],
    }


@dataclass
class _Quote:
    rows: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    total: int | None = None

    def check(self, sku, location, key, expected, actual):
        if expected != actual:
            self.issues.append({"sku": sku, "location": location, "field": key,
                                "expected": expected, "actual": actual})

    def add(self, values, location, *, cache=False):
        sku, currency, price, quantity, shipping, amount = values
        _require(re.fullmatch(r"SKU[0-9]{4}", sku) and re.fullmatch("[A-Z]{3}", currency),
                 f"unsupported item at {location}")
        price, quantity, shipping, amount = map(_integer, (price, quantity, shipping, amount))
        self.rows.append((sku, location, currency, price, quantity, shipping))
        self.check(sku, location, "cache" if cache else "amount",
                   price * quantity + shipping, amount)

    def reconcile(self, approved, margin):
        counts = Counter(row[0] for row in self.rows)
        for sku in sorted(approved.keys() - counts.keys()):
            self.check(sku, "document", "occurrences", 1, 0)
        calculated = 0
        for sku, location, currency, price, quantity, shipping in self.rows:
            calculated += price * quantity + shipping
            self.check(sku, location, "occurrences", int(sku in approved), counts[sku])
            if sku not in approved:
                continue
            item = approved[sku]
            for key, actual in zip(_FIELDS, (currency, price, quantity, shipping)):
                self.check(sku, location, key, item[key], actual)
            # Cross multiply in cents. Never round a borderline margin to a pass.
            profit = price - item["cost"]
            if price <= 0 or profit * 10000 < margin * price:
                self.check(sku, location, "margin_bps", f">= {margin}",
                           {"numerator": profit * 10000, "denominator": price})
        expected = sum(r["price"] * r["quantity"] + r["shipping"] for r in approved.values())
        self.check(None, "TOTAL", "total", expected, self.total)
        self.check(None, "TOTAL", "sum", calculated, self.total)


def _integer(value):
    _require(re.fullmatch(r"-?(?:0|[1-9][0-9]{0,14})", value), "expected integer cents or units")
    return int(value)


def _pdf_envelope(raw):
    """Allow one uncompressed text-only revision of the pilot document."""
    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    _require(raw.startswith(header) and len(raw) <= 2_000_000, "unsupported PDF")
    body, separator, tail = raw[len(header):].partition(b"\nxref\n")
    _require(separator and b"%" not in body and re.fullmatch(
        rb"0 [0-9]+\n0000000000 65535 f \n(?:[0-9]{10} 00000 n \n)+"
        rb"trailer\n<< /Size [0-9]+ /Root 1 0 R >>\nstartxref\n[0-9]+\n%%EOF\n",
        tail), "unexpected PDF revision, comment or appendix")
    # In this template every object is structural or a page's text stream.
    objects = body.split(b"\nendobj\n")
    _require(objects[-1].endswith(b"\nendobj"), "incomplete PDF objects")
    objects[-1] = objects[-1].removesuffix(b"\nendobj")
    _require(len(objects) >= 5 and len(objects) % 2 == 1, "unexpected PDF object count")
    shapes = [
        rb"<< /Type /Catalog /Pages 2 0 R >>",
        rb"<< /Type /Pages /Count [0-9]+ /Kids \[[0-9 R]+\] >>",
        rb"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        rb"<< /Type /Page /Parent 2 0 R /MediaBox \[0 0 612 792\] "
        rb"/Resources << /Font << /F1 3 0 R >> >> /Contents [0-9]+ 0 R >>",
        rb"<< /Length [0-9]+ >>\nstream\nBT\n/F1 11 Tf\n14 TL\n42 748 Td\n"
        rb"(?:\([A-Za-z0-9 -]+\) Tj\nT\*\n)+ET\nendstream",
    ]
    pages = (len(objects) - 3) // 2
    kids = b" ".join(f"{n} 0 R".encode() for n in range(4, len(objects), 2))
    _require(objects[1].endswith(f"/Count {pages} /Kids [".encode() + kids + b"] >>"),
             "unreferenced PDF page")
    for index, obj in enumerate(objects):
        kind = index if index < 3 else 3 + (index - 3) % 2
        number, _, payload = obj.partition(b" 0 obj\n")
        _require(number == str(index + 1).encode() and re.fullmatch(shapes[kind], payload),
                 "unsupported PDF object or attachment")
        if kind == 3:
            _require(payload.endswith(f"/Contents {index + 2} 0 R >>".encode()),
                     "unexpected PDF stream reference")
        elif kind == 4:
            length, _, stream = payload.partition(b"\nstream\n")
            size = len(stream.removesuffix(b"endstream"))
            _require(length == f"<< /Length {size} >>".encode(), "unexpected PDF stream size")


def _pdf(raw, version):
    _pdf_envelope(raw)
    proc = subprocess.run([_PDF_TOOL, "-layout", "-enc", "UTF-8", "-", "-"], input=raw,
                          capture_output=True, timeout=10, env={"LC_ALL": "C"})
    _require(proc.returncode == 0 and not proc.stderr and proc.stdout.endswith(b"\f"),
             "unreliable or incomplete PDF text extraction")
    pages = proc.stdout.decode("utf-8").split("\f")[:-1]
    _require(pages, "empty PDF")
    quote = _Quote()
    quote.check(None, "document", "pages", 25, len(pages))
    for number, page in enumerate(pages, 1):
        where = f"page {number}"
        lines = [line.split() for line in page.splitlines() if line.strip()]
        _require(len(lines) >= 2 and lines[1] == _HEADER, f"unsupported table at {where}")
        heading = lines[0]
        _require(len(heading) == 5 and heading[1::2] == ["PAGE", "OF"],
                 f"unsupported heading at {where}")
        quote.check(None, where, "version", version, heading[0])
        quote.check(None, where, "page", number, _integer(heading[2]))
        quote.check(None, where, "pages", 25, _integer(heading[4]))
        if number == len(pages) and lines[-1][0] == "TOTAL":
            _require(len(lines[-1]) == 2, "unsupported PDF total")
            quote.total = _integer(lines.pop()[1])
        quote.check(None, where, "page_rows", 40, len(lines) - 2)
        for index, line in enumerate(lines[2:], 1):
            _require(len(line) == 6, f"unreadable record at {where}")
            quote.add(line, f"{where} row {index}")
    return quote


def _xml(raw):
    text = raw.decode("utf-8")
    _require("<!" not in text and "\x00" not in text, "unsupported XML declarations")
    _require("<?" not in text.removeprefix('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'),
             "unsupported XML processing instructions")
    root = ET.fromstring(text)
    for node in root.iter():
        if node.tag not in {_SHEET + "t", _SHEET + "v", _SHEET + "f"}:
            _require(not (node.text or "").strip(), "unexpected XML text")
        _require(not (node.tail or "").strip(), "unexpected XML tail")
    return root


def _shape(node, tag, attributes, children):
    _require(node.tag == tag and node.attrib == attributes
             and [child.tag for child in node] == children, "unsupported XLSX structure")


def _relationship(root, kind, target):
    _shape(root, _PACKAGE + "Relationships", {}, [_PACKAGE + "Relationship"])
    relation = root[0]
    identity = relation.get("Id")
    _require(identity, "missing relationship identifier")
    _shape(relation, _PACKAGE + "Relationship",
           {"Id": identity, "Type": _OFFICE + "/" + kind, "Target": target}, [])
    return identity


def _zip_envelope(raw, book):
    """Five contiguous local entries followed by one directory and an empty comment."""
    entries = sorted(book.infolist(), key=lambda entry: entry.header_offset)
    _require(not book.comment and all(not e.comment and not e.extra and not e.flag_bits
                                      for e in entries), "unexpected ZIP metadata")
    offset = 0
    directory_size = 0
    for entry in entries:
        name = entry.filename.encode("ascii")
        # No local extra fields, stub, gaps or data descriptors in this template.
        _require(entry.header_offset == offset and entry.orig_filename == entry.filename
                 and raw[offset + 26:offset + 30] == struct.pack("<HH", len(name), 0),
                 "unexpected ZIP local entry")
        offset += 30 + len(name) + entry.compress_size
        directory_size += 46 + len(name)
    end = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(entries), len(entries),
                      directory_size, offset, 0)
    _require(len(raw) == offset + directory_size + len(end) and raw.endswith(end),
             "unexpected ZIP directory or appendix")


def _sheet(raw):
    _require(len(raw) <= 4_000_000, "unsupported XLSX size")
    with zipfile.ZipFile(io.BytesIO(raw)) as book:
        _require(len(book.namelist()) == len(_PARTS) and set(book.namelist()) == _PARTS
                 and all(i.file_size < 4_000_000 and not i.flag_bits & 1 and
                         i.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                         for i in book.infolist()), "unsupported XLSX package")
        _zip_envelope(raw, book)
        parts = {name: _xml(book.read(name)) for name in _PARTS}
    types = parts["[Content_Types].xml"]
    main = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    expected = {
        (_CONTENT + "Default", "rels", "application/vnd.openxmlformats-package.relationships+xml"),
        (_CONTENT + "Default", "xml", "application/xml"),
        (_CONTENT + "Override", "/xl/workbook.xml", main + "sheet.main+xml"),
        (_CONTENT + "Override", "/xl/worksheets/sheet1.xml", main + "worksheet+xml"),
    }
    _require(types.tag == _CONTENT + "Types" and not types.attrib and len(types) == 4,
             "unsupported XLSX content types")
    for node in types:
        key = "Extension" if node.tag == _CONTENT + "Default" else "PartName"
        item = node.tag, node.get(key), node.get("ContentType")
        _require(item in expected and set(node.attrib) == {key, "ContentType"} and not len(node),
                 "unexpected XLSX content declaration")
        expected.remove(item)
    _relationship(parts["_rels/.rels"], "officeDocument", "xl/workbook.xml")
    identity = _relationship(parts["xl/_rels/workbook.xml.rels"], "worksheet", "worksheets/sheet1.xml")
    workbook = parts["xl/workbook.xml"]
    _shape(workbook, _SHEET + "workbook", {}, [_SHEET + "sheets"])
    _shape(workbook[0], _SHEET + "sheets", {}, [_SHEET + "sheet"])
    _shape(workbook[0][0], _SHEET + "sheet",
           {"name": "Quote", "sheetId": "1", "{" + _OFFICE + "}id": identity}, [])
    sheet = parts["xl/worksheets/sheet1.xml"]
    _shape(sheet, _SHEET + "worksheet", {}, [_SHEET + "sheetData"])
    _require(len(sheet[0]) >= 3 and not sheet[0].attrib, "missing Quote rows")
    return sheet[0]


def _cell(node, address, kind):
    attrs = {"r": address}
    if kind == "text":
        attrs["t"] = "inlineStr"
        _shape(node, _SHEET + "c", attrs, [_SHEET + "is"])
        _shape(node[0], _SHEET + "is", {}, [_SHEET + "t"])
        _shape(node[0][0], _SHEET + "t", {}, [])
        return node[0][0].text or ""
    if "t" in node.attrib:
        attrs["t"] = "n"
    children = [_SHEET + "v"]
    if kind == "formula":
        children.insert(0, _SHEET + "f")
    _shape(node, _SHEET + "c", attrs, children)
    for child in node:
        _shape(child, child.tag, {}, [])
    return node[-1].text or ""


def _xlsx(raw, version):
    rows = _sheet(raw)
    quote = _Quote()
    for n, row in enumerate(rows, 1):
        final = n == len(rows)
        columns = "A" if n == 1 else "AF" if final else "ABCDEF"
        _shape(row, _SHEET + "row", {"r": str(n)}, [_SHEET + "c"] * len(columns))
        values = []
        for col, cell in zip(columns, row):
            kind = "text" if n <= 2 or col in "AB" else "formula" if col == "F" else "number"
            values.append(_cell(cell, f"{col}{n}", kind))
        if n == 1:
            quote.check(None, "A1", "version", version, values[0])
        elif n == 2:
            _require(values == _HEADER, "unsupported Quote headings")
        elif final:
            _require(values[0] == "TOTAL", "missing Excel total")
            quote.total = _integer(values[1])
            quote.check(None, f"F{n}", "formula", f"SUM(F3:F{n-1})", row[-1][0].text)
        else:
            quote.add(values, f"A{n}:F{n}", cache=True)
            quote.check(values[0], f"F{n}", "formula", f"C{n}*D{n}+E{n}", row[-1][0].text)
    return quote


def _verify(requirement, files, sources, run_id):
    key = requirement["id"]
    pdf = key == "bulk-pdf"
    name = "quote.pdf" if pdf else "quote.xlsx"
    evidence = {"location": name, "observed": None, "limitations": [
        "PDF text only; visual appearance is unverified." if pdf else
        "Fixed Quote schema and literal formulas only; no spreadsheet execution."]}
    terms = _catalog(sources)
    version, margin, approved = terms
    expected = _contract("check", sources, terms)["requirements"]
    if requirement not in expected:
        return dict(evidence, status="ERROR", reason="Unsupported bulk requirement")
    if name not in files:
        return dict(evidence, status="UNKNOWN", reason="Missing quote file")
    try:
        quote = (_pdf if pdf else _xlsx)(files[name], version)
    except (OSError, subprocess.TimeoutExpired):
        return dict(evidence, status="ERROR", reason="Document reader unavailable or timed out")
    except (ValueError, ET.ParseError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
        return dict(evidence, status="UNKNOWN", reason=f"Incomplete or unsupported template ({exc})")
    if key != "bulk-cache":
        quote.reconcile(approved, margin)
    issues = [i for i in quote.issues if (i["field"] == "cache") == (key == "bulk-cache")]
    affected = sorted({i["sku"] for i in issues if i["sku"]})
    evidence["observed"] = {"rows": len(quote.rows), "total": quote.total,
                            "issues": issues, "affected": affected}
    if issues:
        fields = ", ".join(sorted({i["field"] for i in issues}))
        summary = f"{len(issues)} discrepancies ({fields})"
        if affected:
            sample = ", ".join(affected[:3])
            if len(affected) > 3:
                sample += ", see checks for all IDs"
            summary += f" across {len(affected)} SKUs [{sample}]"
        return dict(evidence, status="FAIL", reason=summary)
    return dict(evidence, status="PASS", reason=_RULES[key] + " verified")


def verifiers():
    """Provide the fixed host registry, independent of the generator."""
    return {(key, "1"): _verify for key in _RULES}

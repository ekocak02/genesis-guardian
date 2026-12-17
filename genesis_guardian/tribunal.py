"""Trusted verifiers for the single-product Glassbox WORKBENCH quotation."""

from decimal import Decimal, localcontext
from hashlib import sha256
from io import BytesIO
import json
import re
import subprocess
from xml.etree import ElementTree as ET
from zlib import error as CompressionError
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo


OUTPUTS = ("sales.xlsx", "offer-revised.pdf")
APPROVAL = "approval.json"
COSTS = "costs.json"
SALES_LOCATION = "Sales!42"
OFFER_LOCATION = "page 1, sole quote line"
_PDFTOTEXT = "/usr/bin/pdftotext"
_NAMESPACES = {
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "p": "http://schemas.openxmlformats.org/package/2006/relationships",
}
_APPROVAL_FIELDS = {"sku", "cost_version", "sales_location", "offer_location", "currency",
                    "unit", "tax_basis", "price_cents", "quantity", "minimum_margin_percent"}
_COST_FIELDS = {"sku", "version", "currency", "unit", "tax_basis", "cost_cents"}
_QUOTE_FIELDS = ("price_cents", "quantity", "total_cents", "currency")
_MAX_SOURCE = 65536
_MAX_DOCUMENT = 1048576
_BOOK_POINTER = "sales.xlsx · Sales!C41:F42"
_PDF_POINTER = "offer-revised.pdf · page 1 · Unit price, Quantity and Total"
_MARGIN_POINTER = "approval.json · Sales!42 and PDF page 1 · costs.json"
_SALES = "xl/worksheets/sheet1.xml"
_AUDIT = "xl/worksheets/sheet2.xml"
_CHART = "xl/charts/chart1.xml"
_BOOK_PARTS = frozenset({
    "[Content_Types].xml", "_rels/.rels", "xl/_rels/workbook.xml.rels", _CHART,
    "xl/drawings/_rels/drawing1.xml.rels", "xl/drawings/drawing1.xml", "xl/styles.xml", "xl/tables/table1.xml",
    "xl/workbook.xml", "xl/worksheets/_rels/sheet1.xml.rels", _SALES, _AUDIT, "xl/worksheets/sheet3.xml",
})
# Fingerprint of the approved WORKBENCH v1 template after masking six variable values.
_BOOK_TEMPLATE = "bedd950cf3a1139bfb2584d5a40c5506afc1b21348b72b5ab266521c6ebe83e1"
_BOOK_LIMIT = ("Reads the declared Sales quotation, supported formulas and fixed WORKBENCH package.",)
_PDF_LIMIT = ("Poppler text extraction covers a single quotation page. Visual rendering is out of scope.",)


class _Unknown(ValueError):
    """The available document has insufficient or ambiguous evidence."""


def _raw_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def make_sources(*, cost_cents=1470, price_cents=2100, sku="GLASSBOX-001", cost_version="1",
                 currency="USD", extra_sources=None):
    """Build synthetic trusted sources for this example. Currency sets the cost record's currency."""
    if extra_sources is not None and (
        type(extra_sources) is not dict or {APPROVAL, COSTS} & extra_sources.keys()
    ):
        raise ValueError("Extra sources must have distinct names")
    approval = {"sku": sku, "cost_version": cost_version, "sales_location": SALES_LOCATION,
                "offer_location": OFFER_LOCATION, "currency": "USD", "unit": "each", "tax_basis": "pre-tax",
                "price_cents": price_cents, "quantity": 100, "minimum_margin_percent": 30}
    costs = [] if cost_cents is None else [
        {"sku": sku, "version": cost_version, "currency": currency, "unit": "each",
         "tax_basis": "pre-tax", "cost_cents": cost_cents}
    ]
    return (extra_sources or {}) | {APPROVAL: _raw_json(approval), COSTS: _raw_json(costs)}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field {key}")
        result[key] = value
    return result


def _read_json(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_SOURCE:
        raise ValueError("Invalid trusted JSON source size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)


def _is_int_in(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def _approved_terms(sources):
    if APPROVAL not in sources:
        raise ValueError("A trusted quotation approval source is required")
    approval = _read_json(sources[APPROVAL])
    if type(approval) is not dict or approval.keys() != _APPROVAL_FIELDS:
        raise ValueError("Approval fields differ from the fixed schema")
    if (approval["currency"], approval["unit"], approval["tax_basis"]) != ("USD", "each", "pre-tax"):
        raise ValueError("The approved quotation must use USD per item before tax")
    if not (_is_int_in(approval["price_cents"], 1, 100000400)
            and _is_int_in(approval["quantity"], 1, 1000000)
            and _is_int_in(approval["minimum_margin_percent"], 0, 100)):
        raise ValueError("Invalid approved price, quantity or margin threshold")
    for key in ("sku", "cost_version", "sales_location", "offer_location"):
        value = approval[key]
        if value is not None and (type(value) is not str or not value.strip() or len(value) > 100):
            raise ValueError(f"Invalid approval field {key}")
    return approval


def _expected(approval):
    quote = {name: approval[name] for name in ("price_cents", "quantity", "currency")}
    quote["total_cents"] = quote["price_cents"] * quote["quantity"]
    return {"sales-workbook": quote, "offer-pdf": quote, "gross-margin": approval}


def make_contract(sources: dict[str, bytes], *, task: str) -> dict:
    """Pin approved commercial terms and all trusted source bytes before production."""
    if type(sources) is not dict or any(
        type(name) is not str or type(data) is not bytes for name, data in sources.items()
    ):
        raise ValueError("Trusted source names and bytes are required")
    expected = _expected(_approved_terms(sources))
    return {
        "task": task, "version": 1, "authority": "Glassbox synthetic business approval",
        "date": "2026-12-16", "outputs": list(OUTPUTS),
        "sources": {name: sha256(raw).hexdigest() for name, raw in sources.items()},
        "requirements": [
            {"id": name, "required": True, "severity": "critical",
             "verifier": f"tribunal.{name}", "version": "1", "expected": values.copy()}
            for name, values in expected.items()
        ],
    }


def _evidence(status, observed, location, reason, limitations=()):
    return {"status": status, "observed": observed, "location": location,
            "reason": reason, "limitations": list(limitations)}


def _quote_result(expected, actual, violations, location, limitations):
    violations = violations + [key for key in _QUOTE_FIELDS if expected[key] != actual[key]]
    observed = actual | {"violations": sorted(set(violations))}
    if violations:
        reason = "Quotation differs from the approved terms or calculation."
        if any(key.endswith(".template") for key in violations):
            reason = "Document differs from the supported template."
            other = [key for key in observed["violations"] if not key.endswith(".template")]
            if other:
                reason += " Additional violations: " + ", ".join(other)
        return _evidence("FAIL", observed, location, reason, limitations)
    return _evidence("PASS", observed, location, "Quotation matches the approved terms.", limitations)


def _trusted_rule(check, requirement, sources, location):
    try:
        expected = _expected(_approved_terms(sources))[check]
    except ValueError:
        error = _evidence("ERROR", {"violations": ["approval.json"]}, location,
                          "The trusted quotation approval is malformed.")
        return None, error
    if _raw_json(requirement["expected"]) != _raw_json(expected):
        error = _evidence("FAIL", {"violations": ["contract.expected"]}, location,
                          "Contract expectations differ from the trusted quotation approval.")
        return None, error
    return expected, None


def _bounded_body(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_DOCUMENT:
        raise _Unknown("The quotation document is missing or outside the supported size.")
    return raw


def _xml(book, name):
    items = [info for info in book.infolist() if info.filename == name]
    if len(items) != 1 or not 0 < items[0].file_size <= _MAX_DOCUMENT:
        raise _Unknown(f"Worksheet package must contain one bounded {name} part.")
    raw = book.read(items[0]).decode("utf-8")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", raw, re.IGNORECASE):
        raise _Unknown("Document type declarations are outside the supported worksheet template.")
    return ET.fromstring(raw)


def _only(nodes, description):
    if len(nodes) != 1:
        raise _Unknown(f"Expected one {description}.")
    return nodes[0]


def _sales_sheet(book):
    def lookup(element, path):
        return element.findall(path, _NAMESPACES)

    sheets = _xml(book, "xl/workbook.xml")
    sales = _only(lookup(sheets, "s:sheets/s:sheet[@name='Sales']"), "Sales worksheet")
    rel_id = sales.get(f"{{{_NAMESPACES['r']}}}id")
    if not rel_id:
        raise _Unknown("Sales worksheet relationship is missing.")
    relations = _xml(book, "xl/_rels/workbook.xml.rels")
    matches = [item for item in lookup(relations, "p:Relationship") if item.get("Id") == rel_id]
    ref = _only(matches, "Sales worksheet relationship")
    target = ref.get("Target", "")
    if (ref.get("Type") != _NAMESPACES["r"] + "/worksheet"
            or ref.get("TargetMode") not in (None, "Internal")
            or not re.fullmatch(r"worksheets/[a-zA-Z0-9_-]+\.xml", target)):
        raise _Unknown("Sales worksheet relationship is outside the supported template.")
    return _xml(book, "xl/" + target), sales.get("state") not in (None, "visible")


def _amount(raw):
    if raw is None or not re.fullmatch(r"-?[0-9]{1,14}(?:\.[0-9]{1,2})?", raw):
        raise _Unknown("Missing or unsupported currency amount.")
    whole, separator, fraction = raw.lstrip("-").partition(".")
    cents = int(whole) * 100 + (int(fraction.ljust(2, "0")) if separator else 0)
    return -cents if raw.startswith("-") else cents


def _numerical_cell(cell):
    if cell.get("t") not in (None, "n"):
        raise _Unknown(f"Expected a numerical cell at {cell.get('r')}.")
    return _only(cell.findall("s:v", _NAMESPACES), f"stored value at {cell.get('r')}").text


def _worksheet_currency(book, cells):
    styles = _xml(book, "xl/styles.xml")
    formats = styles.findall("s:numFmts/s:numFmt", _NAMESPACES)
    xfs = styles.findall("s:cellXfs/s:xf", _NAMESPACES)
    currencies = []
    for cell in cells:
        index = cell.get("s", "")
        if not re.fullmatch(r"[0-9]{1,5}", index) or int(index) >= len(xfs):
            raise _Unknown("Worksheet currency format is missing.")
        format_id = xfs[int(index)].get("numFmtId")
        matches = [item for item in formats if item.get("numFmtId") == format_id]
        style = _only(matches, "worksheet currency format")
        match = re.fullmatch(r'"([A-Z]{3})" #,##0\.00', style.get("formatCode", ""))
        if not match:
            raise _Unknown("Worksheet currency format is outside the supported template.")
        currencies.append(match[1])
    return currencies


def _canonical_zip(parts):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, raw in sorted(parts.items()):
            entry = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, raw, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def _masked_values(body, patterns):
    digits = rb"-?[0-9]{1,14}(?:\.[0-9]{1,2})?"
    values = []
    for prefix, suffix in patterns:
        pattern = re.escape(prefix) + b"(" + digits + b")" + re.escape(suffix)
        found = re.findall(pattern, body)
        if len(found) != 1:
            raise _Unknown("A supported WORKBENCH cache is missing or ambiguous.")
        values.append(found[0].decode("ascii"))
        body = re.sub(pattern, lambda match: prefix + b"{value}" + suffix, body)
    return body, values


def _template_fingerprint(parts):
    masked = parts.copy()
    for name, patterns in {
        _SALES: ((b'<c r="C42" s="1"><v>', b"</v></c>"),
                 (b'<c r="D42"><v>', b"</v></c>"),
                 (b'<c r="E42" s="1"><f>C42+4</f><v>', b"</v></c>"),
                 (b'<c r="F42" s="1"><f>D42*E42</f><v>', b"</v></c>")),
        _AUDIT: ((b'<c r="B2" s="1"><f>Sales!F42</f><v>', b"</v></c>"),),
        _CHART: ((b'<c:pt idx="0"><c:v>', b"</c:v></c:pt>"),),
    }.items():
        masked[name], _ = _masked_values(parts[name], patterns)
    manifest = {name: sha256(body).hexdigest() for name, body in masked.items()}
    return sha256(_raw_json(manifest)).hexdigest()


def _workbook_values(raw):
    with ZipFile(BytesIO(_bounded_body(raw))) as book:
        info = book.infolist()
        names = [entry.filename for entry in info]
        if len(names) != len(_BOOK_PARTS) or set(names) != _BOOK_PARTS:
            raise _Unknown("The required WORKBENCH package members are missing, repeated or unexpected.")
        if sum(entry.file_size for entry in info) > _MAX_DOCUMENT:
            raise _Unknown("WORKBENCH exceeds the supported uncompressed package size.")
        parts = {entry.filename: book.read(entry) for entry in info}
        if raw != _canonical_zip(parts):
            raise _Unknown("WORKBENCH contains an unsupported ZIP layout or metadata.")
        sheet, hidden_sheet = _sales_sheet(book)
        rows = sheet.findall("s:sheetData/s:row", _NAMESPACES)
        row = _only([row for row in rows if row.get("r") == "42"], "Sales row 42")
        cell_tags = row.findall("s:c", _NAMESPACES)
        addresses = ("C42", "D42", "E42", "F42")
        cells = {address: _only([cell for cell in cell_tags if cell.get("r") == address], address)
                 for address in addresses}
        headers = _only([item for item in rows if item.get("r") == "41"], "Sales header row")
        labels = {"C41": "Editable base price (USD)", "D41": "Quantity",
                  "E41": "Unit price", "F41": "Line total"}
        violations = []
        for address, label in labels.items():
            cell = _only(headers.findall(f"s:c[@r='{address}']", _NAMESPACES), address)
            if cell.findtext("s:is/s:t", namespaces=_NAMESPACES) != label:
                violations.append(f"{address}.label")
        if sorted(cell.get("r", "") for cell in cell_tags) != list(addresses):
            violations.append("Sales!42.cells")
        if hidden_sheet or row.get("hidden") in ("1", "true"):
            violations.append("Sales!42.visibility")
        for address, formula in zip(addresses, (None, None, "C42+4", "D42*E42")):
            nodes = cells[address].findall("s:f", _NAMESPACES)
            if formula is None:
                valid = not nodes
            else:
                valid = len(nodes) == 1 and nodes[0].text == formula and not nodes[0].attrib
            if not valid:
                violations.append(f"{address}.formula")
        base, price, total = (_amount(_numerical_cell(cells[addr])) for addr in ("C42", "E42", "F42"))
        quantity_raw = _numerical_cell(cells["D42"]) or ""
        if not re.fullmatch(r"[0-9]{1,7}", quantity_raw):
            raise _Unknown("Sales!D42 does not contain a supported whole quantity.")
        quantity = int(quantity_raw)
        currencies = _worksheet_currency(book, [cells[addr] for addr in ("C42", "E42", "F42")])
        if len(set(currencies)) != 1:
            violations.append("currency")
        if base < 0 or price != base + 400:
            violations.append("E42.cache")
        if total != quantity * (base + 400):
            violations.append("F42.cache")
        try:
            if _template_fingerprint(parts) != _BOOK_TEMPLATE:
                violations.append("sales-workbook.template")
            _, audit = _masked_values(parts[_AUDIT],
                                      ((b'<c r="B2" s="1"><f>Sales!F42</f><v>', b"</v></c>"),))
            _, chart = _masked_values(parts[_CHART], ((b'<c:pt idx="0"><c:v>', b"</c:v></c:pt>"),))
            if _amount(audit[0]) != total:
                violations.append("Audit!B2.cache")
            if _amount(chart[0]) != price:
                violations.append("chart1.cache")
        except _Unknown:
            violations.append("sales-workbook.template")
        return {"base_cents": base, "price_cents": price, "quantity": quantity,
                "total_cents": total, "currency": currencies[1], "currency_formats": currencies}, violations


def _check_workbook(requirement, files, sources, _run_id):
    expected, error = _trusted_rule("sales-workbook", requirement, sources, _BOOK_POINTER)
    if error:
        return error
    try:
        actual, violations = _workbook_values(files.get(OUTPUTS[0]))
    except (ValueError, BadZipFile, ET.ParseError, RuntimeError, OSError, CompressionError) as error:
        return _evidence("UNKNOWN", {"violations": ["sales-workbook"]}, _BOOK_POINTER,
                         f"Worksheet evidence is unavailable. {error}", _BOOK_LIMIT)
    return _quote_result(expected, actual, violations, _BOOK_POINTER, _BOOK_LIMIT)


def _canonical_pdf(lines):
    commands = [f"BT /F1 {size} Tf 0 g 1 0 0 1 72 {height} Tm ({line}) Tj ET"
                for line, size, height in zip(lines, (22, 14, 14, 14), (721, 670, 635, 600))]
    commands = "\n".join(commands).encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        b"<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        f"<< /Length {len(commands)} >>\nstream\n".encode() + commands + b"\nendstream",
    )
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(output)
    output.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(output)


def _pdf_values(raw):
    completed = subprocess.run(
        [_PDFTOTEXT, "-layout", "-enc", "UTF-8", "-", "-"], input=_bounded_body(raw),
        capture_output=True, timeout=10, check=False,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent",
             "XDG_CACHE_HOME": "/nonexistent", "XDG_CONFIG_HOME": "/nonexistent"},
    )
    if completed.returncode < 0:
        raise OSError("Poppler terminated before reporting quotation evidence.")
    if completed.returncode or completed.stderr or len(completed.stdout) > _MAX_DOCUMENT:
        raise _Unknown("Poppler did not produce complete quotation text.")
    pages = completed.stdout.decode("utf-8").split("\f")
    if len(pages) != 2 or pages[-1].strip():
        raise _Unknown("Expected exactly one complete PDF page.")
    lines = [line.strip() for line in pages[0].splitlines() if line.strip()]
    if len(lines) != 4 or lines[0] != "Revised Offer":
        raise _Unknown("The single-quotation labels are missing or ambiguous.")
    price = re.fullmatch(r"Unit price: (-?[0-9]{1,14}\.[0-9]{2}) ([A-Z]{3})", lines[1])
    quantity = re.fullmatch(r"Quantity: ([0-9]{1,7})", lines[2])
    total = re.fullmatch(r"Total: (-?[0-9]{1,14}\.[0-9]{2}) ([A-Z]{3})", lines[3])
    if not all((price, quantity, total)):
        raise _Unknown("Expected one readable price, quantity and total.")
    actual = {"price_cents": _amount(price[1]), "quantity": int(quantity[1]),
              "total_cents": _amount(total[1]), "currency": price[2], "total_currency": total[2]}
    violations = []
    if price[2] != total[2]:
        violations.append("currency")
    if actual["total_cents"] != actual["price_cents"] * actual["quantity"]:
        violations.append("total_cents")
    if raw != _canonical_pdf(lines):
        violations.append("offer-pdf.template")
    return actual, violations


def _check_pdf(requirement, files, sources, _run_id):
    expected, error = _trusted_rule("offer-pdf", requirement, sources, _PDF_POINTER)
    if error:
        return error
    try:
        actual, violations = _pdf_values(files.get(OUTPUTS[1]))
    except (OSError, subprocess.TimeoutExpired):
        return _evidence("ERROR", {"violations": ["offer-pdf.reader"]}, _PDF_POINTER,
                         "The local Poppler text reader could not complete.", _PDF_LIMIT)
    except ValueError as error:
        return _evidence("UNKNOWN", {"violations": ["offer-pdf"]}, _PDF_POINTER,
                         f"PDF quotation evidence is unavailable. {error}", _PDF_LIMIT)
    return _quote_result(expected, actual, violations, _PDF_POINTER, _PDF_LIMIT)


def _margin_result(status, observed, reason, violations):
    return _evidence(status, observed | {"violations": violations}, _MARGIN_POINTER, reason)


def _check_margin(requirement, _files, sources, _run_id):
    expected, error = _trusted_rule("gross-margin", requirement, sources, _MARGIN_POINTER)
    if error:
        return error
    observed = {key: expected[key] for key in ("sku", "cost_version", "price_cents", "quantity",
                                                "currency", "unit", "tax_basis", "minimum_margin_percent")}
    observed["sales_location"] = expected["sales_location"]
    observed["offer_location"] = expected["offer_location"]
    missing = [name for name in ("sku", "cost_version") if not expected[name]]
    if expected["sales_location"] != SALES_LOCATION:
        missing.append("sales_location")
    if expected["offer_location"] != OFFER_LOCATION:
        missing.append("offer_location")
    if missing:
        return _margin_result("UNKNOWN", observed, "A trusted product-to-quotation mapping is missing.", missing)
    if COSTS not in sources:
        return _margin_result("UNKNOWN", observed, "An approved cost snapshot is missing.", ["costs.json"])
    try:
        rows = _read_json(sources[COSTS])
        if type(rows) is not list or any(type(row) is not dict or row.keys() != _COST_FIELDS for row in rows):
            raise ValueError("Cost records differ from the fixed schema.")
    except ValueError:
        return _margin_result("ERROR", observed, "The trusted cost snapshot is malformed.", ["costs.json.schema"])
    product_rows = [row for row in rows if row["sku"] == expected["sku"]]
    if not product_rows:
        return _margin_result("UNKNOWN", observed, "The mapped product has no approved cost record.", ["sku"])
    candidates = [row for row in product_rows if row["version"] == expected["cost_version"]]
    if not candidates:
        candidates_versions = [row["version"] for row in product_rows]
        return _margin_result("STALE", observed | {"cost_versions_found": candidates_versions},
                              "The mapped product cost version differs from the approval.", ["cost_version"])
    if len(candidates) != 1:
        return _margin_result("CONFLICT", observed | {"cost_records": candidates},
                              "Multiple equally authorized records match the product and version.", ["cost_cents"])
    row = candidates[0]
    observed["cost_record"] = row
    violations = [key for key in ("currency", "unit", "tax_basis") if row[key] != expected[key]]
    if not _is_int_in(row["cost_cents"], 0, 100000400):
        violations.append("cost_cents")
    if violations:
        return _margin_result("FAIL", observed, "The cost has an incompatible basis or amount.", violations)
    price, cost = expected["price_cents"], row["cost_cents"]
    scaled_profit = 100 * (price - cost)
    scaled_threshold = expected["minimum_margin_percent"] * price
    observed.update({"cost_cents": cost, "scaled_profit": scaled_profit, "scaled_threshold": scaled_threshold,
                     "margin_percent_exact": {"numerator": scaled_profit, "denominator": price}})
    minimum = expected["minimum_margin_percent"]
    shortfall = scaled_profit < scaled_threshold
    with localcontext() as context:
        context.prec = 32
        displayed = f"{Decimal(scaled_profit) / price:.2f}%"
        if shortfall and displayed == f"{minimum}.00%":
            displayed = f"<{minimum}.00%"
        reason = (f"Gross margin {displayed} (minimum {minimum}%). "
                  f"Unit price {Decimal(price) / 100:.2f} USD, unit cost {Decimal(cost) / 100:.2f} USD, "
                  f"quantity {expected['quantity']}.")
    if shortfall:
        return _margin_result("FAIL", observed, reason, ["margin_percent"])
    return _margin_result("PASS", observed, reason, [])


def verifiers() -> dict:
    """Provide the application-owned registry for this contract."""
    return {("tribunal.sales-workbook", "1"): _check_workbook, ("tribunal.offer-pdf", "1"): _check_pdf,
            ("tribunal.gross-margin", "1"): _check_margin}

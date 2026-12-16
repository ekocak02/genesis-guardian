"""Produce deterministic, deliberately varied offers for the bulk example."""

import io
import json
from dataclasses import asdict, dataclass, replace
from xml.etree import ElementTree
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


CASES = (
    "valid",
    "reordered",
    "margin-first",
    "margin-middle",
    "margin-last",
    "price-swap",
    "margin-many",
    "extra-product",
    "duplicate-replaces-missing",
    "shipping-change",
    "stale-formula-cache",
    "bad-formula",
    "missing-pdf-page",
    "bad-version",
    "wrong-total",
)

_COLUMNS = ("SKU", "Currency", "Price", "Quantity", "Shipping", "Total")
_SHEET = "xl/worksheets/sheet1.xml"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_SPREADSHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OFFICE_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_XLSX_PARTS = {
    "[Content_Types].xml": (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    ),
    "_rels/.rels": (
        f'<Relationships xmlns="{_PACKAGE_RELS}">'
        f'<Relationship Id="rId1" Type="{_OFFICE_RELS}/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    ),
    "xl/workbook.xml": (
        f'<workbook xmlns="{_SPREADSHEET}" xmlns:r="{_OFFICE_RELS}">'
        '<sheets><sheet name="Quote" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    ),
    "xl/_rels/workbook.xml.rels": (
        f'<Relationships xmlns="{_PACKAGE_RELS}">'
        f'<Relationship Id="rId1" Type="{_OFFICE_RELS}/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    ),
}


@dataclass(frozen=True)
class _Product:
    sku: str
    currency: str
    price: int
    cost: int
    quantity: int
    shipping: int

    @property
    def total(self):
        return self.price * self.quantity + self.shipping


def _catalog():
    return [
        _Product(
            sku=f"SKU{number:04}",
            currency="USD",
            price=2110 if number == 2 else 2100,
            cost=1470,
            quantity=1 if number <= 2 else (number - 1) % 9 + 1,
            shipping=100 + (number - 1) % 25,
        )
        for number in range(1, 1001)
    ]


def sources():
    """Return the synthetic authority's versioned, tax-exclusive catalog."""
    manifest = {
        "version": "V1",
        "tax": "excluded",
        "margin_bps": 3000,
        "rows": [asdict(product) for product in _catalog()],
    }
    return {"catalog.json": json.dumps(manifest, separators=(",", ":")).encode("utf-8")}


def _offered_products(case):
    products = _catalog()
    single_margin_changes = {"margin-first": 0, "margin-middle": 499, "margin-last": 999}
    if case in single_margin_changes:
        index = single_margin_changes[case]
        products[index] = replace(products[index], price=2000)
    elif case == "price-swap":
        first, second = products[:2]
        products[:2] = [replace(first, price=second.price), replace(second, price=first.price)]
    elif case == "margin-many":
        products[100:147] = [replace(product, price=2000) for product in products[100:147]]
    elif case == "extra-product":
        products.append(_Product("SKU1001", "USD", 2100, 1470, 1, 100))
    elif case == "duplicate-replaces-missing":
        products[499] = products[0]
    elif case == "shipping-change":
        products[499] = replace(products[499], shipping=125)
    return products


def _text_cell(address, value):
    return f'<c r="{address}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'


def _number_cell(address, value, formula=None):
    expression = "" if formula is None else f"<f>{escape(formula)}</f>"
    return f'<c r="{address}">{expression}<v>{value}</v></c>'


def _sheet_row(number, cells):
    return f'<row r="{number}">{"".join(cells)}</row>'


def _pack_xlsx(parts):
    data = io.BytesIO()
    with ZipFile(data, "w") as package:
        for name, content in parts.items():
            package.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
    return data.getvalue()


def _xlsx(products, *, case, version, total):
    rows = [
        _sheet_row(1, [_text_cell("A1", version)]),
        _sheet_row(2, [_text_cell(f"{column}2", title) for column, title in zip("ABCDEF", _COLUMNS)]),
    ]
    for number, product in enumerate(products, start=3):
        formula = f"C{number}*D{number}+E{number}"
        cached_total = product.total
        if product.sku == "SKU0500":
            if case == "bad-formula":
                formula = f"C{number}*D{number}-E{number}"
            elif case == "stale-formula-cache":
                cached_total += 1
        rows.append(_sheet_row(number, [
            _text_cell(f"A{number}", product.sku),
            _text_cell(f"B{number}", product.currency),
            _number_cell(f"C{number}", product.price),
            _number_cell(f"D{number}", product.quantity),
            _number_cell(f"E{number}", product.shipping),
            _number_cell(f"F{number}", cached_total, formula),
        ]))
    last_product_row = len(products) + 2
    total_row = last_product_row + 1
    rows.append(_sheet_row(total_row, [
        _text_cell(f"A{total_row}", "TOTAL"),
        _number_cell(f"F{total_row}", total, f"SUM(F3:F{last_product_row})"),
    ]))
    sheet = f'<worksheet xmlns="{_SPREADSHEET}"><sheetData>{"".join(rows)}</sheetData></worksheet>'
    parts = {**_XLSX_PARTS, _SHEET: sheet}
    return _pack_xlsx({name: _XML + text for name, text in parts.items()})


def _pdf_stream(lines):
    safe_text = str.maketrans({"\\": "\\\\", "(": "\\(", ")": "\\)"})
    commands = ["BT", "/F1 11 Tf", "14 TL", "42 748 Td"]
    for line in lines:
        commands.extend((f"({line.translate(safe_text)}) Tj", "T*"))
    commands.append("ET")
    stream = ("\n".join(commands) + "\n").encode("ascii")
    return f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"


def _pdf_document(pages):
    kids = " ".join(f"{4 + index * 2} 0 R" for index in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    ]
    for page in pages:
        objects.extend((
            ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
             "/Resources << /Font << /F1 3 0 R >> >> "
             f"/Contents {len(objects) + 2} 0 R >>").encode("ascii"),
            _pdf_stream(page),
        ))
    data = io.BytesIO()
    data.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(data.tell())
        data.write(f"{index} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = data.tell()
    data.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        data.write(f"{offset:010} 00000 n \n".encode("ascii"))
    data.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return data.getvalue()


def _table_line(sku, currency, price, quantity, shipping, total):
    return f"{sku:<10} {currency:<10} {price:<9} {quantity:<10} {shipping:<10} {total}"


def _pdf(products, *, case, version, total):
    page_size = 40
    pages_count = (len(products) + page_size - 1) // page_size
    pages = []
    for page_number, start in enumerate(range(0, len(products), page_size), start=1):
        if case == "missing-pdf-page" and page_number == 13:
            continue
        lines = [f"{version} PAGE {page_number} OF {pages_count}", _table_line(*_COLUMNS)]
        for product in products[start:start + page_size]:
            lines.append(_table_line(
                product.sku, product.currency, product.price, product.quantity, product.shipping, product.total,
            ))
        if page_number == pages_count:
            lines.append(f"TOTAL {total}")
        pages.append(lines)
    return _pdf_document(pages)


def files(case="valid"):
    """Return real XLSX and PDF bytes for a named synthetic case."""
    if case not in CASES:
        raise ValueError(f"Unknown bulk fixture case: {case}")
    products = _offered_products(case)
    version = "V2" if case == "bad-version" else "V1"
    total = sum(product.total for product in products)
    if case == "wrong-total":
        total += 1
    spreadsheet_products = products
    pdf_products = products
    if case == "reordered":
        spreadsheet_products = list(reversed(products))
        pdf_products = products[500:] + products[:500]
    return {
        "quote.xlsx": _xlsx(spreadsheet_products, case=case, version=version, total=total),
        "quote.pdf": _pdf(pdf_products, case=case, version=version, total=total),
    }


def repair_cached_total(workbook, sku):
    """Refresh one product's cached total in a workbook produced by this fixture."""
    with ZipFile(io.BytesIO(workbook)) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    sheet = parts[_SHEET]
    namespace = {"s": _SPREADSHEET}
    matches = []
    for row in ElementTree.fromstring(sheet).findall("s:sheetData/s:row", namespace):
        if row.findtext("s:c/s:is/s:t", namespaces=namespace) == sku:
            matches.append(row)
    if len(matches) != 1:
        raise ValueError(f"Expected one row for {sku}, got {len(matches)}")
    row = matches[0]
    number = row.attrib["r"]
    cells = {cell.attrib["r"]: cell for cell in row.findall("s:c", namespace)}
    total_cell = cells[f"F{number}"]
    formula = f"C{number}*D{number}+E{number}"
    if total_cell.findtext("s:f", namespaces=namespace) != formula:
        raise ValueError(f"Expected the product total formula for {sku}")
    price, quantity, shipping = (
        int(cells[f"{column}{number}"].findtext("s:v", namespaces=namespace))
        for column in "CDE"
    )
    cached = int(total_cell.findtext("s:v", namespaces=namespace))
    old_cell = _number_cell(f"F{number}", cached, formula).encode("ascii")
    new_cell = _number_cell(f"F{number}", price * quantity + shipping, formula).encode("ascii")
    if sheet.count(old_cell) != 1:
        raise ValueError(f"Expected one fixture total cell for {sku}")
    parts[_SHEET] = sheet.replace(old_cell, new_cell, 1)
    return _pack_xlsx(parts)

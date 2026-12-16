# Verify a 1,000-product quote

Run these commands from a source checkout with Python 3.11+ and Poppler at `/usr/bin/pdftotext`. The examples generate a real workbook and a 25-page PDF in memory. The second command intentionally returns a rejection.

```sh
python3 -B -m examples.bulk reordered
python3 -B -m examples.bulk margin-many --json
python3 -B -m examples.bulk stale-formula-cache --repair
python3 -B -m unittest discover -s tests -p test_bulk.py -v
```

The independent [fixture](../examples/bulk_fixture.py) supplies the synthetic authority and producer. The [verifier](../genesis_guardian/bulk.py) imports neither. A trusted application calls `bulk.make_contract(sources, task=...)` before production and gives `bulk.verifiers()` and its own current source reader to [Host](host.md). Keep the contract, catalog, evidence and reviewer card private. The only recipient files are `quote.xlsx` and `quote.pdf`.

## What the contract covers

`catalog.json` is an approved UTF-8 object with a version such as `V1`, `tax` set to `excluded`, an integer `margin_bps` from 0 through 10000 and exactly 1,000 unique rows. Each row contains `sku` (SKU followed by four digits), `currency` (USD), `price`, `cost`, `quantity` and `shipping`. Monetary amounts are integer cents. This template supports six digits per approved numeric row field, positive price and quantity, and nonnegative cost and shipping. Missing costs, duplicate keys or unsupported terms stop contract creation.

Shipping is an approved charge per line. Total cents equal price times quantity plus shipping. Unit margin excludes tax and shipping. In the example, 3,000 basis points means a minimum margin of 30%. At 2,100 cents, 1,470 cents in unit cost qualifies, and 1,471 fails. The verifier compares `(price - cost) * 10000 >= margin_bps * price` with integers. Cost stays in the private catalog.

Each document must independently match the catalog, in any SKU order. The reader counts occurrences, checks every field, computes each line, and compares the reported grand total with both the document arithmetic and the approved sum. A price swap with an unchanged sum still fails.

| Required check | Supported input |
|---|---|
| `bulk-xlsx` | A minimal five-part OOXML workbook with one Quote sheet. A1 holds the version. Row 2 contains SKU, Currency, Price, Quantity, Shipping and Total. Rows 3–1002 contain inline strings and numbers. F3 uses `C3*D3+E3` and every following formula uses its own row number. A1003 holds TOTAL and F1003 contains `SUM(F3:F1002)` with its cached result. |
| `bulk-cache` | Every Excel line formula must have a cached integer equal to the independent calculation. |
| `bulk-pdf` | Each page begins with a heading like `V1 PAGE 1 OF 25`, the same six column names and 40 whitespace-separated records. Only the last page ends with TOTAL and the amount. |

The card summarizes failed fields and sample SKUs. For complete lists use each parsed check's `observed.affected` and `observed.issues`. Each issue gives the location, field, expected and actual values, and SKU. Document-wide issues use a null SKU. A missing page includes all missing product IDs when the remaining table is readable.

## One cache correction

The [example](../examples/bulk.py) permits one technical correction to SKU0500 with `allowed={"bulk-cache"}` and `protected={"quote.pdf"}`. The trusted correction function replaces that cached value only. Host checks PDF byte identity and verifies the entire result in a fresh run. The application controls the repair function. Host does not inspect arbitrary workbook byte differences for edit authorization. Price, margin, formula, shipping, version and coverage failures do not trigger the cache correction. Changed source bytes invalidate the approval. Check the delivery result separately.

## Limits

This pilot handles the exact synthetic layouts above. Extra sheets, styles, shared strings, missing caches, unreadable rows and unsupported templates prevent acceptance. Inputs are limited to 4,000,000 workbook bytes, under 4,000,000 bytes per workbook part and 2,000,000 PDF bytes. The PDF reader times out after ten seconds. A missing executable or timeout blocks evaluation. This is a local synthetic exercise without a parser sandbox. Formula text and integer results are checked without running Excel. PDF text extraction cannot establish visibility, clipping, color or visual fidelity. No live business policy is inferred from this example.

### Container checks and confidentiality

The workbook accepts exactly five ZIP members for content types, package relationships, the workbook, its relationships and the single sheet. Entries must be contiguous, stored or deflated, with no archive or entry comments, extra fields, prefix or suffix. XML defaults must use Extension and overrides must use PartName. Unexpected content declarations and XML comments prevent acceptance.

The PDF must match the fixture's single-revision PDF 1.4 layout with one Courier font, one uncompressed text stream per referenced page and the expected cross-reference trailer ending at the final newline. Additional objects, embedded attachments, comments outside the fixed header and bytes appended after EOF are unsupported. These restrictions can exclude otherwise readable documents saved by other tools. Unsupported containers yield incomplete evidence and cannot be delivered.

These checks cover the declared template. They do not scan arbitrary data for secrets, detect covert encodings or sanitize files. Only use outputs from the controlled synthetic workflow. Keep confidential data outside the producer's recipient files.

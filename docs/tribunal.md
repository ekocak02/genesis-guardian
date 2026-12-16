# Verify a Glassbox quotation

Tribunal checks a single pre-tax USD quotation for a known product. The trusted application first approves the sale terms, the minimum gross margin, the authorized cost version and the mapping from the product to `Sales!42` and the sole quotation on PDF page 1. The application binds the approval, cost snapshot and four archived Glassbox source files to the contract. A producer receipt can report completion even when the approved margin fails.

## Run the local example

Use Python 3.11 or newer and the existing Linux Poppler tools at `/usr/bin/pdftotext` and `/usr/bin/pdftoppm`. The example generates a new private WORKBENCH using the neighboring HANDS checkout. Tribunal's verifiers use Python's standard library and `pdftotext`. The example uses no model or network service.

From the `genesis-guardian` checkout, use an application-owned directory on the same filesystem as the recipient directory. Choose new paths for the private and recipient directories.

```bash
export PYTHONPATH="$PWD:$PWD/../genesis-hands:$PWD/../genesis-hands/examples"
python3 -B examples/tribunal.py \
  --fixtures ../orkestrator/hands/goal/glass-documents/sources \
  --private /path/to/local/tribunal-private \
  --recipient /path/to/local/tribunal-recipient
```

The default quote is 100 units at 21.00 USD each, for a total of 2,100.00 USD. The default cost of 14.70 USD yields exactly 30% gross margin. The recipient gets only `sales.xlsx` and `offer-revised.pdf`. The private application directory holds the producer's full WORKBENCH, receipt, cost records, contract and decision. An exit code of zero means that the host also published the approved copy.

Run with new paths and `--cost-cents 1500` to see the rejection at 28.57% gross margin. With a fresh approval for a price of 22.00 USD, pass `--price-usd 22 --cost-cents 1500` to produce and verify a new quote. The verifier itself has no price-setting authority.

## Supply your own WORKBENCH output

```python
from genesis_guardian.host import Host
from genesis_guardian.tribunal import make_contract, make_sources, verifiers

# Establish these terms from trusted application input, before production.
authorized = make_sources(cost_cents=1470)
contract = make_contract(authorized, task="quote-001")
host = Host(contract, verifiers(), source_reader=lambda: authorized.copy())
# files is a dict[str, bytes] containing the production output at the two approved names.
report = host.verify(files, run_id="quote-001-attempt-1")
delivery = host.deliver(files, recipient_path, run_id="quote-001-attempt-1")
```

`make_sources` provides a synthetic approval and cost snapshot. A real application can construct these byte sources itself and re-read them and the pinned policy at delivery. Register the three rules from `verifiers()` with the runtime host. Use the service's trusted input and policy storage as the origin of the contract, readers and callbacks. Pass extra original documents as a source mapping when building the contract. Each is bound by its exact byte digest. In the example the application recomputes the current contract from its approved terms, compares its persisted copy and reads the four source files again.

| Source | Fields |
|---|---|
| `approval.json` object | `sku`, `cost_version`, `sales_location`, `offer_location`, `currency`, `unit`, `tax_basis`, `price_cents`, `quantity`, `minimum_margin_percent` |
| `costs.json` array of objects | `sku`, `version`, `currency`, `unit`, `tax_basis`, `cost_cents` |

The supported location values are `Sales!42` and `page 1, sole quote line`. The approved price uses `USD`, `each` and `pre-tax`. The cost must match those dimensions and the approved product and version. An empty cost array or missing mapping is inconclusive. Several records for the same approved product and version require review. A known incompatible cost basis is a rejection.

## Evidence and scope

1. The workbook reader resolves the Sales worksheet, reads the amount, quantity and total, independently evaluates `C42+4` and `D42*E42`, and checks their cached values and the Audit and chart caches. A fingerprint of the reviewed template covers every permitted member and masks only the six variable price, quantity and total cache or cell values. The byte-level template check rejects unknown members, changes to unrelated workbook content, ZIP metadata and trailing bytes.
2. The PDF reader extracts one complete page through Poppler and checks its price, quantity, currency and total against the approval. The fixed WORKBENCH PDF structure allows the four expected text lines and the corresponding deterministic page, font and cross-reference objects. Unreviewed PDF objects, appendices and trailers fail the template check.
3. The margin check compares `100 * (price_cents - cost_cents)` to `minimum_margin_percent * price_cents` using integers. Rounded percentages are for display. Each callback re-derives its expected payload from the pinned approval source and checks it against the contract row.

This verifier supports the reviewed WORKBENCH XLSX and PDF encodings. The ZIP comparison uses the local Python ZIP writer and zlib. Different compression output or serialization from another producer can require a separately reviewed template revision even if a spreadsheet displays the same content. The workbook check implements two formulas and a fixed sheet and chart layout. It performs neither workbook-wide recalculation nor arbitrary document redaction or secret scanning. The PDF check covers the bounded template and text extraction. Visual correctness is outside this contract. Source provenance and recipient permissions belong to the calling application.

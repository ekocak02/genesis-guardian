# Genesis Guardian

Decide whether a specific result is ready to deliver. Guardian evaluates the requirements an application approved before work began. It returns one decision card and the evidence for each check. A local reference host can publish the exact verified files.

A workbook and a PDF both quote 100 units at 21 USD each. The edit succeeded. At 15 USD unit cost, the gross margin is 28.57%. A contract requiring at least 30% must hold both files back. At 14.70 USD cost the quote meets the threshold exactly. At 14.71 USD it fails, even though rounding the percentage to one decimal place would show 30.0%.

## Try the delivery boundary

Use Python 3.11+ from this checkout. Core evaluation uses the standard library. The local publication example targets Linux. It creates a temporary private workspace, checks two versions of a file and publishes only the approved copy.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from genesis_guardian import sha
from genesis_guardian.host import Host

sources = {"approved": b"Deliver 100 units"}
contract = {
    "task": "dispatch-42", "version": 1, "authority": "operations",
    "date": "2026-12-16", "outputs": ["dispatch.txt"],
    "sources": {"approved": sha(sources["approved"])},
    "requirements": [
        {"id": "copy", "required": True, "severity": "critical",
         "verifier": "exact", "version": "1", "expected": "approved"}
    ],
}

def exact(rule, files, sources, run_id):
    same = files["dispatch.txt"] == sources[rule["expected"]]
    return {"status": "PASS" if same else "FAIL", "observed": same,
            "location": "dispatch.txt", "reason": "Compare approved bytes",
            "limitations": []}

host = Host(contract, {("exact", "1"): exact}, source_reader=lambda: sources)
with TemporaryDirectory() as directory:
    target = Path(directory) / "recipient"
    for attempt, content in [("first", b"Deliver 90 units"), ("second", b"Deliver 100 units")]:
        files = {"dispatch.txt": content}
        report = host.verify(files, run_id=attempt)
        print(report["card"])
        receipt = host.deliver(files, target, run_id=attempt)
        print("Delivered", receipt["delivered"])
        assert receipt["delivered"] == target.exists() == (attempt == "second")
    assert (target / "dispatch.txt").read_bytes() == sources["approved"]
```

## Integrate

1. Map the request to explicit requirements, the approved input revisions and the permitted output list. Resolve commercial ambiguities with the authorized party. An agent can propose a contract. The trusted application owns the approved copy.
2. Keep production files private. Supply trusted readers and a registry of checks selected by the host. Read evidence from the exact candidate bytes. Keep cost records and internal reports out of the recipient file set.
3. Show the decision card. Consult `checks` for the complete findings. A mandatory skipped check prevents acceptance. Optional omissions remain visible.
4. Ask the same host to deliver the same run. Check `delivered` before announcing success. A stale decision requires fresh verification. A failed write can leave an accepted decision with no delivery.

| Decision | Next action |
|---|---|
| ACCEPT | Request delivery of the verified snapshot |
| REJECT | Inspect the failed mandatory conditions |
| INCONCLUSIVE | Obtain the missing evidence |
| BLOCKED | Restore the required verifier or runtime |
| NEEDS_REVIEW | Resolve conflicting authoritative evidence |
| STALE | Recheck the current revisions |

[Contract and CLI](docs/contract.md) · [Host and single technical retry](docs/host.md) · [Agent instructions](SKILL.md)

The JSON CLI reads one trusted request on stdin. Use `python3 -m genesis_guardian validate` or `python3 -m genesis_guardian verify`. The wheel exposes the same commands through `genesis-guardian`. A successful CLI exit means the request was evaluated. Delivery requires an authorized application. Anyone can construct a plausible JSON report.

## Examples and limits

For a quick demonstration on Linux with Poppler, run these from the checkout. The first command identifies 47 affected products and exits with status 1. The second checks a workbook with a stale cached total, refreshes one cell and verifies all 1,000 products again. Neither command creates a delivery directory unless you supply `--destination` with a fresh path.

```sh
python3 -B -m examples.bulk margin-many
python3 -B -m examples.bulk stale-formula-cache --repair
```

| Scenario | What it checks |
|---|---|
| [Single quote](docs/tribunal.md) | A fixed WORKBENCH template, unit price, quantity, total, independent cost and margin |
| [Bulk quotes](docs/bulk.md) | A separate synthetic multi-page template, full SKU coverage, row values, shipping, totals and margin |
| [Software](docs/software.md) | A controlled Python fixture and required test outcomes bound to source revisions |

The package runs without Cortex, Senses, Hands, network access or a language model. Generating a new WORKBENCH example uses an optional Hands checkout and synthetic Glassbox inputs. Document checks use local Poppler tools. The supported templates have specific layouts. Extracted text alone cannot certify what a reader sees on screen. The software exercise is scoped to trusted synthetic fixtures.

## Development

```sh
python3 -B -m unittest discover -s tests -v
uv --offline --no-config build
```

The document tests require Poppler at `/usr/bin/pdftotext`. Inspect skips separately. The offline build expects a compatible uv build backend. Run the [delivery benchmark](benchmarks/README.md) with the optional producer checkout and synthetic inputs to compare all three decision methods. Examples, documentation and tests are included in the source archive. [MIT license](LICENSE)

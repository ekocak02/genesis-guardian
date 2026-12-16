# Decision protocol v1

The application approves the task, requirements, source revisions and output names before production. It resolves ambiguities and pins this exact contract. It registers each required verifier by name and version and selects the trusted evidence. The evaluator can detect changes relative to a binding. It cannot recover an omitted user request or authenticate the sender. Anyone with the JSON can recompute a hash. Keep reports private and use the [host](host.md) for delivery.

## Evaluate a request

Run these commands in the checkout. The installed entry point is `genesis-guardian`.

```sh
python3 -B -m genesis_guardian validate <<'JSON'
{
  "contract": {
    "task": "dispatch", "authority": "operations", "date": "2026-12-16",
    "version": 1, "outputs": ["report.txt"], "sources": {},
    "requirements": [
      {"id": "size", "required": true, "severity": "major",
       "verifier": "byte-count", "version": "1", "expected": 3}
    ]
  }
}
JSON
```

The following Python example builds a complete offline verification request and compares both entry points.

```python
import json
import subprocess
import sys
from genesis_guardian import digest, run, sha

contract = dict(
    task="dispatch", authority="operations", date="2026-12-16",
    version=1, outputs=["report.txt"], sources={},
    requirements=[dict(id="size", required=True, severity="major",
                       verifier="byte-count", version="1", expected=3)],
)
identity = run("validate", {"contract": contract})
assert identity == {"contract_hash": digest(contract)}

content = b"abc"
snapshot = dict(run_id="first", artifacts={"report.txt": sha(content)}, sources={})
run_binding = digest(identity | snapshot)
size = len(content)
row = dict(requirement="size", verifier="byte-count", version="1",
           binding=digest({"binding": run_binding, "requirement": "size"}), observed=size,
           status="PASS" if size == contract["requirements"][0]["expected"] else "FAIL",
           location="report.txt", reason="Counted all bytes", limitations=[])
request = dict(contract=contract, **snapshot, evidence=[row])
result = run("verify", request)
raw = subprocess.check_output([sys.executable, "-B", "-m", "genesis_guardian", "verify"],
                              input=json.dumps(request).encode())
assert json.loads(raw) == result
print(result["card"])
```

A well-formed request produces one JSON object on stdout and exit code 0 for **every** verdict. Invalid input raises `ValueError` in Python or yields a JSON error on stderr and exit code 2 in the CLI. No command reads a path, loads a verifier or publishes files.

## Input rules

The [Draft 2020-12 schema](contract.schema.json) describes the contract object. Its definitions also describe an evidence row and a source manifest. Use the evaluator for semantic checks such as distinct requirement IDs, exact verifier versions and valid calendar dates.

- Send a single UTF-8 JSON object. Every field shown above is mandatory. Extra fields are invalid. Objects have distinct string keys. Python callers supply plain JSON types and must detect duplicate keys before building a dictionary.
- The contract version must be the integer token `1`. Each verifier version is a string. Text fields must contain a non-whitespace character. Severity is `critical`, `major`, `minor` or `advisory`. Only the boolean `required` determines whether a check gates acceptance. At least one rule must be mandatory. Version 1 has no waiver status.
- Outputs are one or more distinct direct filenames. Dots alone (`.`, `..`), separators, colons and control characters are invalid. Sources are logical IDs. Use an empty source map only for a self-contained check.
- Hash bytes with SHA-256 and encode as 64 lowercase hexadecimal digits. For JSON, hash the UTF-8 encoding of `json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)`. Array order matters. Use explicit decimal strings or integer minor units for exact quantities. The CLI rejects non-finite numbers and decimal tokens whose numeric value changes when converted to a float and printed. Python receives already parsed numbers.
- Assign a fresh run ID for each attempt. The report binding is the digest of the object containing exactly `contract_hash`, `run_id`, `artifacts` and `sources`. The last two maps describe the actual bytes used. Compute each evidence binding as `digest({"binding": run_binding, "requirement": rule["id"]})`. Renaming another rule’s row or supplying the run binding alone makes the row stale. Duplicate rows, unknown IDs and mismatched verifier names or versions are invalid.
- The registered verifier interprets `expected`, measures `observed` and decides the status. Both values may have any JSON shape. A limitation that prevents verification must be reflected in the status. A limitation string alone is informational.

## Reading results

The first matching condition wins. Only mandatory checks participate in the decision. Optional results stay visible.

| Condition | Verdict |
| --- | --- |
| Changed source manifest, mandatory binding mismatch or STALE | STALE |
| Missing or extra output name, or FAIL | REJECT |
| CONFLICT | NEEDS_REVIEW |
| ERROR | BLOCKED |
| SKIPPED, UNKNOWN or missing evidence | INCONCLUSIVE |
| Exact scope and all mandatory checks PASS | ACCEPT |

The report includes the task, run ID, contract hash, binding, expected output names, actual manifests, scope issues and complete checks in contract order. Missing observations have status UNKNOWN and null location. An outdated row retains its original status in `reported_status`. The card summarizes the count, scope and up to five check details, prioritizing mandatory findings. Each line is capped at 300 characters. Inspect `checks` and `issues` for full details. ACCEPT applies to that snapshot only. Consult the host receipt to establish whether delivery succeeded.

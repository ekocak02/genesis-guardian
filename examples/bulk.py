"""Run with python -m examples.bulk [case] from the repository root."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from genesis_guardian.bulk import make_contract, verifiers
from genesis_guardian.host import Host

from .bulk_fixture import CASES, files, repair_cached_total, sources


def _refresh_cache(candidate, report):
    check = next(check for check in report["checks"] if check["id"] == "bulk-cache")
    if check["observed"]["affected"] != ["SKU0500"]:
        raise ValueError("The cache repair is only authorized for SKU0500")
    return candidate | {"quote.xlsx": repair_cached_total(candidate["quote.xlsx"], "SKU0500")}


def run_case(case="valid", *, repair=False, destination=None):
    """Verify a case and optionally send accepted quotes to a new local directory."""
    contract = make_contract(sources(), task="Synthetic 1,000-product quote")
    run_id = f"bulk-{case}"
    candidate = files(case)
    destination = Path(destination) if destination is not None else None
    staging_parent = destination.parent if destination is not None else None
    with TemporaryDirectory(prefix=".guardian-example-", dir=staging_parent) as staging:
        host = Host(contract, verifiers(), source_reader=sources, staging_root=staging)
        if repair:
            report, candidate = host.verify_with_repair(
                candidate, run_id=run_id, repair=_refresh_cache,
                allowed={"bulk-cache"}, protected={"quote.pdf"},
            )
        else:
            report = host.verify(candidate, run_id=run_id)
        delivery = None
        if destination is not None:
            delivery = host.deliver(candidate, destination, run_id=report["run_id"])
    return {"report": report, "delivery": delivery}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES, nargs="?", default="valid")
    parser.add_argument("--repair", action="store_true", help="Allow one cache refresh for SKU0500")
    parser.add_argument("--destination", type=Path, help="New directory for accepted quote files")
    parser.add_argument("--json", action="store_true", help="Print the full report and delivery result")
    args = parser.parse_args()
    result = run_case(args.case, repair=args.repair, destination=args.destination)
    report, delivery = result["report"], result["delivery"]
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(report["card"])
        if delivery is not None:
            print(f'Delivery | {delivery["reason"]}')
    return int(report["verdict"] != "ACCEPT" or (delivery is not None and not delivery["delivered"]))


if __name__ == "__main__":
    raise SystemExit(main())

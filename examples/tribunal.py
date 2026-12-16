"""Generate a private Glassbox WORKBENCH and deliver a verified single-item quotation."""

import argparse
import json
from pathlib import Path

from genesis_guardian.tribunal import APPROVAL, COSTS, OUTPUTS, make_contract, make_sources, verifiers


_GLASSBOX = {
    "glassbox-sales.xlsx": "before/sales.xlsx",
    "glassbox-offer.pdf": "before/offer.pdf",
    "web-earlier.html": "before/prices.html",
    "web-current.html": "after/prices.html",
}


def load_glassbox(fixtures: Path) -> dict[str, bytes]:
    """Read the four archived source files without modifying them."""
    snapshots = {}
    for name, relative in _GLASSBOX.items():
        path = Path(fixtures) / relative
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 65536:
            raise ValueError(f"Expected an archived Glassbox source file at {relative}")
        snapshots[name] = path.read_bytes()
    return snapshots


def build_workbench(fixtures: Path, private_directory: Path, *, price_usd: int = 21):
    """Create the five WORKBENCH outputs and receipt in a new private directory."""
    from hashlib import sha256

    from genesis_hands.core import Engine
    from glassbox_workbench import GlassboxWorkbench

    original = load_glassbox(fixtures)
    producer = GlassboxWorkbench(price_usd)
    private_directory = Path(private_directory)
    private_directory.mkdir(mode=0o700)
    input_path = private_directory / "inputs"
    input_path.mkdir(mode=0o700)
    for name, raw in original.items():
        (input_path / name).write_bytes(raw)
    engine = Engine(private_directory, providers=[producer], allow_new=True)
    plan = engine.preview({
        "key": "tribunal-workbench", "target": "workbench", "provider": producer.name,
        "inputs": {name: f"inputs/{name}" for name in original},
        "params": {"target": "Sales!C42", "template": "reviewed-workbench-template",
                   "approved_unit_price_usd": price_usd,
                   "source_revisions": {name: sha256(raw).hexdigest() for name, raw in original.items()}},
    })
    workbench = private_directory / "workbench"
    if workbench.exists():
        raise RuntimeError("WORKBENCH preview created an output directory.")
    receipt = engine.apply(plan)
    if receipt["status"] != "completed" or load_glassbox(fixtures) != original:
        raise RuntimeError("WORKBENCH generation or source preservation failed.")
    if any((input_path / name).read_bytes() != raw for name, raw in original.items()):
        raise RuntimeError("A staged Glassbox source was changed.")
    (private_directory / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return {name: (workbench / name).read_bytes() for name in OUTPUTS}, receipt


def main():
    from genesis_guardian.host import Host

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, required=True, help="Archived Glassbox sources")
    parser.add_argument("--private", type=Path, required=True, help="New application-owned directory")
    parser.add_argument("--recipient", type=Path, required=True, help="New recipient directory")
    parser.add_argument("--cost-cents", type=int, default=1470, help="Synthetic approved USD unit cost")
    parser.add_argument("--price-usd", type=int, default=21, help="Synthetic approved whole-dollar price")
    args = parser.parse_args()
    if args.private.resolve() == args.recipient.resolve() or args.private.resolve() in args.recipient.resolve().parents:
        parser.error("Choose a separate recipient directory outside the private directory.")
    args.private.mkdir(mode=0o700)
    authority = args.private / "authority"
    authority.mkdir(mode=0o700)
    pinned = make_sources(cost_cents=args.cost_cents, price_cents=args.price_usd * 100,
                          extra_sources=load_glassbox(args.fixtures))
    for name in (APPROVAL, COSTS):
        (authority / name).write_bytes(pinned[name])

    def read_sources():
        return load_glassbox(args.fixtures) | {
            name: (authority / name).read_bytes() for name in (APPROVAL, COSTS)
        }

    contract = make_contract(pinned, task="tribunal-example")
    policy = authority / "contract.json"
    policy.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
    def read_contract():
        stored = json.loads(policy.read_text(encoding="utf-8"))
        if stored != contract:
            return stored
        return make_contract(read_sources(), task=contract["task"])

    host = Host(contract, verifiers(), source_reader=read_sources,
                contract_reader=read_contract, staging_root=args.private)
    files, _receipt = build_workbench(args.fixtures, args.private / "producer", price_usd=args.price_usd)
    decision = host.verify(files, run_id="example")
    delivery = host.deliver(files, args.recipient, run_id="example")
    result = {"decision": decision, "delivery": delivery}
    (authority / "decision.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(decision["card"])
    print(f"Delivered: {delivery['delivered']}")
    return 0 if delivery["delivered"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

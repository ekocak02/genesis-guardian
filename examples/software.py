"""Verify and deliver a synthetic Python app with the trusted local host."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from genesis_guardian import sha
from genesis_guardian.host import Host
from genesis_guardian.software import (
    APPLICATION,
    make_contract,
    sample_files,
    sample_sources,
    verifiers,
)


def main():
    sources = sample_sources()
    contract = make_contract(sources, task="example.synthetic-pricing")
    results = {}
    with TemporaryDirectory(prefix="guardian-software-example-") as directory:
        workspace = Path(directory)
        private = workspace / "private"
        recipient = workspace / "recipient"
        private.mkdir(mode=0o700)
        recipient.mkdir()
        host = Host(contract, verifiers(), source_reader=lambda: sources, staging_root=private)
        for case, broken, expected in [("broken", True, "REJECT"), ("correct", False, "ACCEPT")]:
            files = sample_files(broken=broken)
            destination = recipient / case
            report = host.verify(files, run_id=case)
            delivery = host.deliver(files, destination, run_id=case)
            visible = {file.name: sha(file.read_bytes()) for file in destination.glob("*")}
            expected_visible = {APPLICATION: sha(files[APPLICATION])} if expected == "ACCEPT" else {}
            if (report["verdict"] != expected or delivery["delivered"] != (expected == "ACCEPT")
                    or visible != expected_visible):
                raise RuntimeError(f"Unexpected verification or delivery outcome for {case}")
            results[case] = {
                "verification": report,
                "delivery": delivery,
                "visible_files": visible,
            }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

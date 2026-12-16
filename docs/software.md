# Verifying a Python delivery with unittest

The software example tests a small synthetic pricing app. Run the example and its tests from the project root on Linux with Python 3.11 or newer.

```sh
python3 -B -m examples.software
python3 -B -m unittest discover -s tests -p test_software.py -v
```

The example runs the same pinned test against two application revisions. The deliberately broken revision produces `REJECT`. Its recipient directory stays absent. The correct revision produces `ACCEPT`. The host publishes only `app.py`, with the same SHA-256 digest as the verified bytes. Each run uses temporary directories that the example removes on exit.

The trusted application obtains the test module and runner with `sample_sources()` and pins their byte hashes with `make_contract(sources, task=...)`. It registers `verifiers()` and supplies its trusted `source_reader` to `Host`. The verifier stages only the embedded application, unittest module, and runner. Python runs in a fresh private directory with isolated mode, site imports and bytecode writes disabled, an empty environment, and a five-second timeout. The application supplies the local Python interpreter used by this process. This setup exercises a fixed synthetic project with trusted code. Applications that test third-party code need their own execution isolation.

The verifier reads the runner's structured receipt from its own child process. The receipt records the run identifier, a fresh invocation token, the digests of the three staged files, and unittest events. The verifier compares those digests with the staged bytes and checks that the files stay byte-identical through execution. A successful verdict requires one start and one actual success for `test_demo.Demo.test_total`, plus a successful process result. The host binds that evidence to the contract, the run, the artifact manifest, and the source manifest. At publication it checks that the application, tests, and runner still match the approved versions.

| Observation | Verification verdict |
| --- | --- |
| Required test succeeds once | `ACCEPT` |
| Required test was skipped, was undiscovered, or had an expected failure | `INCONCLUSIVE` |
| Zero tests ran | `INCONCLUSIVE` |
| A unittest assertion failed | `REJECT` |
| A test errored or the runner timed out | `BLOCKED` |
| Previously verified application or source bytes changed, or the receipt came from another run | `STALE` |

An optional skip still permits acceptance when the required test passes and the suite succeeds. The reported coverage covers the examples expressed in the pinned tests. The deliberately broken revision shows that the required assertion catches one known pricing fault.

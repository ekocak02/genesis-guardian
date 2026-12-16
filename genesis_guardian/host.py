"""Trusted single-process application boundary for local Linux delivery."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import ctypes
import os
from pathlib import Path
import stat
import tempfile
import threading

from .core import digest, run, sha


class ApprovalRequired(ValueError):
    """Unresolved material questions supplied by the application before work."""

    def __init__(self, pending):
        self.questions = tuple(dict.fromkeys(pending))
        super().__init__("Approval required: " + " | ".join(self.questions))


def _snapshot(files):
    if type(files) is not dict:
        raise ValueError("Expected a file dictionary")
    result = files.copy()
    if any(type(k) is not str or type(v) is not bytes for k, v in result.items()):
        raise ValueError("Expected names and immutable bytes")
    return result


def _manifest(files):
    return {name: sha(data) for name, data in files.items()}


def _publish(payload, destination):
    """Atomic visibility and collision check are one kernel operation."""
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError("renameat2 unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                       ctypes.c_uint]
    at_fdcwd, noreplace = -100, 1
    if rename(at_fdcwd, os.fsencode(payload), at_fdcwd, os.fsencode(destination), noreplace):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _stage(parent, files):
    payload = parent / "payload"
    payload.mkdir(mode=0o700)
    for name, data in files.items():
        with (payload / name).open("xb") as stream:
            if stream.write(data) != len(data):
                raise OSError("Short write")
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
    payload.chmod(0o755)
    if {p.name: p.read_bytes() for p in payload.iterdir()} != files:
        raise OSError("Staged copy mismatch")
    return payload


class Host:
    """One pinned contract, trusted readers and at most one live authorization."""

    def __init__(self, contract, verifiers, *, source_reader, pending=(),
                 contract_reader=None, source_lock=None, staging_root=None):
        unresolved = tuple(pending)
        if unresolved:
            raise ApprovalRequired(unresolved)
        self._contract = deepcopy(contract)
        self._hash = run("validate", {"contract": self._contract})["contract_hash"]
        self._registry = dict(verifiers)
        for rule in self._contract["requirements"]:
            key = rule["verifier"], rule["version"]
            if rule["required"] and not callable(self._registry.get(key)):
                raise ValueError(f"Unregistered verifier {key}")
        if not callable(source_reader) or (contract_reader is not None and not callable(contract_reader)):
            raise ValueError("Expected trusted readers")
        self._reader = source_reader
        self._policy = contract_reader
        self._guard = source_lock if source_lock is not None else nullcontext()
        self._root = Path(staging_root) if staging_root is not None else None
        self._lock = threading.RLock()
        self._busy = False
        self._pid = os.getpid()
        self._accepted = None

    @contextmanager
    def _operation(self):
        if self._pid != os.getpid():
            raise RuntimeError("Host belongs to a different process")
        with self._lock:
            if self._busy:
                raise RuntimeError("Recursive host operation")
            self._busy = True
            try:
                yield
            finally:
                self._busy = False

    def _current(self):
        return self._policy is None or digest(self._policy()) == self._hash

    def _observe(self, rule, files, sources, run_id, binding):
        key = rule["verifier"], rule["version"]
        try:
            callback = self._registry[key]
            row = deepcopy(callback(deepcopy(rule), files.copy(), sources.copy(), run_id))
            if type(row) is not dict or row.keys() != {
                    "status", "observed", "reason", "location", "limitations"}:
                raise ValueError("Invalid verifier result")
            digest(row)
        except Exception as exc:
            row = dict(status="ERROR", observed=None, reason=f"Verifier failed ({type(exc).__name__})",
                       location="host", limitations=["No reliable observation"])
        return dict(row, requirement=rule["id"], verifier=key[0], version=key[1],
                    binding=digest({"binding": binding, "requirement": rule["id"]}))

    def _verify(self, files, run_id):
        self._accepted = None
        with self._guard:
            sources = _snapshot(self._reader())
            current = self._current()
        data = dict(contract=self._contract, run_id=run_id, artifacts=_manifest(files),
                    sources=_manifest(sources), evidence=[])
        baseline = run("verify", data)
        if not current:
            baseline.update(verdict="STALE", card="STALE | Contract changed")
            baseline["issues"].append("Contract changed")
            return baseline
        if baseline["issues"]:
            return baseline
        for rule in self._contract["requirements"]:
            data["evidence"].append(self._observe(rule, files, sources, run_id, baseline["binding"]))
        try:
            report = run("verify", data)
        except ValueError:
            # Isolate malformed rows without discarding other failures.
            for row in data["evidence"]:
                try:
                    run("verify", data | {"evidence": [row]})
                except ValueError:
                    row.update(status="ERROR", observed=None, location="host",
                               reason="Invalid verifier result", limitations=["Invalid evidence"])
            report = run("verify", data)
        if report["verdict"] == "ACCEPT":
            self._accepted = (run_id, files, report["binding"])
        return report

    def verify(self, files, *, run_id):
        with self._operation():
            self._accepted = None
            return self._verify(_snapshot(files), run_id)

    def verify_with_repair(self, files, *, run_id, repair, allowed, protected=()):
        """Run at most one explicitly authorized repair, then verify from scratch."""
        with self._operation():
            self._accepted = None
            original = _snapshot(files)
            allowed, protected = set(allowed), set(protected)
            report = self._verify(original, run_id)
            failures = [r for r in report["checks"] if r["required"] and r["status"] != "PASS"]
            if (report["verdict"] != "REJECT" or report["issues"] or not failures or
                    any(r["status"] != "FAIL" or r["id"] not in allowed for r in failures)):
                return report, original.copy()
            if not protected <= original.keys():
                raise ValueError("Unknown protected file")
            with self._guard:
                if not self._current() or _manifest(_snapshot(self._reader())) != self._contract["sources"]:
                    report.update(verdict="STALE", card="STALE | Inputs changed before repair")
                    return report, original.copy()
            revised = _snapshot(repair(original.copy(), deepcopy(report)))
            if any(revised.get(name) != original[name] for name in protected):
                raise ValueError("Repair changed a protected file")
            final = self._verify(revised, run_id + "-repair")
            final["repair_history"] = [report]
            return final, revised.copy()

    def deliver(self, files, destination, *, run_id):
        """Publish the stored immutable copy once, retaining authority on I/O failure."""
        with self._operation():
            if self._accepted is None:
                return dict(verdict="BLOCKED", delivered=False, reason="No active acceptance")
            accepted_id, snapshot, binding = self._accepted
            self._accepted = None
            result = dict(verdict="STALE", delivered=False, reason="Inputs changed",
                          run_id=accepted_id, binding=binding)
            if type(run_id) is not str or run_id != accepted_id or _snapshot(files) != snapshot:
                return result
            destination = Path(destination).absolute()
            try:
                parent = self._root or destination.parent
                info = parent.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077):
                    raise PermissionError("Private staging root required")
                with tempfile.TemporaryDirectory(dir=parent, prefix=".guardian-") as tmp:
                    payload = _stage(Path(tmp), snapshot)
                    with self._guard:
                        try:
                            if (not self._current() or
                                    _manifest(_snapshot(self._reader())) != self._contract["sources"] or
                                    _snapshot(files) != snapshot):
                                return result
                        except Exception:
                            return result | dict(verdict="BLOCKED", reason="Cannot refresh inputs")
                        _publish(payload, destination)
                        result.update(verdict="ACCEPT", delivered=True, reason="Published")
            except OSError as exc:
                if result["delivered"]:
                    return result | dict(reason="Published, staging cleanup failed")
                self._accepted = (accepted_id, snapshot, binding)
                return result | dict(verdict="ACCEPT", reason=f"Delivery failed ({type(exc).__name__})")
            return result

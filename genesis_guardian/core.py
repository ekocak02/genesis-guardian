"""Deterministic offline evaluation of a trusted application's evidence."""
import hashlib
import json
import re
import unicodedata
from datetime import date


_PRIORITY = (
    ("STALE", "STALE"),
    ("FAIL", "REJECT"),
    ("CONFLICT", "NEEDS_REVIEW"),
    ("ERROR", "BLOCKED"),
    ("SKIPPED", "INCONCLUSIVE"),
    ("UNKNOWN", "INCONCLUSIVE"),
    ("PASS", "ACCEPT"),
)
_STATUSES = dict(_PRIORITY)


def sha(data: bytes) -> str:
    if type(data) is not bytes:
        raise ValueError("expected bytes")
    return hashlib.sha256(data).hexdigest()


def _json_types(obj):
    # The standard encoder coerces tuples and integer keys silently.
    if type(obj) is dict:
        for key, value in obj.items():
            if type(key) is not str:
                raise ValueError("expected string key")
            _json_types(value)
    elif type(obj) is list:
        for value in obj:
            _json_types(value)
    elif type(obj) not in (type(None), bool, int, float, str):
        raise ValueError("expected a JSON value")


def _canonical(obj):
    try:
        _json_types(obj)
        return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
    except RecursionError as exc:
        raise ValueError("cyclic or deeply nested input") from exc


def digest(obj) -> str:
    return sha(_canonical(obj))


def _fields(obj, names):
    if type(obj) is not dict or obj.keys() != set(names.split()):
        raise ValueError(f"expected exactly these fields: {names}")


def _text(value, field):
    if type(value) is not str or not value.strip():
        raise ValueError(f"expected nonblank string for {field}")


def _list(value, field):
    if type(value) is not list:
        raise ValueError(f"expected array for {field}")
    return value


def _filename(name):
    _text(name, "filename")
    if (name in (".", "..") or any(c in "/\\:" or unicodedata.category(c) == "Cc"
                                  for c in name)):
        raise ValueError("expected direct filename")


def _hash(value):
    if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("expected lowercase SHA-256 hex")


def _manifest(values, *, outputs=False):
    if type(values) is not dict:
        raise ValueError("expected manifest object")
    for name, value in values.items():
        if outputs:
            _filename(name)
        else:
            _text(name, "source")
        _hash(value)


def _requirements(contract):
    _fields(contract, "task version authority date outputs sources requirements")
    if type(contract["version"]) is not int or contract["version"] != 1:
        raise ValueError("unsupported contract version")
    for field in ("task", "authority", "date"):
        _text(contract[field], field)
    day = contract["date"]
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("expected YYYY-MM-DD")
    _manifest(contract["sources"])
    outputs = _list(contract["outputs"], "outputs")
    for name in outputs:
        _filename(name)
    if not outputs or len(outputs) != len(set(outputs)):
        raise ValueError("expected nonempty unique outputs")
    rules = {}
    for rule in _list(contract["requirements"], "requirements"):
        _fields(rule, "id required severity verifier version expected")
        for field in ("id", "severity", "verifier", "version"):
            _text(rule[field], field)
        if rule["severity"] not in ("critical", "major", "minor", "advisory"):
            raise ValueError("unknown severity")
        if type(rule["required"]) is not bool or rule["id"] in rules:
            raise ValueError("expected boolean required flag and unique requirement id")
        rules[rule["id"]] = rule
    if not any(rule["required"] for rule in rules.values()):
        raise ValueError("expected at least one mandatory requirement")
    return rules


def _evidence(rows, rules):
    indexed = {}
    for row in _list(rows, "evidence"):
        _fields(row, "requirement verifier version binding status observed location reason limitations")
        for field in ("requirement", "status", "location", "reason"):
            _text(row[field], field)
        key = row["requirement"]
        if key not in rules or key in indexed:
            raise ValueError("unknown or duplicate evidence requirement")
        if any(row[k] != rules[key][k] for k in ("verifier", "version")):
            raise ValueError("unapproved verifier or version")
        _hash(row["binding"])
        if row["status"] not in _STATUSES:
            raise ValueError("unknown evidence status")
        for item in _list(row["limitations"], "limitations"):
            _text(item, "limitation")
        indexed[key] = row
    return indexed


def _check(rule, row, binding):
    result = dict(rule)
    if row is None:
        result.update(status="UNKNOWN", observed=None, reason="Missing evidence",
                      location=None, limitations=[])
    else:
        result.update(row)
        if row["binding"] != digest({"binding": binding, "requirement": rule["id"]}):
            result.update(status="STALE", reported_status=row["status"],
                          reason="Evidence binding changed. " + row["reason"])
    return result


def _quote(value):
    # Escape invisible controls, including bidi overrides and line separators.
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return "".join(c if c.isprintable() else json.dumps(c)[1:-1] for c in raw)


def _card(report):
    checks = report["checks"]
    required = [c for c in checks if c["required"]]
    passed = sum(c["status"] == "PASS" for c in required)
    lines = [
        f'{report["verdict"]} | task {_quote(report["task"])} | run {_quote(report["run_id"])}',
        f'{passed}/{len(required)} required passed | files {_quote(report["outputs"])}',
        *report["issues"],
    ]
    details = [c for c in checks if c["status"] != "PASS" or c["limitations"]]
    details.sort(key=lambda c: (not c["required"], list(_STATUSES).index(c["status"])))
    for check in details[:5]:
        kind = "required" if check["required"] else "optional"
        lines.append(f'{kind} {_quote(check["id"])} {check["status"]} at '
                     f'{_quote(check["location"])}: {_quote(check["reason"])}'
                     + (f' | {_quote(check["limitations"])}' if check["limitations"] else ""))
    if len(details) > 5:
        lines.append(f"{len(details) - 5} more in checks")
    return "\n".join(line if len(line) <= 300 else line[:297] + "..." for line in lines)


def run(command: str, data: dict) -> dict:
    """Evaluate a complete snapshot. No report grants delivery authority."""
    if command not in ("validate", "verify"):
        raise ValueError("expected validate or verify")
    data = json.loads(_canonical(data))
    _fields(data, "contract" if command == "validate" else "contract run_id artifacts sources evidence")
    contract = data["contract"]
    rules = _requirements(contract)
    report = {"contract_hash": digest(contract)}
    if command == "validate":
        return report

    _text(data["run_id"], "run_id")
    _manifest(data["artifacts"], outputs=True)
    _manifest(data["sources"])
    rows = _evidence(data["evidence"], rules)
    report.update({k: data[k] for k in ("run_id", "artifacts", "sources")})
    binding = digest(report)
    checks = [_check(rule, rows.get(key), binding) for key, rule in rules.items()]
    statuses = {c["status"] for c in checks if c["required"]}
    issues = []
    if data["sources"] != contract["sources"]:
        statuses.add("STALE")
        issues.append("Source manifest changed")
    outputs = contract["outputs"]
    for label, names in (("Missing", set(outputs) - data["artifacts"].keys()),
                         ("Unexpected", data["artifacts"].keys() - set(outputs))):
        if names:
            statuses.add("FAIL")
            issues.append(f"{label} files: {_quote(sorted(names))}")
    verdict = next(v for s, v in _PRIORITY if s in statuses)
    report.update(task=contract["task"], binding=binding, checks=checks, issues=issues,
                  outputs=outputs, verdict=verdict)
    report["card"] = _card(report)
    return report

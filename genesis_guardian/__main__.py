"""One UTF-8 JSON request on standard input."""
from decimal import Decimal, InvalidOperation
import json
import sys

from .core import run


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _number(raw):
    value = float(raw)
    try:
        if Decimal(raw) == Decimal(str(value)):
            return value
    except InvalidOperation:
        pass
    raise ValueError("number cannot round-trip as a JSON float")


def main():
    try:
        if len(sys.argv) != 2:
            raise ValueError("expected validate or verify")
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"),
                             object_pairs_hook=_unique, parse_float=_number)
        response = run(sys.argv[1], request)
        print(json.dumps(response, allow_nan=False, sort_keys=True))
    except (ValueError, RecursionError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""JSON-in / JSON-out interface for scripting."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .ledger import Ledger, LedgerError


def _read(path):
    if path == "-":
        return json.load(sys.stdin)
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prospective forecast accountability")
    parser.add_argument("--db", required=True, help="Local SQLite ledger path")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("freeze", "settle"):
        command = sub.add_parser(name)
        command.add_argument("--json", required=True, help="JSON file or - for stdin")
    verify = sub.add_parser("verify")
    verify.add_argument("--checkpoint", help="Independent checkpoint JSON file")
    report = sub.add_parser("report")
    report.add_argument("--bins", type=int, default=10)
    compare = sub.add_parser("compare")
    compare.add_argument("model_a")
    compare.add_argument("model_b")
    args = parser.parse_args(argv)
    try:
        data = _read(args.json) if args.command in {"freeze", "settle"} else None
        with Ledger(args.db, create=args.command == "freeze") as ledger:
            if args.command == "freeze":
                result = ledger.freeze(**data)
            elif args.command == "settle":
                result = ledger.settle(**data)
            elif args.command == "verify":
                result = ledger.verify(checkpoint=_read(args.checkpoint) if args.checkpoint else None)
            elif args.command == "report":
                result = ledger.report(bins=args.bins)
            else:
                result = ledger.compare(args.model_a, args.model_b)
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (LedgerError, OSError, sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        print(f"openlab-verify: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

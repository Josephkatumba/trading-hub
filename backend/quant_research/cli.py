"""QUANT command line (run from backend/).

    python -m quant_research.cli status
    python -m quant_research.cli register QX-VOL-1 [...]|all     lock specifications before any run
    python -m quant_research.cli run      QX-VOL-1 [...]|all     one run per registered specification
    python -m quant_research.cli verify   QX-VOL-1 [...]|all     recompute and compare with the record
    python -m quant_research.cli confirm  QX-VOL-1               forward test, once 60 new days exist
    python -m quant_research.cli diagnostics                     refresh the laboratory views
"""
from __future__ import annotations

import argparse
import sys

from quant_research import registry, runner


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="quant_research")
    ap.add_argument("command", choices=("status", "register", "run", "verify", "confirm", "diagnostics"))
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    reg, specs = registry.QuantRegistry(), registry.specs()
    if args.command == "diagnostics":
        from quant_research import diagnostics
        print(diagnostics.refresh(args.workers))
        return 0
    if args.command == "status":
        for i in specs:
            s = reg.state(i) or {}
            print(f"{i:10} {s.get('verdict') or s.get('status', 'not registered'):14} {s.get('summary', '')}")
        return 0
    ids = list(specs) if args.ids == ["all"] else args.ids
    if not ids or set(ids) - set(specs):
        ap.error("name known experiment ids, or 'all'")
    ok = True
    for i in ids:
        if args.command == "register":
            e = runner.register(specs[i], reg)
            print(i, "registered", e["hash"][:12], "prior matches", e["dedupe"]["matches"])
        elif args.command == "run":
            doc = runner.run(specs[i], reg, args.workers)
            print(i, doc["result"]["status"], f"{doc['provenance']['seconds']}s", runner.summarise(specs[i], doc["result"]))
        elif args.command == "verify":
            check = runner.verify(specs[i], reg, args.workers)
            ok &= check["reproduced"] and check["file_intact"] and check["spec_unchanged"]
            print(check)
        else:
            print(runner.confirm(specs[i], reg))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

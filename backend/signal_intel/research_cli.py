"""Edge-research command line: registry, dedupe and Obsidian sync.

    python -m signal_intel.research_cli status
    python -m signal_intel.research_cli dedupe H-G1            # prior work that matches the spec
    python -m signal_intel.research_cli queue H-X1             # record an idea
    python -m signal_intel.research_cli withdraw H-S1          # uses the spec's status_reason / duplicates
    python -m signal_intel.research_cli preregister H-G1       # freezes the spec hash (uses its novelty text)
    python -m signal_intel.research_cli sync --vault "<vault>/03 Trading & Markets/TradeDen Research"

Every write goes to the append-only registry store; `sync` writes summaries into the vault folder only.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import json
import sys

from signal_intel import dedupe, obsidian, registry


def _report(spec, reg):
    return dedupe.report(spec, dedupe.build_index(registry_states=[s for s in reg.states() if s]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signal_intel.research_cli")
    parser.add_argument("command", choices=("status", "dedupe", "queue", "withdraw", "preregister", "sync",
                                                   "seal", "seal-audit", "sealed"))
    parser.add_argument("id", nargs="?")
    parser.add_argument("--vault")
    parser.add_argument("--folder", help="seal: the fetched folder to seal (its manifest is fingerprinted)")
    parser.add_argument("--note", default="")
    args = parser.parse_args(argv)
    reg = registry.Registry()

    if args.command == "status":
        for s in reg.states():
            print(f"{s['id']:6} {s.get('verdict') or s['status']:14} {s.get('hash', '')[:12]:12} {s.get('title', '')}")
        print("configurations evaluated in this registry:", registry.total_configs(reg))
        return 0
    if args.command == "sync":
        folder = obsidian.research_folder(args.vault)
        specs = registry.all_specs()
        states = {s["id"]: s for s in reg.states() if s}
        reports = {sp["id"]: _report(sp, reg) for sp in specs}
        for note, result in obsidian.sync(folder, specs, states, reports).items():
            print(f"{result:9} {note}")
        return 0

    if args.command in ("seal", "seal-audit", "sealed"):
        from signal_intel import sealed
        store = sealed.SealedStore(registry=reg)
        if args.command == "sealed":
            print(json.dumps([e for e in store.events() if e["event"] in ("seal", "open")], indent=1))
            return 0
        if not args.id:
            parser.error(f"{args.command} needs a dataset id")
        if args.command == "seal":
            if not args.folder:
                parser.error("seal needs --folder")
            e = store.seal(args.id, Path(args.folder), args.note)
            print(f"sealed {args.id}: {len(e['symbols'])} symbols, groups {e['groups']}, fingerprint {e['fingerprint'][:16]}")
            return 0
        print(json.dumps(store.structure_audit(args.id), indent=1, default=str))
        return 0

    if not args.id:
        parser.error("this command needs a hypothesis id")
    spec = registry.load_spec(args.id)
    if args.command == "dedupe":
        r = _report(spec, reg)
        print(json.dumps({k: r[k] for k in ("concepts", "instruments", "by_source", "prior_trials_matched")}, indent=1))
        for m in r["matches"][:15]:
            print(f"  {m['score']} {m['ref']:58} {m['period']:28} {m['verdict'][:60]}")
        return 0
    if args.command == "queue":
        print(reg.queue(spec))
        return 0
    if args.command == "withdraw":
        print(reg.withdraw(spec, spec.get("status_reason") or "", spec.get("duplicates") or ()))
        return 0
    if args.command == "preregister":
        if not reg.state(spec["id"]):
            reg.queue(spec)
        event = reg.preregister(spec, _report(spec, reg), spec.get("novelty") or "")
        print(f"pre-registered {spec['id']} hash {event['hash']} ({event['dedupe']['matches']} prior matches)")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

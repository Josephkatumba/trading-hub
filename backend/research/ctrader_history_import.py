"""Import a TradeDen History Export (cTrader desktop cBot, data only) into a sealable research folder.

    python -m research.ctrader_history_import "<Documents>/TradeDenScalper/history/<RUN>"            # convert + structure summary
    python -m research.ctrader_history_import "<...>/<RUN>" --seal ctrader-pre2022 --note "..."      # also seal it

It never computes or prints returns: only bar counts, first/last bar, duplicates, order and OHLC validity,
so looking at the output does not spend the data. Bars at or after 2022-01-01 are dropped (the 2022-2024
presample is spent and must not leak in). The output matches the MT5 presample cache layout that
signal_intel.sealed.open_bars reads: <SYMBOL>_<TF>.json.gz (list of bars) + manifest.json.

cTrader trendbars carry no spread: `spread` is written as 0.0, so research costs fall back to the live
spread floors (research.edge_* use max(recorded spread, floor)). Symbol meta (point, contract size, swaps)
is taken from the research cache's symbol meta (same broker, IC Markets).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

UTC = timezone.utc
CUTOFF = datetime(2022, 1, 1, tzinfo=UTC).timestamp()
NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[1] / "data" / "research"


def broker_time(utc: float) -> float:
    """MT5 'time' convention used by the cache (New York + 7 h), kept for layout compatibility."""
    d = datetime.fromtimestamp(utc, UTC)
    return utc + (d.astimezone(NY).utcoffset() or timedelta()).total_seconds() + 7 * 3600


def read_csv(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            utc = datetime.fromisoformat(r["t_utc"].replace("Z", "+00:00")).timestamp()
            if utc >= CUTOFF:
                continue
            rows.append({"time": broker_time(utc), "utc": utc, "open": float(r["open"]), "high": float(r["high"]),
                         "low": float(r["low"]), "close": float(r["close"]), "tick_volume": int(float(r["tick_volume"])),
                         "spread": 0.0})
    return rows


def structure(rows: list[dict[str, Any]], seconds: int) -> dict[str, Any]:
    ts = [r["utc"] for r in rows]
    gaps = sum(1 for a, b in zip(ts, ts[1:]) if b - a > seconds)
    return {"bars": len(rows),
            "first": datetime.fromtimestamp(ts[0], UTC).isoformat() if ts else None,
            "last": datetime.fromtimestamp(ts[-1], UTC).isoformat() if ts else None,
            "duplicates": len(ts) - len(set(ts)),
            "out_of_order": sum(1 for a, b in zip(ts, ts[1:]) if b < a),
            "bad_ohlc": sum(1 for r in rows if not (r["low"] <= min(r["open"], r["close"]) and r["high"] >= max(r["open"], r["close"]))),
            "gaps": gaps}


def symbol_meta(name: str) -> dict[str, Any]:
    """Broker symbol meta (point, contract size, swaps) from the research cache, as the H1 runners use."""
    from signal_intel import h1sim
    try:
        return dict(h1sim.symbol_meta(name) or {})
    except Exception:                                          # noqa: BLE001 - meta is optional
        return {}


def convert(src: Path, out: Path | None = None) -> tuple[Path, dict[str, Any]]:
    report = json.loads((src / "export_report.json").read_text(encoding="utf-8"))
    if report.get("is_live"):
        raise SystemExit("export came from a live account; refusing")
    out = out or ROOT / f"bars_ctrader_pre2022_{src.name}"
    out.mkdir(parents=True, exist_ok=False)
    seconds = {"M15": 900, "H1": 3600}
    symbols: dict[str, Any] = {}
    for f in report["files"]:
        name, tf = f["name"], f["tf"]
        entry = symbols.setdefault(name, {"meta": {**symbol_meta(name), "ctrader_symbol": f.get("broker_symbol")}})
        if f.get("error"):
            entry[tf] = {"error": f["error"]}
            continue
        rows = read_csv(src / f"{name}_{tf}.csv")
        rows.sort(key=lambda r: r["utc"])
        with gzip.open(out / f"{name}_{tf}.json.gz", "wt", encoding="utf-8") as fh:
            json.dump(rows, fh)
        entry[tf] = {**structure(rows, seconds[tf]), "server_earliest": f.get("server_earliest")}
    manifest = {"source": "cTrader desktop (IC Markets demo), TradeDenHistoryExport cBot, Automate API trendbars",
                "export_run": src.name, "broker": report.get("broker"), "basis": "America/New_York+07:00",
                "start": report.get("start"), "end_exclusive": "2022-01-01",
                "spread": "not provided by cTrader trendbars; written as 0.0 so live spread floors apply",
                "imported_utc": datetime.now(UTC).isoformat(), "symbols": symbols}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return out, manifest


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("export_folder")
    p.add_argument("--seal", help="dataset id to seal the imported folder under")
    p.add_argument("--note", default="")
    a = p.parse_args(argv)
    out, manifest = convert(Path(a.export_folder))
    for s, v in manifest["symbols"].items():
        for tf in ("M15", "H1"):
            x = v.get(tf) or {}
            print(f"{s:7} {tf:3}", x.get("error") or f"{x.get('bars')} bars {str(x.get('first'))[:10]}..{str(x.get('last'))[:10]} "
                  f"dup {x.get('duplicates')} order {x.get('out_of_order')} badOHLC {x.get('bad_ohlc')} gaps {x.get('gaps')}")
    print("folder:", out)
    if a.seal:
        from signal_intel import sealed
        rec = sealed.SealedStore().seal(a.seal, out, a.note)
        print("sealed", a.seal, rec.get("groups"), rec.get("fingerprint", "")[:16])


if __name__ == "__main__":
    main()

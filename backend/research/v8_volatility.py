"""V8: volatility clustering and intraday volatility seasonality (non-directional). EXPLORATORY on the cache
development period 2024-10-15 -> 2026-04-01, replicated on 2026-04-01 -> 2026-10-12.

    python -m research.v8_volatility     writes data/research/v8/volatility.json

Measures per symbol: rank correlation between the last 24 H1 bars' true range and the next 24 bars' (clustering);
share of the daily range by UTC hour (seasonality). Volatility forecasts size positions and stops; they do not
predict direction and are not a trading edge by themselves.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np

from research import history
from research.v8_data_audit import out_dir
from research.v8_discovery import DEV, REP, SYMBOLS


def spearman(a, b) -> float:
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def run() -> dict:
    out = {}
    for sym in SYMBOLS:
        bars = history.load(sym, "H1")
        t = np.array([b["utc"] for b in bars]); h = np.array([b["high"] for b in bars]); l = np.array([b["low"] for b in bars])
        c = np.array([b["close"] for b in bars])
        tr = np.r_[np.nan, np.maximum(h[1:] - l[1:], np.maximum(abs(h[1:] - c[:-1]), abs(l[1:] - c[:-1])))] / c
        row = {}
        for name, (a, b) in (("dev", DEV), ("rep", REP)):
            idx = np.where((t >= a) & (t < b))[0]
            idx = idx[(idx > 24) & (idx < len(tr) - 24)][::24]
            past = np.array([np.nanmean(tr[i - 24:i]) for i in idx]); nxt = np.array([np.nanmean(tr[i:i + 24]) for i in idx])
            ok = np.isfinite(past) & np.isfinite(nxt)
            row[name] = {"n": int(ok.sum()), "spearman_24h": round(spearman(past[ok], nxt[ok]), 3)}
            hours = ((t[idx[0]:idx[-1]] % 86400) // 3600).astype(int)
            share = np.array([np.nanmean(tr[idx[0]:idx[-1]][hours == hr]) for hr in range(24)])
            row[name]["peak_hours_utc"] = [int(x) for x in np.argsort(-np.nan_to_num(share))[:3]]
            row[name]["quiet_hours_utc"] = [int(x) for x in np.argsort(np.nan_to_num(share, nan=9))[:3]]
        out[sym] = row
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "label": "EXPLORATORY, non-directional", "symbols": out}


if __name__ == "__main__":
    r = run()
    (out_dir() / "volatility.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
    for s, v in r["symbols"].items():
        print(f"{s:7} clustering dev {v['dev']['spearman_24h']:+.2f} rep {v['rep']['spearman_24h']:+.2f}  peak UTC {v['dev']['peak_hours_utc']} / {v['rep']['peak_hours_utc']}")

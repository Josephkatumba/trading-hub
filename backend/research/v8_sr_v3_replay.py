"""Replay check: strategies.support_resistance_v3 (sr-levels-v3) emits exactly the v2 replay signals that
pass the v3 filters (SR_BOUNCE, entry bar not 00:00-07:00 UTC), no more and no fewer.
Run 2026-12-01: 455 expected, 455 emitted, exact (after support_resistance_v3 was added to
trade_planning.apply_plan's strategy allowlist; without it 5 borderline-R:R extras appeared).

    python -m research.v8_sr_v3_replay        # writes data/research/v8_sr_v3_replay.json
"""
from __future__ import annotations

import json
import multiprocessing
from datetime import datetime, timezone

from research import lab


def _symbol(args: tuple[str, float, float]) -> tuple[str, list[dict]]:
    symbol, start, end = args
    from research.replay import SymbolHistory, signals
    from strategies.support_resistance_v3 import SupportResistanceV3ShadowStrategy
    h = SymbolHistory.load(symbol)
    utc_of = {bar["time"]: bar["utc"] for bar in h.full["M15"]}

    def bar_time(row):
        utc = utc_of.get(row["time"])
        return datetime.fromtimestamp(utc, timezone.utc) if utc is not None else None

    return symbol, list(signals(h, SupportResistanceV3ShadowStrategy(bar_time=bar_time), start, end))


def main() -> None:
    start, end = lab._ts(lab.DEV_START), lab._ts(lab.HOLDOUT_END)
    with multiprocessing.Pool(12) as pool:
        v3 = [s for _, rows in pool.imap_unordered(_symbol, [(s, start, end) for s in lab.SYMBOLS]) for s in rows]
    v2 = lab.load_signals("support_resistance")
    expected = {(s["symbol"], s["index"]) for s in v2
                if s["evidence"].get("setup_family") == "SR_BOUNCE" and not ((s["utc"] % 86400) / 3600 < 7)}
    got = {(s["symbol"], s["index"]) for s in v3}
    result = {"v2_signals": len(v2), "expected_v3": len(expected), "v3_signals": len(got),
              "missing": sorted(expected - got)[:20], "extra": sorted(got - expected)[:20], "exact": expected == got}
    (lab.root() / "v8_sr_v3_replay.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()

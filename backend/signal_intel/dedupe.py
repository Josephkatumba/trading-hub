"""Has this been tested before? A searchable index of every earlier experiment.

Sources (all read-only):
  data/research/ledger.jsonl                         V6, overlays on the live strategies, T-033, T-036
  docs/edge-discovery-v1-ledger-2026-11-22.jsonl     15 families x 6 instruments (one entry per family)
  docs/edge-discovery-v2-ledger-2026-11-23.jsonl     8 gold hypotheses
  docs/tradeden-v3-ledger-2026-11-23.jsonl           gold macro / COT / regime hypotheses
  strategy_bank rules (+ ICT, upgrades, expansion)   every bank strategy ever specified
  the hypothesis registry                            this project's own entries
plus a targeted search of the Obsidian research folder (lines only, never whole notes).

Matching is deliberately simple and explainable: text is reduced to CONCEPTS through a fixed synonym
table (momentum, sweep, breakout, reversion, session, regime, ...). An earlier entry matches when it
shares a concept with the hypothesis AND covers at least one of its instruments (or all instruments).
The report lists every match with its verdict, so a human writes the novelty statement.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

REPO = Path(__file__).resolve().parents[2]
PRIOR_LEDGERS = {
    "edv1": REPO / "docs" / "edge-discovery-v1-ledger-2026-11-22.jsonl",
    "edv2": REPO / "docs" / "edge-discovery-v2-ledger-2026-11-23.jsonl",
    "v3": REPO / "docs" / "tradeden-v3-ledger-2026-11-23.jsonl",
}
EDV1_INSTRUMENTS = ("XAUUSD", "BTCUSD", "ETHUSD", "NAS100", "US500", "GER40")
ALL = "ALL"

CONCEPTS: dict[str, tuple[str, ...]] = {
    "momentum": ("momentum", "macd", "tsmom", "trend_following", "continuation", "acceleration", "trend day", "trend_day",
                 "persist", "drift"),
    "trend": ("trend", "ema", "ichimoku", "pullback", "adx", "kama", "heikin"),
    "breakout": ("breakout", "donchian", "opening_range", "orb", "range break", "inside_bar", "compression",
                 "expansion", "squeeze", "atr_breakout", "williams"),
    "failed_breakout": ("failed breakout", "failed_breakout", "failed_asian", "false breakout", "fakeout", "judas",
                        "turtle_soup"),
    "sweep": ("sweep", "stop_hunt", "stop hunt", "liquidity", "pdhl", "pwhl", "previous-day", "previous day",
              "previous session", "judas"),
    "displacement": ("displacement", "fvg", "fair_value_gap", "imbalance", "order_block", "mss", "msb", "structure",
                     "smc"),
    "model": ("logit", "ml_", "machine learning", "classifier", "scorecard"),
    "reversion": ("reversion", "mean_reversion", "vwap", "bollinger", "large_move", "anchored", "fade", "exhaustion",
                  "overextended", "deviation", "divergence"),
    "levels": ("support", "resistance", "level", "retest", "pdhl_break_retest", "s&r"),
    "session": ("session", "london", "new york", "new_york", "asian", "asia", "overlap", "opening", "kill zone",
                "silver bullet", "exchange clock", "rollover"),
    "volatility": ("volatility", "atr", "vol", "realized", "realised", "squeeze", "compression", "expansion",
                   "clustering"),
    "regime": ("regime", "adx", "trending", "ranging"),
    "macro": ("macro", "cpi", "nfp", "payroll", "fomc", "release", "news", "yield", "real yield", "dfii10", "cot",
              "positioning"),
    "cross_market": ("cross", "dollar", "usd", "dxy", "lead-lag", "leadlag", "correlation", "risk-on",
                     "risk-off", "breadth", "nasdaq vs", "btc vs", "open interest", " oi "),
    "time": ("weekday", "day of week", "time-of-day", "time of day", "hour"),
}


def concepts(text: str) -> set[str]:
    t = text.lower().replace("-", " ").replace("_", " ") + " " + text.lower()
    return {name for name, words in CONCEPTS.items() if any(w.replace("_", " ") in t or w in t for w in words)}


def _rows(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


# ----- index ---------------------------------------------------------------------------------------

def _entry(ref: str, source: str, text: str, instruments: Iterable[str] | str, verdict: str, trials: int = 1,
           period: str = "") -> dict[str, Any]:
    inst = (ALL,) if instruments == ALL else tuple(sorted(set(instruments)))
    return {"ref": ref, "source": source, "text": text, "concepts": sorted(concepts(text)), "instruments": inst,
            "verdict": verdict, "trials": trials, "period": period}


def _main_ledger(root: Path) -> list[dict[str, Any]]:
    out = []
    for r in _rows(root / "ledger.jsonl"):
        name = r.get("name") or ""
        text = " ".join(str(r.get(k) or "") for k in ("name", "hypothesis", "rationale", "kind"))
        out.append(_entry(f"ledger:{name}", "research/ledger.jsonl", text, ALL, str(r.get("verdict") or "?"),
                          period="2024-10..2026-10"))
    return out


def _edv1() -> list[dict[str, Any]]:
    trials: dict[str, int] = defaultdict(int)
    symbols: dict[str, set] = defaultdict(set)
    status: dict[str, set] = defaultdict(set)
    for r in _rows(PRIOR_LEDGERS["edv1"]):
        fam = r.get("family") or (r.get("pair") or "|").split("|")[-1]
        if not fam:
            continue
        if r.get("type") == "trial":
            trials[fam] += 1
            symbols[fam].add(r.get("symbol"))
        elif r.get("type") == "selected":
            status[fam].add(r.get("status"))
            symbols[fam].add((r.get("pair") or "|").split("|")[0])
    return [_entry(f"edv1:{fam}", "edge-discovery-v1", fam, [s for s in symbols[fam] if s] or EDV1_INSTRUMENTS,
                   "NO_EDGE (" + ", ".join(sorted(s for s in status[fam] if s)) + ")" if status[fam] else "NO_EDGE",
                   trials[fam], "2024-08..2026-10") for fam in sorted(trials)]


def _registered(path: Path, prefix: str, program: str, period: str) -> list[dict[str, Any]]:
    configs: dict[str, int] = {}
    verdicts: dict[str, str] = {}
    for r in _rows(path):
        if r.get("kind") in ("register", "register_v3.1"):
            configs.update(r.get("configs") or {})
        if r.get("kind") == "verdict" and r.get("hypothesis"):
            verdicts[r["hypothesis"]] = r.get("verdict")
        if r.get("kind") == "trial" and r.get("hypothesis"):
            configs.setdefault(r["hypothesis"], 0)
    return [_entry(f"{prefix}:{h}", program, h, ("XAUUSD",), verdicts.get(h, "NO_EDGE (failed development gate)"),
                   n or 1, period) for h, n in sorted(configs.items())]


def _bank() -> list[dict[str, Any]]:
    from strategy_bank import expansion, ict, rules, upgrades
    try:
        ict.register(); upgrades.register()
    except ValueError:
        pass                                     # already registered in this process
    specs = list(rules.SPECS) + [s for k, s in expansion.CANDIDATES.items() if k not in rules.BY_KEY]
    out = []
    for s in specs:
        text = " ".join(str(s.get(k) or "") for k in ("key", "name", "entry", "confirmation"))
        inst = s.get("instruments") or ALL
        out.append(_entry(f"bank:{s['key']}", "strategy_bank", text, ALL if len(inst) >= 16 else inst,
                          f"status {s.get('status')}; see baseline", period="2024-10..2026-10 + live"))
    return out


def build_index(research_root: Path | None = None, registry_states: Iterable[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    if research_root is None:
        from research import lab
        research_root = lab.root()
    index = _main_ledger(research_root) + _edv1()
    index += _registered(PRIOR_LEDGERS["edv2"], "edv2", "edge-discovery-v2", "XAUUSD M15 2022-09..2026-11")
    index += _registered(PRIOR_LEDGERS["v3"], "v3", "tradeden-v3", "XAUUSD H1/D1 2006..2026")
    try:
        index += _bank()
    except Exception:                                # the bank is optional for a dedupe report
        pass
    for s in registry_states:
        index.append(_entry(f"registry:{s['id']}", "signal_intel registry", f"{s.get('title', '')} {s.get('family', '')}",
                            ALL, s.get("verdict") or s.get("status", "?")))
    return index


# ----- query ---------------------------------------------------------------------------------------

def report(spec: dict[str, Any], index: list[dict[str, Any]]) -> dict[str, Any]:
    text = " ".join(str(spec.get(k) or "") for k in ("title", "family", "mechanism", "keywords"))
    # Declared concepts win: free text drifts ("compression released" is not a macro release).
    wanted = set(spec.get("concepts") or []) or concepts(text)
    instruments = set(spec.get("instruments") or [])
    matches = []
    for e in index:
        if e["ref"] == f"registry:{spec.get('id')}":
            continue
        shared = wanted & set(e["concepts"])
        specific = bool(instruments & set(e["instruments"]))
        covers = e["instruments"] == (ALL,) or specific
        if shared and covers:
            # instrument-specific prior tests rank above universe-wide ones
            matches.append({**{k: e[k] for k in ("ref", "source", "verdict", "trials", "period", "instruments")},
                            "shared": sorted(shared), "score": len(shared) + (1 if specific else 0)})
    matches.sort(key=lambda m: (-m["score"], -m["trials"], m["ref"]))
    by_source: dict[str, dict[str, int]] = defaultdict(lambda: {"entries": 0, "trials": 0})
    for m in matches:
        by_source[m["source"]]["entries"] += 1
        by_source[m["source"]]["trials"] += m["trials"]
    return {"concepts": sorted(wanted), "instruments": sorted(instruments), "matches": matches,
            "by_source": dict(by_source), "prior_trials_matched": sum(m["trials"] for m in matches)}


def search_vault(folder: Path, keywords: Iterable[str], limit: int = 20) -> list[dict[str, str]]:
    """Targeted retrieval: matching LINES from the research notes (never whole notes)."""
    words = [k.lower() for k in keywords if k]
    hits: list[dict[str, str]] = []
    if not folder.exists() or not words:
        return hits
    for path in sorted(folder.rglob("*.md")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            low = line.lower()
            if any(re.search(r"\b" + re.escape(w), low) for w in words):
                hits.append({"note": path.stem, "line": line.strip()[:240]})
                if len(hits) >= limit:
                    return hits
    return hits

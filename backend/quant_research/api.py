"""Read-only QUANT API (local owner view only). Serves recorded files; it never fits, runs or writes anything.

  GET /api/quant/overview              dashboard, registry, laboratories
  GET /api/quant/models                model cards with their findings per instrument
  GET /api/quant/experiments/{id}      specification, result, provenance and registry history
  GET /api/quant/diagnostics?symbol=   descriptive fits for one instrument
"""
from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from quant_research import data, diagnostics, labs, models, protocol, registry


def owner_only(request: Request) -> None:
    if os.getenv("TRADING_HUB_AUTH_MODE", "private") != "private" or not request.client or \
            request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(403, "Local owner view only")


router = APIRouter(prefix="/api/quant", dependencies=[Depends(owner_only)])
_DIAG: dict[str, Any] = {}


def _diagnostics() -> dict[str, Any] | None:
    path = diagnostics.path()
    if not path.exists():
        return None
    key = (str(path), path.stat().st_mtime_ns)
    if _DIAG.get("key") != key:
        _DIAG.update(key=key, value=json.loads(path.read_text(encoding="utf-8")))
    return _DIAG["value"]


def experiments() -> list[dict[str, Any]]:
    """Every shipped specification with its registry state and compact per-instrument findings."""
    reg = registry.QuantRegistry()
    out = []
    for spec in registry.specs().values():
        state = reg.state(spec["id"]) or {}
        registered = "hash" in state
        run = registry.read_run(state["result_file"]) if state.get("result_file") else None
        rows = (run or {}).get("result", {}).get("instruments", [])
        out.append({**{k: spec[k] for k in ("id", "title", "lab", "model", "question", "baselines", "source", "instruments", "loss")},
                    "stage": state.get("status", "not registered"), "status": state.get("verdict"), "summary": state.get("summary"),
                    "registered_at": state.get("registered_at"), "updated_at": state.get("updated_at"), "spec_sha256": state.get("hash"),
                    "spec_intact": registry.spec_hash(spec) == state["hash"] if registered else None,
                    "findings": [{**{k: r.get(k) for k in ("symbol", "asset_class", "n", "gain", "ci95", "t", "p", "holm_p", "binding", "fold_share", "failed")},
                                  "status": (state.get("findings") or {}).get(r["symbol"], r["status"])} for r in rows]})
    return out


def programme_correction(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Holm across every instrument of every finished experiment: stricter than the registered per-experiment family."""
    p = {f"{e['id']}|{f['symbol']}": f["p"] for e in rows for f in e["findings"] if f["p"] is not None and f["n"] >= protocol.MIN_OOS}
    adjusted = protocol.v.holm(p)
    passed = [f"{e['id']}|{f['symbol']}" for e in rows for f in e["findings"] if f["status"] in ("EXPERIMENTAL", "VALIDATED")]
    return {"tests": len(p), "passed_gates": len(passed), "survive": [k for k in passed if adjusted.get(k, 1) < protocol.ALPHA], "adjusted": adjusted}


def cautions(rows: list[dict[str, Any]], diag: dict[str, Any] | None) -> dict[str, str]:
    """Known weaknesses found after registration. Specs and recorded statuses are locked, so they are shown beside them."""
    passed = [f["symbol"] for e in rows if e["id"] == "QX-VOL-2" for f in e["findings"] if f["status"] in ("EXPERIMENTAL", "VALIDATED")]
    if not passed:
        return {}
    checks = {s: ((diag or {}).get("instruments", {}).get(s) or {}).get("garch_vs_constant") for s in passed}
    text = "Its baselines omit a constant variance, which GARCH contains as a special case. A pass can therefore occur without any volatility dynamics. "
    text += " ".join(f"{s}: against a constant p = {c['p']:.3f}, " + ("so the pass is not evidence of dynamics." if c["p"] >= protocol.ALPHA else "so it also beats a constant.")
                     if c else f"{s}: not checked against a constant." for s, c in checks.items())
    return {"QX-VOL-2": text + " Post-hoc check; the recorded status is unchanged."}


@router.get("/overview")
def overview() -> dict[str, Any]:
    rows = experiments()
    diag = _diagnostics()
    findings = [f for e in rows for f in e["findings"]]
    counts = {s: sum(e["status"] == s for e in rows) for s in protocol.STATUSES}
    market = [{"symbol": s, "asset_class": x["asset_class"], "last_day": x["last_day"], "ewma": x["volatility"]["next"]["ewma"],
               "garch": x["volatility"]["next"]["garch"], "annualisation": x["volatility"]["annualisation"], "percentile": x["volatility"]["ewma_percentile"],
               "persistence": x["volatility"]["garch"]["persistence"], "turbulent": x["regime"]["hmm"]["turbulent_now"],
               "range_state": x["regime"]["markov"]["states"][x["regime"]["markov"]["today"]]} for s, x in (diag or {}).get("instruments", {}).items()]
    return {"counts": counts, "experiments": rows, "finding_counts": {s: sum(f["status"] == s for f in findings) for s in protocol.STATUSES},
            "coverage": {"instrument_tests": len(findings), "enough_data": sum(f["n"] >= protocol.MIN_OOS for f in findings),
                         "out_of_sample_days": sum(f["n"] for f in findings), "instruments": len({f["symbol"] for f in findings}),
                         "forward_confirmed": sum(f["status"] == "VALIDATED" for f in findings)},
            "programme": programme_correction(rows), "cautions": cautions(rows, diag), "labs": list(labs.LABS), "market": market, "diagnostics_at": (diag or {}).get("generated_at"),
            "gates": protocol.__doc__, "min_forward_days": protocol.MIN_FORWARD, "execution": "No QUANT result is connected to signals, publication or orders."}


@router.get("/models")
def model_registry() -> dict[str, Any]:
    rows = experiments()
    return {"models": [{**c, "experiments": [{k: e[k] for k in ("id", "title", "status", "stage", "findings", "source")} for e in rows if e["model"] == c["id"]]}
                       for c in models.cards()]}


@router.get("/experiments/{experiment_id}")
def experiment(experiment_id: str) -> dict[str, Any]:
    spec = registry.specs().get(experiment_id)
    if not spec:
        raise HTTPException(404, "Unknown experiment")
    reg = registry.QuantRegistry()
    state = reg.state(experiment_id) or {}
    run = registry.read_run(state["result_file"]) if state.get("result_file") else None
    from quant_research.runner import digest
    history = [{k: e.get(k) for k in ("at", "event", "verdict", "hash", "novelty", "dedupe", "summary")} for e in reg.history(experiment_id)]
    return {"spec": spec, "state": {k: x for k, x in state.items() if k != "dedupe"}, "history": history, "result": (run or {}).get("result"),
            "provenance": (run or {}).get("provenance"), "model": next((c for c in models.cards() if c["id"] == spec["model"]), None),
            "caution": cautions(experiments(), _diagnostics()).get(experiment_id),
            "integrity": {"spec_unchanged": registry.spec_hash(spec) == state.get("hash") if state.get("hash") else None,
                          "result_intact": digest(run["result"]) == state.get("result_sha256") if run else None}}


@router.get("/diagnostics")
def lab_diagnostics(symbol: str = Query("XAUUSD", max_length=16, pattern=r"^[A-Z0-9]+$")) -> dict[str, Any]:
    diag = _diagnostics()
    if not diag:
        return {"available": False, "reason": "No diagnostics recorded yet. Run: python -m quant_research.cli diagnostics"}
    if symbol not in diag["instruments"]:
        raise HTTPException(404, "No diagnostics for this instrument")
    return {"available": True, "generated_at": diag["generated_at"], "symbols": [{"symbol": s, "asset_class": data.asset_class(s)} for s in diag["instruments"]],
            "strategy_posteriors": diag["strategy_posteriors"], **diag["instruments"][symbol]}

"""QUANT experiment registry: the signal_intel hypothesis registry with statuses for statistical models.

Inherited unchanged: append-only events, canonical spec hash, dedupe report and novelty statement before
registration, refusal of a changed spec. Added: per-instrument findings, and VALIDATED only through a
`confirmation` event on data dated after registration. Store: <data>/research/quant/experiments.jsonl.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from quant_research import experiments, protocol
from signal_intel import registry as base

RegistryError = base.RegistryError
SPEC_DIR = Path(__file__).resolve().parent / "specs"
EXTRA = ("lab", "model", "kind", "question", "folds", "source", "settings", "baselines", "baseline_note", "loss")
spec_hash = base.spec_hash


def root() -> Path:
    from research import lab
    return lab.root() / "quant"


def specs() -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in base.all_specs(SPEC_DIR)}


def validate(spec: dict[str, Any]) -> list[str]:
    problems = base.validate_spec(spec) + [f"missing {k}" for k in EXTRA if spec.get(k) in (None, "", [], {})]
    if spec.get("kind") not in experiments.KINDS:
        problems.append(f"unknown kind {spec.get('kind')}")
    if (spec.get("data") or {}).get("sealed"):
        problems.append("QUANT experiments may not use sealed datasets")
    return problems


class QuantRegistry(base.Registry):
    def __init__(self, path: Path | None = None) -> None:
        super().__init__(path or root() / "experiments.jsonl")

    def state(self, experiment_id: str) -> dict[str, Any] | None:
        out = super().state(experiment_id)
        if out:
            for e in self.history(experiment_id):
                if e["event"] == "preregistered":
                    out["registered_at"] = e["at"]
                for key in ("findings", "result_sha256", "confirmation"):
                    if key in e:
                        out[key] = e[key]
        return out

    def preregister(self, spec: dict[str, Any], dedupe: dict[str, Any], novelty: str) -> dict[str, Any]:
        problems = validate(spec)
        if problems:
            raise RegistryError(f"{spec.get('id')}: " + "; ".join(problems))
        return super().preregister(spec, dedupe, novelty)

    def verdict(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RegistryError("use conclude() or validate_forward(); trading verdicts do not apply to QUANT experiments")

    def conclude(self, spec: dict[str, Any], status: str, findings: dict[str, str], result_file: str, result_sha256: str, summary: str) -> dict[str, Any]:
        self._check(spec, ("running",))
        if "VALIDATED" in (status, *findings.values()):
            raise RegistryError("a historical run cannot validate a model: use validate_forward()")
        if status not in protocol.STATUSES or not set(findings.values()) <= set(protocol.STATUSES):
            raise RegistryError(f"status must be one of {protocol.STATUSES}")
        if set(findings) != set(spec["instruments"]):
            raise RegistryError("every registered instrument needs a finding")
        return self._append({"event": "verdict", "id": spec["id"], "hash": spec_hash(spec), "verdict": status, "findings": findings,
                             "result_file": result_file, "result_sha256": result_sha256, "configs_evaluated": spec["max_configs"], "summary": summary})

    def validate_forward(self, spec: dict[str, Any], forward: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Promote instruments that passed history AND a one-sided Holm-corrected test on forward days."""
        current = self._check(spec, ("verdict",))
        if current.get("confirmation"):
            raise RegistryError(f"{spec['id']}: the forward test was already used; repeating it would be optional stopping")
        findings = dict(current["findings"])
        eligible = [s for s, x in findings.items() if x == "EXPERIMENTAL"]
        if not eligible:
            raise RegistryError(f"{spec['id']}: no instrument passed the historical gates")
        for s in eligible:
            f = forward.get(s) or {}
            if not f.get("sufficient") or f.get("n", 0) < protocol.MIN_FORWARD:
                raise RegistryError(f"{spec['id']} {s}: {f.get('n', 0)} forward days, {protocol.MIN_FORWARD} required")
        holm = protocol.v.holm({s: forward[s]["p"] for s in eligible})
        for s in eligible:
            findings[s] = "VALIDATED" if holm[s] < protocol.ALPHA and forward[s]["ci95"][0] > 0 else "INCONCLUSIVE"
        good = sum(x == "VALIDATED" for x in findings.values())
        status = "VALIDATED" if good * 2 >= len(findings) else "INCONCLUSIVE"
        return self._append({"event": "verdict", "id": spec["id"], "hash": spec_hash(spec), "verdict": status, "findings": findings,
                             "confirmation": {"holm_p": holm, "days": {s: forward[s]["n"] for s in eligible}},
                             "summary": f"Forward test: {good} of {len(eligible)} eligible instruments confirmed."})


def read_run(name: str) -> dict[str, Any] | None:
    path = root() / "runs" / Path(name).name
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

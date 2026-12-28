"""Hypothesis registry: append-only, hash-locked pre-registration of every edge-research experiment.

Store: <data dir>/research/signal_intel/hypotheses.jsonl (one event per line, never rewritten).
Specs live in the repo: backend/signal_intel/hypotheses/<ID>.json (reviewed like code).

Lifecycle (each step is one appended event; the latest event decides the status):
  queued          an idea with a mechanism; may still change
  withdrawn       dropped before pre-registration, with the reason (usually: dedupe found a duplicate)
  preregistered   spec frozen: its canonical SHA-256 is recorded together with the dedupe report
                  and a novelty statement. From here on the spec under this id can never change;
                  a revised idea is a NEW id with "supersedes".
  running         the experiment started; the runner must present the same hash
  verdict         REJECTED | INCONCLUSIVE | PROMISING | VALIDATED, with the result file and the
                  number of configurations actually evaluated (for the multiple-testing count)

Guards (enforced here, tested):
  * preregister needs: mechanism, rules, data periods, pass criteria, max_configs, a dedupe report,
    and a novelty statement whenever the dedupe report has matches;
  * a spec whose canonical hash differs from the pre-registered one is refused at start and verdict;
  * VALIDATED needs forward evidence: >= MIN_FORWARD_TRADES forward trades after FORWARD_START and a
    lower confidence bound above 0. PROMISING never implies production;
  * configs_evaluated may not exceed max_configs (no silent extra searching).
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from signal_intel import validation as v

STATUSES = ("queued", "withdrawn", "preregistered", "running", "verdict")
VERDICTS = ("REJECTED", "INCONCLUSIVE", "PROMISING", "VALIDATED")
REQUIRED = ("id", "title", "family", "mechanism", "instruments", "rules", "data", "pass_criteria", "max_configs",
            "comparator")
SPEC_DIR = Path(__file__).resolve().parent / "hypotheses"
_LOCK = threading.Lock()


class RegistryError(ValueError):
    pass


def store_path() -> Path:
    from research import lab
    return lab.root() / "signal_intel" / "hypotheses.jsonl"


def canonical(spec: dict[str, Any]) -> str:
    return json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def spec_hash(spec: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()


def load_spec(hypothesis_id: str, folder: Path | None = None) -> dict[str, Any]:
    return json.loads(((folder or SPEC_DIR) / f"{hypothesis_id}.json").read_text(encoding="utf-8"))


def all_specs(folder: Path | None = None) -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((folder or SPEC_DIR).glob("*.json"))]


def validate_spec(spec: dict[str, Any]) -> list[str]:
    problems = [f"missing {k}" for k in REQUIRED if spec.get(k) in (None, "", [], {})]
    if not isinstance(spec.get("max_configs"), int) or spec.get("max_configs", 0) < 1:
        problems.append("max_configs must be a positive integer")
    data = spec.get("data") or {}
    if not any(k in data for k in ("development", "independent", "forward")):
        problems.append("data must name development, independent and/or forward periods")
    return problems


class Registry:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or store_path()

    # ----- reading -------------------------------------------------------------------------------
    def events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def history(self, hypothesis_id: str) -> list[dict[str, Any]]:
        return [e for e in self.events() if e["id"] == hypothesis_id]

    def state(self, hypothesis_id: str) -> dict[str, Any] | None:
        rows = self.history(hypothesis_id)
        if not rows:
            return None
        out: dict[str, Any] = {"id": hypothesis_id, "events": len(rows)}
        for e in rows:
            out["status"] = e["event"]
            for key in ("hash", "title", "family", "supersedes", "verdict", "result_file", "configs_evaluated",
                        "summary", "dedupe", "novelty"):
                if key in e:
                    out[key] = e[key]
            out["updated_at"] = e["at"]
        return out

    def states(self) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(e["id"] for e in self.events()))
        return [self.state(i) for i in ids]

    # ----- writing -------------------------------------------------------------------------------
    def _append(self, event: dict[str, Any]) -> dict[str, Any]:
        event = {"at": datetime.now(timezone.utc).isoformat(), **event}
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, sort_keys=True, default=str) + "\n")
        return event

    def queue(self, spec: dict[str, Any]) -> dict[str, Any]:
        current = self.state(spec["id"])
        if current and current["status"] != "queued":
            raise RegistryError(f"{spec['id']} is {current['status']}; queued ideas only")
        return self._append({"event": "queued", "id": spec["id"], "title": spec.get("title"), "family": spec.get("family")})

    def withdraw(self, spec: dict[str, Any], reason: str, duplicates: Iterable[str] = ()) -> dict[str, Any]:
        current = self.state(spec["id"])
        if not current or current["status"] != "queued":
            raise RegistryError(f"{spec['id']}: only a queued idea can be withdrawn")
        if not reason.strip():
            raise RegistryError("a withdrawal needs a reason")
        return self._append({"event": "withdrawn", "id": spec["id"], "summary": reason, "duplicates": list(duplicates)})

    def preregister(self, spec: dict[str, Any], dedupe: dict[str, Any], novelty: str) -> dict[str, Any]:
        problems = validate_spec(spec)
        if problems:
            raise RegistryError(f"{spec.get('id')}: " + "; ".join(problems))
        current = self.state(spec["id"])
        if current and current["status"] != "queued":
            raise RegistryError(f"{spec['id']} is already {current['status']}; register a new id that supersedes it")
        if dedupe is None or "matches" not in dedupe:
            raise RegistryError("a dedupe report is required before pre-registration")
        if dedupe["matches"] and not (novelty and novelty.strip()):
            raise RegistryError("prior work matches this hypothesis: a novelty statement is required")
        if spec.get("supersedes") and not self.state(spec["supersedes"]):
            raise RegistryError(f"supersedes unknown id {spec['supersedes']}")
        return self._append({"event": "preregistered", "id": spec["id"], "title": spec["title"], "family": spec["family"],
                             "hash": spec_hash(spec), "spec": spec, "supersedes": spec.get("supersedes"),
                             "dedupe": {"matches": len(dedupe["matches"]),
                                        "top": [m["ref"] for m in dedupe["matches"][:8]]},
                             "novelty": novelty})

    def _check(self, spec: dict[str, Any], allowed: tuple[str, ...]) -> dict[str, Any]:
        current = self.state(spec["id"])
        if not current or current["status"] not in allowed:
            raise RegistryError(f"{spec['id']} must be {' or '.join(allowed)} (is {current and current['status']})")
        if spec_hash(spec) != current.get("hash"):
            raise RegistryError(f"{spec['id']}: the spec changed after pre-registration (hash mismatch)")
        return current

    def start(self, spec: dict[str, Any], run_note: str = "") -> dict[str, Any]:
        self._check(spec, ("preregistered",))
        return self._append({"event": "running", "id": spec["id"], "hash": spec_hash(spec), "note": run_note})

    def verdict(self, spec: dict[str, Any], verdict: str, result_file: str, configs_evaluated: int,
                summary: str, forward: dict[str, Any] | None = None) -> dict[str, Any]:
        self._check(spec, ("running",))
        if verdict not in VERDICTS:
            raise RegistryError(f"verdict must be one of {VERDICTS}")
        if configs_evaluated > spec["max_configs"]:
            raise RegistryError(f"{configs_evaluated} configurations evaluated > pre-registered max_configs {spec['max_configs']}")
        if verdict == "VALIDATED":
            f = forward or {}
            if (f.get("trades") or 0) < v.MIN_FORWARD_TRADES or not f.get("after_forward_start") \
                    or f.get("lower_bound") is None or f["lower_bound"] <= 0:
                raise RegistryError("VALIDATED requires >= %d forward trades after the forward start and a lower bound > 0"
                                    % v.MIN_FORWARD_TRADES)
        return self._append({"event": "verdict", "id": spec["id"], "hash": spec_hash(spec), "verdict": verdict,
                             "result_file": result_file, "configs_evaluated": configs_evaluated, "summary": summary,
                             "forward": forward})


def total_configs(registry: Registry, prior: int = 0) -> int:
    """Configurations evaluated so far by this registry plus `prior` (earlier programmes)."""
    return prior + sum(e.get("configs_evaluated") or 0 for e in registry.events() if e["event"] == "verdict")


def by_status(states: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in states:
        key = s.get("verdict") or s["status"]
        out.setdefault(key, []).append(s["id"])
    return out

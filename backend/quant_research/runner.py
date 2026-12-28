"""Register, run, reproduce and confirm QUANT experiments."""
from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from quant_research import data, protocol, registry, stats

PACKAGE = Path(__file__).resolve().parent


def code_hash() -> str:
    """Hash of the code that determines results (interface files and specs excluded)."""
    h = hashlib.sha256()
    skip = {"api.py", "cli.py", "labs.py", "diagnostics.py"}
    for p in sorted(PACKAGE.rglob("*.py")):
        if p.name not in skip:
            h.update(p.relative_to(PACKAGE).as_posix().encode() + p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def _git() -> dict[str, Any]:
    def run(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=PACKAGE, capture_output=True, text=True, timeout=30).stdout.strip()
    try:
        return {"commit": run("rev-parse", "HEAD") or None, "package_uncommitted": bool(run("status", "--porcelain", "--", str(PACKAGE)))}
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "package_uncommitted": None}


def clean(x: Any) -> Any:
    """JSON-safe, rounded to 8 significant digits so reruns can be compared exactly."""
    if isinstance(x, dict):
        return {str(k): clean(y) for k, y in x.items()}
    if isinstance(x, (list, tuple, np.ndarray)):
        return [clean(y) for y in x]
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(f"{x:.8g}") if np.isfinite(x) else None
    return x


def digest(result: Any) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _one(args: tuple[dict[str, Any], str]) -> dict[str, Any]:
    spec, symbol = args
    row = protocol.evaluate(spec["kind"], data.load(symbol, spec["source"]), spec["settings"], spec["folds"])
    return {**row, "asset_class": data.asset_class(symbol)}


def compute(spec: dict[str, Any], workers: int = 4) -> dict[str, Any]:
    jobs = [(spec, s) for s in spec["instruments"]]
    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(workers) as pool:
            rows = list(pool.map(_one, jobs))
    else:
        rows = [_one(j) for j in jobs]
    protocol.judge(rows)
    return clean({"status": protocol.overall(rows), "instruments": rows})


def summarise(spec: dict[str, Any], result: dict[str, Any]) -> str:
    rows = result["instruments"]
    n = {k: [r["symbol"] for r in rows if r["status"] == k] for k in protocol.STATUSES}
    parts = [f"{len(n['EXPERIMENTAL'])} of {len(rows)} instruments pass every historical gate"
             + (f" ({', '.join(n['EXPERIMENTAL'])})" if n["EXPERIMENTAL"] else "")]
    if n["REJECTED"]:
        parts.append(f"{len(n['REJECTED'])} rejected: no significant improvement over the baselines")
    if n["INCONCLUSIVE"]:
        parts.append(f"{len(n['INCONCLUSIVE'])} inconclusive ({', '.join(n['INCONCLUSIVE'])})")
    return "; ".join(parts) + "."


def register(spec: dict[str, Any], reg: registry.QuantRegistry | None = None) -> dict[str, Any]:
    from signal_intel import dedupe
    from signal_intel.registry import Registry
    reg = reg or registry.QuantRegistry()
    index = dedupe.build_index(registry_states=Registry().states() + reg.states())
    return reg.preregister(spec, dedupe.report(spec, index), spec.get("novelty", ""))


def run(spec: dict[str, Any], reg: registry.QuantRegistry | None = None, workers: int = 4) -> dict[str, Any]:
    reg = reg or registry.QuantRegistry()
    if (reg.state(spec["id"]) or {}).get("status") != "running":      # a crashed run may be resumed with the same spec
        reg.start(spec)
    else:
        reg._check(spec, ("running",))
    began = time.perf_counter()
    result = compute(spec, workers)
    sha = digest(result)
    at = datetime.now(timezone.utc)
    document = {"id": spec["id"], "spec": spec, "spec_sha256": registry.spec_hash(spec), "result": result, "result_sha256": sha,
                "provenance": {"run_at": at.isoformat(), "seconds": round(time.perf_counter() - began, 1), "code_sha256": code_hash(), "git": _git(),
                               "python": platform.python_version(), "numpy": np.__version__, "bootstrap_seed": stats.SEED, "bootstrap_draws": stats.BOOTSTRAP,
                               "data_sha256": {s: data.fingerprint(s, spec["source"]) for s in spec["instruments"]}}}
    name = f"{spec['id']}-{at:%Y%m%dT%H%M%SZ}.json"
    folder = reg.path.parent / "runs"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("x", encoding="utf-8") as handle:        # a run file is never overwritten
        json.dump(document, handle, indent=1, ensure_ascii=False)
    reg.conclude(spec, result["status"], {r["symbol"]: r["status"] for r in result["instruments"]}, name, sha, summarise(spec, result))
    return document


def verify(spec: dict[str, Any], reg: registry.QuantRegistry | None = None, workers: int = 4) -> dict[str, Any]:
    """Recompute a finished experiment and compare it with the recorded result. Writes nothing."""
    reg = reg or registry.QuantRegistry()
    state = reg.state(spec["id"]) or {}
    path = reg.path.parent / "runs" / str(state.get("result_file"))
    if not path.exists():
        raise registry.RegistryError(f"{spec['id']} has no recorded result")
    old = json.loads(path.read_text(encoding="utf-8"))
    now = digest(compute(spec, workers))
    return {"id": spec["id"], "reproduced": now == state["result_sha256"], "file_intact": digest(old["result"]) == state["result_sha256"],
            "spec_unchanged": registry.spec_hash(spec) == state["hash"],
            "data_unchanged": old["provenance"]["data_sha256"] == {s: data.fingerprint(s, spec["source"]) for s in spec["instruments"]},
            "code_unchanged": old["provenance"]["code_sha256"] == code_hash()}


def confirm(spec: dict[str, Any], reg: registry.QuantRegistry | None = None) -> dict[str, Any]:
    """Forward test on days after registration. Losses are not shown, and nothing is recorded, before enough days exist."""
    reg = reg or registry.QuantRegistry()
    state = reg.state(spec["id"]) or {}
    if state.get("status") != "verdict":
        raise registry.RegistryError(f"{spec['id']} has no historical result yet")
    start = datetime.fromisoformat(state["registered_at"]).timestamp()
    eligible = [s for s, x in state["findings"].items() if x == "EXPERIMENTAL"]
    forward = {s: clean(protocol.confirm(spec["kind"], data.load(s, spec["source"]), spec["settings"], start)) for s in eligible}
    waiting = {s: f["n"] for s, f in forward.items() if not f["sufficient"]}
    if waiting:
        return {"id": spec["id"], "ready": False, "forward_days": waiting, "required": protocol.MIN_FORWARD}
    return {"id": spec["id"], "ready": True, "event": reg.validate_forward(spec, forward)}

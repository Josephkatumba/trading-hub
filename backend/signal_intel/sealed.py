"""Sealed datasets: history nobody may look at until a pre-registered hypothesis opens it, once per group.

The presample cache fetched in the data-refresh window (bars_presample_<UTC>, 2022-01 -> 2024-08-13) is
the only untouched history for most instruments. Looking at it informally, even one baseline, would
spend it. Rules (enforced here, tested):

  * `seal()` registers a cache folder under an id, with a fingerprint of its manifest and the instrument
    GROUPS it covers. Sealing is append-only (<data>/research/signal_intel/sealed.jsonl).
  * `open_bars()` is the only supported way to read sealed bars. It requires:
      - the hypothesis is `running` in the registry (pre-registered, hash-checked at start);
      - its spec lists the dataset id under data.sealed;
      - the instrument's group has not been opened before by a DIFFERENT multiple-testing family
        (spec holm_family): each group's presample is spent on one pre-registered family;
      - the folder's manifest still matches the sealed fingerprint.
    Every read is appended to the ledger (who, which family, symbol, timeframe).
  * `structure_audit()` may run without a hypothesis: it reports only counts, dates, gaps, duplicates,
    OHLC validity and zero-spread shares (signal_intel.data_quality), never returns or indicators.

Anyone can still open the files with gzip, so this is a guard plus an audit trail, not access control. A
test also scans the research code for direct references to presample folders.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from signal_intel import registry as reg_mod

GROUPS: dict[str, tuple[str, ...]] = {
    "crypto": ("BTCUSD", "ETHUSD"),
    "indices": ("NAS100", "US500", "GER40"),
    "metals": ("XAUUSD", "XAGUSD"),
    "fx_majors": ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "NZDUSD", "USDCAD"),
    "fx_crosses": ("GBPJPY", "EURJPY"),
}
_LOCK = threading.Lock()


class SealError(PermissionError):
    pass


def group_of(symbol: str) -> str:
    for group, symbols in GROUPS.items():
        if symbol in symbols:
            return group
    raise SealError(f"{symbol} is in no sealed group")


def ledger_path() -> Path:
    from research import lab
    return lab.root() / "signal_intel" / "sealed.jsonl"


def manifest_fingerprint(folder: Path) -> str:
    return hashlib.sha256((Path(folder) / "manifest.json").read_bytes()).hexdigest()


class SealedStore:
    def __init__(self, path: Path | None = None, registry: reg_mod.Registry | None = None) -> None:
        self.path = path or ledger_path()
        self.registry = registry or reg_mod.Registry()

    def events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def _append(self, event: dict[str, Any]) -> dict[str, Any]:
        event = {"at": datetime.now(timezone.utc).isoformat(), **event}
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, sort_keys=True) + "\n")
        return event

    def dataset(self, dataset_id: str) -> dict[str, Any] | None:
        found = [e for e in self.events() if e["event"] == "seal" and e["dataset"] == dataset_id]
        return found[-1] if found else None

    def seal(self, dataset_id: str, folder: Path, note: str = "") -> dict[str, Any]:
        if self.dataset(dataset_id):
            raise SealError(f"{dataset_id} is already sealed")
        folder = Path(folder).resolve()
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        symbols = sorted(manifest.get("symbols", {}))
        groups = sorted({group_of(s) for s in symbols if any(s in g for g in GROUPS.values())})
        return self._append({"event": "seal", "dataset": dataset_id, "folder": str(folder),
                             "fingerprint": manifest_fingerprint(folder), "symbols": symbols, "groups": groups, "note": note})

    def spent_by(self, dataset_id: str, group: str) -> str | None:
        """The holm_family that has opened this dataset's group, if any."""
        for e in self.events():
            if e["event"] == "open" and e["dataset"] == dataset_id and e["group"] == group:
                return e["family"]
        return None

    def open_bars(self, dataset_id: str, symbol: str, timeframe: str, spec: dict[str, Any]) -> list[dict[str, Any]]:
        info = self.dataset(dataset_id)
        if not info:
            raise SealError(f"{dataset_id} is not a sealed dataset")
        if dataset_id not in ((spec.get("data") or {}).get("sealed") or []):
            raise SealError(f"{spec.get('id')} did not declare {dataset_id} in data.sealed before pre-registration")
        state = self.registry.state(spec["id"]) or {}
        if state.get("status") != "running":
            raise SealError(f"{spec['id']} must be running (is {state.get('status')})")
        if state.get("hash") != reg_mod.spec_hash(spec):
            raise SealError(f"{spec['id']}: spec differs from the pre-registered one")
        family = spec.get("holm_family")
        if not family:
            raise SealError(f"{spec['id']} has no holm_family")
        group = group_of(symbol)
        if group not in info["groups"]:
            raise SealError(f"{symbol} ({group}) is not in {dataset_id}")
        spent = self.spent_by(dataset_id, group)
        if spent and spent != family:
            raise SealError(f"{dataset_id}/{group} was already spent by family {spent}")
        folder = Path(info["folder"])
        if manifest_fingerprint(folder) != info["fingerprint"]:
            raise SealError(f"{dataset_id}: manifest changed since sealing")
        self._append({"event": "open", "dataset": dataset_id, "group": group, "symbol": symbol, "timeframe": timeframe,
                      "hypothesis": spec["id"], "family": family, "hash": state["hash"]})
        with gzip.open(folder / f"{symbol}_{timeframe}.json.gz", "rt", encoding="utf-8") as handle:
            return json.load(handle)

    def structure_audit(self, dataset_id: str, now_utc: float | None = None) -> dict[str, Any]:
        """Counts, dates, gaps, duplicates, OHLC validity and zero-spread shares only."""
        from signal_intel import data_quality
        info = self.dataset(dataset_id)
        if not info:
            raise SealError(f"{dataset_id} is not a sealed dataset")
        audit = data_quality.audit_cache(now_utc=now_utc, folder=Path(info["folder"]))
        self._append({"event": "structure_audit", "dataset": dataset_id})
        return audit

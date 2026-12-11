"""Append-only JSONL stores. Records are never rewritten or deleted: a change is a new record that
references the one it changes, so losses and corrections stay auditable."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


def _lock(path: Path) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(str(path), threading.Lock())


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def append(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True, default=str)
    with _lock(path):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return record


def read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with _lock(path):
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue          # a torn final line from a crash is skipped, never repaired in place
    return out


def latest_by(rows: Iterable[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """Merge records per key in file order (later fields win)."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        k = row.get(key)
        if k is not None:
            out[k] = {**out.get(k, {}), **row}
    return out

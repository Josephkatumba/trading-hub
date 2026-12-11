"""Obsidian integration: write the registry's state into the TradeDen Research folder of the vault.

Safety rules (tested):
  * writes only inside the research folder it is given (paths are resolved and checked);
  * never deletes or renames a note;
  * in an existing note it only replaces the text between its own markers
        <!-- tradeden:<block>:start --> ... <!-- tradeden:<block>:end -->
    so manual edits outside the markers survive; without markers the block is appended once;
  * sets `updated: YYYY-MM-DD` in the frontmatter of every note it changes (vault convention);
  * never writes code, secrets or the large data files into the vault, only summaries and paths.

The research folder comes from the CLI (--vault) or TRADEDEN_RESEARCH_VAULT_DIR; there is no default,
so tests and other machines never touch the real vault by accident.
"""
from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Iterable

ENV = "TRADEDEN_RESEARCH_VAULT_DIR"


def research_folder(explicit: str | Path | None = None) -> Path:
    value = explicit or os.getenv(ENV)
    if not value:
        raise ValueError(f"no research folder: pass --vault or set {ENV}")
    folder = Path(value).resolve()
    if not folder.is_dir():
        raise ValueError(f"research folder does not exist: {folder}")
    return folder


def _inside(folder: Path, path: Path) -> Path:
    resolved = path.resolve()
    if folder.resolve() not in resolved.parents:
        raise ValueError(f"refusing to write outside the research folder: {resolved}")
    return resolved


def _marker(block: str, end: bool = False) -> str:
    return f"<!-- tradeden:{block}:{'end' if end else 'start'} -->"


def _set_updated(text: str, today: str) -> str:
    if text.startswith("---"):
        head, sep, rest = text[3:].partition("\n---")
        if re.search(r"^updated:.*$", head, flags=re.M):
            head = re.sub(r"^updated:.*$", f"updated: {today}", head, count=1, flags=re.M)
        else:
            head = head.rstrip("\n") + f"\nupdated: {today}\n"
        return "---" + head + sep + rest
    return text


def frontmatter(note_type: str, today: str, tags: Iterable[str], **fields: Any) -> str:
    lines = ["---", f"type: {note_type}"]
    for key, value in fields.items():
        lines.append(f'{key}: "{value}"' if isinstance(value, str) and (":" in value or "[[" in value) else f"{key}: {value}")
    lines += [f"created: {today}", f"updated: {today}", "tags:"] + [f"  - {t}" for t in tags] + ["---", ""]
    return "\n".join(lines)


def upsert_block(folder: Path, relative: str, block: str, content: str, header: str = "", today: str | None = None) -> str:
    """Create the note (header + block) or replace only the marked block. Returns 'created' / 'updated' /
    'unchanged'."""
    today = today or date.today().isoformat()
    path = _inside(folder, folder / relative)
    wrapped = f"{_marker(block)}\n{content.rstrip()}\n{_marker(block, end=True)}"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(header + wrapped + "\n", encoding="utf-8")
        return "created"
    text = path.read_text(encoding="utf-8")
    start, end = _marker(block), _marker(block, end=True)
    if start in text and end in text:
        before, rest = text.split(start, 1)
        _, after = rest.split(end, 1)
        new = before + wrapped + after
    else:
        new = text.rstrip("\n") + "\n\n" + wrapped + "\n"
    if new == text:
        return "unchanged"
    path.write_text(_set_updated(new, today), encoding="utf-8")
    return "updated"


# ----- renderers -------------------------------------------------------------------------------

def _cell(value: Any) -> str:
    return str(value if value not in (None, "") else "—").replace("|", "\\|").replace("\n", " ")


def note_name(spec: dict[str, Any]) -> str:
    title = re.sub(r"[\\/:*?\"<>|#^\[\]]", "", spec["title"]).strip()
    return f"{spec['id']} {title}"


def hypotheses_table(specs: list[dict[str, Any]], states: dict[str, dict[str, Any]]) -> str:
    rows = ["| Hypothesis | Family | Instruments | Status | Hash |", "|---|---|---|---|---|"]
    for spec in specs:
        st = states.get(spec["id"]) or {}
        status = st.get("verdict") or st.get("status") or "not registered"
        rows.append(f"| [[{note_name(spec)}]] | {_cell(spec['family'])} | "
                    f"{_cell(', '.join(spec['instruments']))} | {status} | `{(st.get('hash') or '—')[:12]}` |")
    return "\n".join(rows)


def registry_table(specs: list[dict[str, Any]], states: dict[str, dict[str, Any]]) -> str:
    rows = ["| ID | Status | Configs evaluated / allowed | Result | Note |", "|---|---|---|---|---|"]
    for spec in specs:
        st = states.get(spec["id"])
        if not st:
            continue
        rows.append(f"| {spec['id']} | {st.get('verdict') or st['status']} | {_cell(st.get('configs_evaluated'))} / "
                    f"{spec.get('max_configs')} | {_cell(st.get('result_file') or st.get('summary'))} | [[{note_name(spec)}]] |")
    return "\n".join(rows)


def hypothesis_body(spec: dict[str, Any], state: dict[str, Any] | None, dedupe_report: dict[str, Any] | None) -> str:
    st = state or {}
    data = spec.get("data") or {}
    lines = [f"# {spec['id']} {spec['title']}", "",
             f"**Status:** {st.get('verdict') or st.get('status') or 'not registered'}"
             + (f" · spec hash `{st['hash'][:16]}`" if st.get("hash") else ""), "",
             "## Mechanism (why the market should do this)", spec.get("mechanism") or "—", "",
             "## Rules (frozen at pre-registration)"]
    for k, val in (spec.get("rules") or {}).items():
        lines.append(f"- **{k}**: {val}")
    lines += ["", "## Data"] + [f"- **{k}**: {val}" for k, val in data.items()]
    criteria = spec.get("pass_criteria") or []
    lines += ["", "## Comparator", str(spec.get("comparator") or "—"), "", "## Pass criteria"]
    lines += [f"- {c}" for c in criteria] if isinstance(criteria, list) else [str(criteria)]
    lines += ["", f"**Configurations allowed:** {spec.get('max_configs')} (every one is counted for multiple testing)"]
    if spec.get("status_reason"):
        lines += ["", "> [!note] Status", "> " + spec["status_reason"]]
    if spec.get("supersedes"):
        lines.append(f"**Supersedes:** {spec['supersedes']}")
    lines += ["", "## Prior work (dedupe)"]
    if dedupe_report:
        lines.append(f"{len(dedupe_report['matches'])} related earlier entries ({dedupe_report['prior_trials_matched']} trials). Closest:")
        for m in dedupe_report["matches"][:8]:
            lines.append(f"- `{m['ref']}` ({m['source']}, {m['period']}): {m['verdict']}")
    if st.get("novelty") or spec.get("novelty"):
        lines += ["", "## What is new", st.get("novelty") or spec.get("novelty")]
    lines += ["", "## Result", st.get("summary") or "_Not run yet._"]
    if spec.get("next_if_rejected"):
        lines += ["", "## Next experiment if rejected", spec["next_if_rejected"]]
    lines += ["", "Back to [[Research Hypotheses]] · [[Experiment Registry]] · [[TradeDen Research Index]]"]
    return "\n".join(lines)


def sync(folder: Path, specs: list[dict[str, Any]], states: dict[str, dict[str, Any]],
         dedupe_reports: dict[str, dict[str, Any]] | None = None, today: str | None = None) -> dict[str, str]:
    today = today or date.today().isoformat()
    out: dict[str, str] = {}
    for spec in specs:
        rel = f"Hypotheses/{note_name(spec)}.md"
        header = frontmatter("research", today, ("tradeden", "research", "hypothesis"), status="active",
                             area="[[Trading & Markets]]", project="[[TradeDen V7]]",
                             source="trading-hub backend/signal_intel/hypotheses/" + spec["id"] + ".json",
                             confidence="low", hypothesis_id=spec["id"])
        out[rel] = upsert_block(folder, rel, "hypothesis",
                                hypothesis_body(spec, states.get(spec["id"]), (dedupe_reports or {}).get(spec["id"])),
                                header, today)
    out["Research Hypotheses.md"] = upsert_block(folder, "Research Hypotheses.md", "registry",
                                                 "## Registered hypotheses (generated from the repo registry)\n\n"
                                                 + hypotheses_table(specs, states), today=today)
    out["Experiment Registry.md"] = upsert_block(folder, "Experiment Registry.md", "registry",
                                                 "## Registry experiments (generated)\n\n" + registry_table(specs, states),
                                                 today=today)
    return out

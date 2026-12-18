"""The reconciliation ledger: every input record ends in exactly one outcome.

An outcome says what happened to a record on its way to the output:

- used:       it became one output record
- merged:     it was folded into an output record that another record made
- split:      it became two or more output records
- excluded:   it was left out, and the reason says why
- unresolved: nobody can decide yet, and the reason says what is missing

"Unresolved" is an honest answer and counts as accounted for. A record with
no outcome at all is unaccounted for, and while any record is unaccounted
for, export is blocked. That is the whole point: nothing silently disappears.

Nothing here knows what the records are. In candidate A they are rows to
match; in candidate C the same bookkeeping would cover examples in an eval set.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fieldos_engine.record import Record, RecordError, Source
from fieldos_engine.sources import open_source

DISPOSITIONS: dict[str, str] = {
    "used": "became one output record",
    "merged": "folded into an output record another record made",
    "split": "became two or more output records",
    "excluded": "left out, with a reason",
    "unresolved": "can't be decided yet, with a reason",
}


def check_outcome(disposition: str, targets: list[str], reason: str) -> None:
    """Refuse outcomes that don't make sense on their own."""
    if disposition not in DISPOSITIONS:
        raise RecordError(f"unknown outcome {disposition!r}; use one of: {', '.join(DISPOSITIONS)}")
    targets = [t for t in targets if t.strip()]
    if disposition in ("used", "merged") and len(targets) != 1:
        raise RecordError(f"'{disposition}' needs exactly one output record (--to)")
    if disposition == "split" and len(targets) < 2:
        raise RecordError("'split' needs two or more output records (--to, repeated)")
    if disposition in ("excluded", "unresolved"):
        if targets:
            raise RecordError(f"'{disposition}' records don't go to an output record")
        if not reason.strip():
            raise RecordError(f"'{disposition}' needs a reason, so a reviewer can check it")


def resolve_keys(rec: Record, src: Source, values: list[str], by_field: str | None) -> list[str]:
    """Turn what a person typed into record keys.

    With no field, the values are row keys. With a field, each value must
    match that field in exactly one record of the source, e.g. picking a
    record by its ID instead of its row number.
    """
    known = {k for k, _ in rec.inventory(src.id)}
    if by_field is None:
        missing = [v for v in values if v not in known]
        if missing:
            raise RecordError(f"{src.name} has no record {', '.join(missing)}")
        return values
    adapter = open_source(Path(src.location), src.kind)
    if adapter.fingerprint() != src.fingerprint:
        raise RecordError(f"{src.name} has changed since it was added; add it again first")
    if by_field not in [f.name for f in adapter.fields()]:
        raise RecordError(f"{src.name} has no field {by_field!r}")
    index: dict[str, list[str]] = {}
    for r in adapter.records():
        v = r.values.get(by_field)
        index.setdefault("" if v is None else str(v), []).append(r.key)
    keys = []
    for v in values:
        found = index.get(v, [])
        if not found:
            raise RecordError(f"no record in {src.name} has {by_field} = {v!r}")
        if len(found) > 1:
            raise RecordError(
                f"{len(found)} records in {src.name} have {by_field} = {v!r} (rows"
                f" {', '.join(found)}); pick by row instead"
            )
        keys.append(found[0])
    return keys


def record_outcomes(
    rec: Record,
    source_name: str,
    values: list[str],
    disposition: str,
    targets: list[str],
    reason: str,
    author: str,
    by_field: str | None = None,
) -> int:
    """Give one or more records of a source the same outcome. Returns how many."""
    check_outcome(disposition, targets, reason)
    src = rec.latest_source(source_name)
    keys = resolve_keys(rec, src, values, by_field)
    clean = [t.strip() for t in targets if t.strip()]
    rec.add_dispositions([(src.id, k, disposition, clean, reason.strip()) for k in keys], author)
    return len(keys)


_SPLIT_TARGETS = re.compile(r"[;,\s]+")


def import_outcomes(rec: Record, path: Path, author: str) -> int:
    """Load outcomes from a CSV, all or none.

    Columns: source, disposition, reason, targets (separated by spaces, commas
    or semicolons), and either key (the row) or field + value (pick by ID).
    """
    with Path(path).open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise RecordError(f"{path} has no rows")
    cols = set(rows[0])
    if not {"source", "disposition"} <= cols or not ({"key"} <= cols or {"field", "value"} <= cols):
        raise RecordError(
            "the file needs columns: source, disposition, reason, targets,"
            " and either key or field + value"
        )
    items: list[tuple[int, str, str, list[str], str]] = []
    seen: set[tuple[int, str]] = set()
    for n, row in enumerate(rows, start=2):
        disposition = (row.get("disposition") or "").strip()
        targets = [t for t in _SPLIT_TARGETS.split(row.get("targets") or "") if t]
        reason = (row.get("reason") or "").strip()
        try:
            check_outcome(disposition, targets, reason)
            src = rec.latest_source((row.get("source") or "").strip())
            by_field = (row.get("field") or "").strip() or None
            value = (row.get("value") if by_field else row.get("key")) or ""
            (key,) = resolve_keys(rec, src, [value.strip()], by_field)
        except RecordError as err:
            raise RecordError(f"line {n}: {err}") from err
        if (src.id, key) in seen:
            raise RecordError(f"line {n}: this record already has an outcome earlier in the file")
        seen.add((src.id, key))
        items.append((src.id, key, disposition, targets, reason))
    rec.add_dispositions(items, author)
    return len(items)


@dataclass
class SourceLedger:
    source: str
    total: int
    counts: dict[str, int]
    unaccounted: list[str]

    @property
    def accounted(self) -> int:
        return sum(self.counts.values())


@dataclass
class Ledger:
    sources: list[SourceLedger]
    # Output records that two or more records each claim to have "used".
    conflicts: dict[str, list[str]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(s.total for s in self.sources)

    @property
    def unaccounted(self) -> int:
        return sum(len(s.unaccounted) for s in self.sources)

    def export_blockers(self) -> list[str]:
        """Why export must not run yet. Empty means it may."""
        out = []
        for s in self.sources:
            if s.unaccounted:
                shown = ", ".join(s.unaccounted[:5]) + (" ..." if len(s.unaccounted) > 5 else "")
                out.append(
                    f"{s.source}: {len(s.unaccounted)} records have no outcome (rows {shown})"
                )
        for target, claims in sorted(self.conflicts.items()):
            out.append(f"{target} is 'used' by more than one record ({', '.join(claims)})")
        if not self.sources:
            out.append("there are no sources yet")
        return out


def build_ledger(rec: Record) -> Ledger:
    """Account for every record of the current snapshot of every source."""
    result = []
    used_by: dict[str, list[str]] = {}
    for src in rec.current_sources():
        keys = [k for k, _ in rec.inventory(src.id)]
        outcomes = rec.latest_dispositions(src.id)
        counts = Counter(outcomes[k]["disposition"] for k in keys if k in outcomes)
        for k in keys:
            o = outcomes.get(k)
            if o and o["disposition"] == "used":
                used_by.setdefault(o["targets"][0], []).append(f"{src.name} row {k}")
        result.append(
            SourceLedger(
                source=src.name,
                total=len(keys),
                counts={d: counts[d] for d in DISPOSITIONS if counts[d]},
                unaccounted=[k for k in keys if k not in outcomes],
            )
        )
    conflicts = {t: c for t, c in used_by.items() if len(c) > 1}
    return Ledger(sources=result, conflicts=conflicts)


def outcome_rows(rec: Record) -> list[dict[str, Any]]:
    """One row per input record with its current outcome, for display or export."""
    rows = []
    for src in rec.current_sources():
        outcomes = rec.latest_dispositions(src.id)
        for k, _ in rec.inventory(src.id):
            o = outcomes.get(k)
            rows.append(
                {
                    "source": src.name,
                    "key": k,
                    "disposition": o["disposition"] if o else "",
                    "targets": " ".join(o["targets"]) if o else "",
                    "reason": o["reason"] if o else "",
                }
            )
    return rows

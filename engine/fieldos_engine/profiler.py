"""The profiler: measure every field of a source, and flag the traps.

Pure measurement, no domain knowledge. It reads records through the adapter
contract, so it works the same on a CSV, a JSON feed, or (later) a database
table or API response.

Per field it reports what kind of values it holds, how many are empty, how
many are distinct, the common formats, and a few examples. Per source it
reports which fields could identify a record on their own.

It also flags traps: values that pass a format check but probably don't mean
what they seem. These become hypotheses in the decision log, for a person to
confirm or reject. Identical findings are grouped into one, so the person
answers one question per pattern rather than one per field.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from itertools import combinations
from typing import Any

# Text that commonly stands for "no value". Compared case-insensitively.
KNOWN_PLACEHOLDERS = {
    "not available", "n/a", "na", "null", "none", "nil", "unknown", "-", "--", "?",
    "tbd", "missing", "-1", "-9", "-99", "-999", "-9999", "999", "9999", "99999",
}  # fmt: skip

# Dates that systems write when the real date was never filled in.
DEFAULT_DATES = {date(1900, 1, 1), date(1970, 1, 1), date(1899, 12, 30), date(9999, 12, 31)}

# Field-name words that suggest an identifier rather than a quantity.
ID_WORDS = {"id", "ids", "code", "zip", "zipcode", "postal", "key", "no", "num", "number", "fips"}

# Below this share of values, a value of a different type is treated as a
# probable placeholder rather than as a second legitimate type.
_OUTLIER_SHARE = 0.2

_INT = re.compile(r"^[+-]?\d+$")
_DEC = re.compile(r"^[+-]?(\d+\.\d*|\.\d+)$")
_BOOL = {"true", "false", "yes", "no", "y", "n", "t", "f"}
_DATE_FORMATS = [
    "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d-%b-%Y", "%Y%m%d",
]  # fmt: skip
_DATETIME = re.compile(
    r"^(\d{4}[-/]\d{2}[-/]\d{2})[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}(:?\d{2})?)?$"
)


def _parse_date(text: str) -> date | None:
    m = _DATETIME.match(text)
    if m:
        text = m.group(1)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def value_type(value: Any) -> str:
    """The kind of value this is: empty, integer, decimal, boolean, date, datetime or text."""
    if value is None:
        return "empty"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "decimal"
    if isinstance(value, dict | list):
        return "nested"
    text = str(value).strip()
    if text == "":
        return "empty"
    if _INT.match(text):
        # 8-digit runs like 20240131 are more often dates than numbers.
        if len(text) == 8 and _parse_date(text):
            return "date"
        return "integer"
    if _DEC.match(text):
        return "decimal"
    if text.lower() in _BOOL:
        return "boolean"
    if _DATETIME.match(text) and _parse_date(text):
        return "datetime"
    if _parse_date(text):
        return "date"
    return "text"


def shape(value: Any) -> str:
    """The format of a value: digits become 9, letters become A, the rest is kept."""
    out = []
    for ch in str(value):
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("A")
        else:
            out.append(ch)
    s = "".join(out)
    # Long words would make every name its own format; shorten runs of letters.
    return re.sub(r"A{4,}", "A+", s)


@dataclass
class FieldProfile:
    name: str
    count: int
    empty: int
    distinct: int
    main_type: str
    types: dict[str, int]
    top_values: list[tuple[str, int]]
    formats: list[tuple[str, int]]
    examples: list[str]
    min: str | None = None
    max: str | None = None
    placeholders: dict[str, int] = field(default_factory=dict)
    default_dates: dict[str, int] = field(default_factory=dict)
    numeric_identifier: str | None = None
    id_exceptions: dict[str, int] = field(default_factory=dict)

    @property
    def unique(self) -> bool:
        return self.count > 0 and self.empty == 0 and self.distinct == self.count


@dataclass
class Finding:
    """A trap, grouped across every field where the same thing was seen."""

    kind: str
    subject: str
    statement: str
    fields: list[str]
    evidence: list[str]


@dataclass
class SourceProfile:
    source: str
    record_count: int
    fields: list[FieldProfile]
    candidate_keys: list[list[str]]
    findings: list[Finding]

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _key(value: Any) -> str:
    return "" if value is None else str(value)


def profile_field(name: str, values: list[Any]) -> FieldProfile:
    count = len(values)
    types = Counter(value_type(v) for v in values)
    non_empty = [v for v in values if value_type(v) != "empty"]
    counts = Counter(_key(v) for v in values)
    typed = {t: n for t, n in types.items() if t != "empty"}
    main_type = max(typed, key=lambda t: typed[t]) if typed else "empty"

    numeric_identifier = None
    id_exceptions: dict[str, int] = {}
    if main_type == "integer" and all(not isinstance(v, int) for v in non_empty):
        texts = [str(v).strip() for v in non_empty]
        words = set(re.split(r"[^a-z0-9]+", name.lower()))
        if any(len(t) > 1 and t.lstrip("+-").startswith("0") for t in texts):
            numeric_identifier = (
                "some values start with 0, which reading them as numbers would drop"
            )
        elif words & ID_WORDS:
            numeric_identifier = "the field name says it is an identifier or code"
        elif (
            count > 1
            and len(set(texts)) == count
            and len({len(t) for t in texts}) == 1
            and len(texts[0]) >= 5
        ):
            # Long, fixed-length and all different: shaped like an ID, not a count.
            numeric_identifier = "every value is different and the same length, like an ID"
        if numeric_identifier:
            # In an identifier, a value with letters is another ID format, not a
            # placeholder, and it proves the field can't be stored as a number.
            id_exceptions = {
                v: n
                for v, n in counts.items()
                if value_type(v) not in ("integer", "empty")
                and v.strip().lower() not in KNOWN_PLACEHOLDERS
            }

    # Placeholders: known "no value" text, plus values of a minority type in a
    # field that is otherwise one type (e.g. "N.A." in a field of numbers).
    placeholders: dict[str, int] = {}
    for v, n in counts.items():
        if v.strip().lower() in KNOWN_PLACEHOLDERS:
            placeholders[v] = n
    if main_type in ("integer", "decimal", "date", "datetime") and typed and not numeric_identifier:
        main_share = typed[main_type] / sum(typed.values())
        if main_share >= 1 - _OUTLIER_SHARE:
            numeric = {"integer", "decimal"}
            for v, n in counts.items():
                t = value_type(v)
                same = t == main_type or (main_type in numeric and t in numeric)
                if t != "empty" and not same:
                    placeholders.setdefault(v, n)

    default_dates: dict[str, int] = {}
    if main_type in ("date", "datetime"):
        for v, n in counts.items():
            d = _parse_date(v.strip()) if v.strip() else None
            if d in DEFAULT_DATES:
                default_dates[v] = n

    sortable = sorted({_key(v) for v in non_empty})
    lo = hi = None
    if main_type in ("integer", "decimal") and sortable and not numeric_identifier:
        nums = [float(v) for v in sortable if value_type(v) in ("integer", "decimal")]
        if nums:
            lo, hi = f"{min(nums):g}", f"{max(nums):g}"
    elif main_type in ("date", "datetime"):
        dates = sorted(d for v in sortable if (d := _parse_date(v.strip())))
        if dates:
            lo, hi = dates[0].isoformat(), dates[-1].isoformat()

    formats = Counter(shape(v) for v in non_empty).most_common(3)
    examples = list(dict.fromkeys(_key(v) for v in non_empty))[:3]
    return FieldProfile(
        name=name,
        count=count,
        empty=types.get("empty", 0),
        distinct=len(counts),
        main_type=main_type,
        types=dict(types),
        top_values=counts.most_common(3),
        formats=formats,
        examples=examples,
        min=lo,
        max=hi,
        placeholders=placeholders,
        default_dates=default_dates,
        numeric_identifier=numeric_identifier,
        id_exceptions=id_exceptions,
    )


def candidate_keys(fields: list[FieldProfile], rows: list[dict[str, Any]]) -> list[list[str]]:
    """Fields, or failing that pairs of fields, whose values are unique and never empty."""
    # Decimals (coordinates, amounts) are unique by accident, not by design.
    single = [[f.name] for f in fields if f.unique and f.main_type != "decimal"]
    if single or not rows:
        return single
    usable = [f.name for f in fields if f.empty == 0 and f.main_type != "decimal"]
    pairs = []
    for a, b in combinations(usable, 2):
        if len({(_key(r.get(a)), _key(r.get(b))) for r in rows}) == len(rows):
            pairs.append([a, b])
    return pairs


def _id_evidence(f: FieldProfile) -> str:
    if f.id_exceptions:
        shown = ", ".join(sorted(f.id_exceptions)[:3])
        return f"{f.name}: some values contain letters ({shown}), so it cannot be a number"
    return f"{f.name}: {f.numeric_identifier}, e.g. {f.examples[0]}"


def _findings(source: str, fields: list[FieldProfile]) -> list[Finding]:
    out: list[Finding] = []

    # One finding per placeholder value, listing every field that uses it.
    by_value: dict[str, list[tuple[str, int]]] = {}
    for f in fields:
        for v, n in f.placeholders.items():
            by_value.setdefault(v, []).append((f.name, n))
    for v, uses in sorted(by_value.items()):
        names = [name for name, _ in uses]
        out.append(
            Finding(
                kind="placeholder",
                subject=f"{source}: {', '.join(names)}",
                statement=f"{v!r} probably means 'no value', not a real value",
                fields=names,
                evidence=[f"{name}: {n} record{'' if n == 1 else 's'}" for name, n in uses],
            )
        )

    by_date: dict[str, list[tuple[str, int]]] = {}
    for f in fields:
        for v, n in f.default_dates.items():
            by_date.setdefault(v, []).append((f.name, n))
    for v, uses in sorted(by_date.items()):
        names = [name for name, _ in uses]
        out.append(
            Finding(
                kind="default-date",
                subject=f"{source}: {', '.join(names)}",
                statement=f"{v!r} looks like a system default, not a real date",
                fields=names,
                evidence=[f"{name}: {n} record{'' if n == 1 else 's'}" for name, n in uses],
            )
        )

    ids = [f for f in fields if f.numeric_identifier]
    if ids:
        names = [f.name for f in ids]
        out.append(
            Finding(
                kind="numeric-identifier",
                subject=f"{source}: {', '.join(names)}",
                statement="these look like numbers but are identifiers; keep them as text",
                fields=names,
                evidence=[_id_evidence(f) for f in ids],
            )
        )
    return out


def profile_records(
    source: str, field_names: list[str], rows: list[dict[str, Any]]
) -> SourceProfile:
    fields = [profile_field(n, [r.get(n) for r in rows]) for n in field_names]
    return SourceProfile(
        source=source,
        record_count=len(rows),
        fields=fields,
        candidate_keys=candidate_keys(fields, rows),
        findings=_findings(source, fields),
    )


def profile_source(name: str, adapter: Any) -> SourceProfile:
    """Profile everything a source adapter hands over."""
    field_names = [f.name for f in adapter.fields()]
    rows = [r.values for r in adapter.records()]
    return profile_records(name, field_names, rows)

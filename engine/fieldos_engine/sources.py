"""The source adapter contract, and the CSV/TSV and JSON/JSONL adapters.

A source is anything that can hand over a list of fields and a stream of
records. The contract is deliberately small so that everything specific to one
kind of source (file format, API, database) stays inside its adapter, and the
rest of fieldOS never learns the shape of any one source.

Adapters read values exactly as published. Nothing is converted: an ID like
`007` stays the text `007`, and an empty cell stays an empty string. Deciding
what a value means is the profiler's job, not the reader's.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import duckdb

from fieldos_engine.record import RecordError

# DuckDB turns empty cells into NULL unless told that some other text means
# NULL. This character never appears in real files, so nothing becomes NULL and
# empty cells arrive as empty strings, the way they were published.
_NEVER_NULL = "\x01"


@dataclass(frozen=True)
class Field:
    name: str
    position: int
    # The type the source itself states, if it states one. CSV and JSON don't,
    # so this is None for them; a database or API adapter would fill it in.
    declared_type: str | None = None


@dataclass(frozen=True)
class SourceRecord:
    # Stable within one snapshot of a source: the row number for a file.
    key: str
    values: dict[str, Any]

    def fingerprint(self) -> str:
        """A hash of the values, so a later snapshot can tell if this record changed."""
        blob = json.dumps(self.values, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()


class Adapter(Protocol):
    """What every source reader must provide."""

    kind: str
    location: str

    def fields(self) -> list[Field]: ...

    def records(self) -> Iterator[SourceRecord]: ...

    def fingerprint(self) -> str:
        """A hash of the whole source as read, so the same snapshot is not added twice."""
        ...


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class DelimitedFile:
    """CSV or TSV, read with DuckDB with every value kept as text."""

    def __init__(self, path: Path, delimiter: str = ",") -> None:
        self.path = Path(path)
        self.delimiter = delimiter
        self.kind = "tsv" if delimiter == "\t" else "csv"
        self.location = str(self.path.resolve())
        self._columns: list[str] | None = None
        self._rows: list[tuple[Any, ...]] | None = None

    def _load(self) -> None:
        if self._rows is not None:
            return
        con = duckdb.connect()
        try:
            rel = con.execute(
                "SELECT * FROM read_csv(?, header = true, all_varchar = true,"
                " delim = ?, nullstr = ?, quote = '\"', escape = '\"')",
                [str(self.path), self.delimiter, _NEVER_NULL],
            )
            self._columns = [d[0] for d in rel.description]
            self._rows = rel.fetchall()
        except duckdb.Error as err:
            raise RecordError(f"could not read {self.path.name} as {self.kind}: {err}") from err
        finally:
            con.close()

    def fields(self) -> list[Field]:
        self._load()
        assert self._columns is not None
        return [Field(name, i) for i, name in enumerate(self._columns)]

    def records(self) -> Iterator[SourceRecord]:
        self._load()
        assert self._columns is not None and self._rows is not None
        for n, row in enumerate(self._rows, start=1):
            yield SourceRecord(str(n), dict(zip(self._columns, row, strict=True)))

    def fingerprint(self) -> str:
        return _file_sha256(self.path)


class JsonFile:
    """A JSON file holding a list of objects, or a JSON Lines file of one object per line."""

    def __init__(self, path: Path, lines: bool = False) -> None:
        self.path = Path(path)
        self.lines = lines
        self.kind = "jsonl" if lines else "json"
        self.location = str(self.path.resolve())
        self._objects: list[dict[str, Any]] | None = None

    def _load(self) -> list[dict[str, Any]]:
        if self._objects is not None:
            return self._objects
        text = self.path.read_text(encoding="utf-8")
        try:
            if self.lines:
                objects = [json.loads(line) for line in text.splitlines() if line.strip()]
            else:
                objects = json.loads(text)
        except json.JSONDecodeError as err:
            raise RecordError(f"could not read {self.path.name} as {self.kind}: {err}") from err
        if not isinstance(objects, list) or not all(isinstance(o, dict) for o in objects):
            raise RecordError(
                f"{self.path.name}: expected a list of objects (one per record);"
                " other JSON shapes need their own adapter"
            )
        self._objects = objects
        return objects

    def fields(self) -> list[Field]:
        # Records may not all have the same keys; list every key, in the order first seen.
        seen: dict[str, None] = {}
        for obj in self._load():
            for key in obj:
                seen.setdefault(key, None)
        return [Field(name, i) for i, name in enumerate(seen)]

    def records(self) -> Iterator[SourceRecord]:
        for n, obj in enumerate(self._load(), start=1):
            yield SourceRecord(str(n), obj)

    def fingerprint(self) -> str:
        return _file_sha256(self.path)


_BY_SUFFIX = {
    ".csv": lambda p: DelimitedFile(p, ","),
    ".tsv": lambda p: DelimitedFile(p, "\t"),
    ".json": lambda p: JsonFile(p, lines=False),
    ".jsonl": lambda p: JsonFile(p, lines=True),
    ".ndjson": lambda p: JsonFile(p, lines=True),
}

FORMATS = ("csv", "tsv", "json", "jsonl")


def open_source(path: Path, fmt: str | None = None) -> Adapter:
    """Pick the adapter for a file, from --format if given, else from its extension."""
    path = Path(path)
    if not path.is_file():
        raise RecordError(f"no file at {path}")
    suffix = f".{fmt}" if fmt else path.suffix.lower()
    make = _BY_SUFFIX.get(suffix)
    if make is None:
        raise RecordError(
            f"don't know how to read {path.name}; pass --format with one of: {', '.join(FORMATS)}"
        )
    return make(path)

"""The project record and its append-only decision log.

A project is one customer system we are figuring out. Its record is a single
SQLite file holding the project itself and a log of entries: what we observed,
what we think is true and why, what a person confirmed or rejected, what is
still open, and what scope we agreed. Every other component reads and writes
this record.

The log is append-only. Entries are never edited or deleted; a change of mind
is a new entry that refers to the old one. The database enforces this, so it
holds even if a caller forgets.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

SCHEMA_VERSION = 4
# Older records this version can open; the missing tables are added on open.
_UPGRADABLE = {1, 2, 3}

# What an entry can be. Nothing here assumes the customer system is a table,
# an API or a process. Kept in Python rather than in the schema so the phase 3
# gate can amend it without a migration.
KINDS: dict[str, str] = {
    "observation": "Something seen directly in the customer system or a source",
    "hypothesis": "Something we think is true, with the evidence for it",
    "confirmation": "A person confirms an earlier entry",
    "rejection": "A person rejects an earlier entry",
    "question": "Something only the customer can answer",
    "answer": "The answer to an earlier question",
    "scope": "A scope decision: what is in or out, and why",
    "note": "Anything else worth keeping",
}

# Kinds that only make sense as a response to an earlier entry.
NEEDS_TARGET = {"confirmation", "rejection", "answer"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    name       TEXT NOT NULL,
    goal       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    subject    TEXT NOT NULL,
    body       TEXT NOT NULL,
    evidence   TEXT NOT NULL DEFAULT '[]',
    refers_to  INTEGER REFERENCES entries(id),
    author     TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS entries_subject ON entries(subject);
CREATE INDEX IF NOT EXISTS entries_refers_to ON entries(refers_to);

-- A source is one snapshot of something we read: a file today, an API or a
-- database later. Adding the same snapshot twice is refused; a changed file
-- under the same name is a new snapshot.
CREATE TABLE IF NOT EXISTS sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL,
    location     TEXT NOT NULL,
    fingerprint  TEXT NOT NULL,
    fields       TEXT NOT NULL,
    record_count INTEGER NOT NULL,
    added_at     TEXT NOT NULL,
    added_by     TEXT NOT NULL,
    UNIQUE (name, fingerprint)
);

-- The inventory: one row per input record, so every record can later be
-- accounted for. Only the key and a hash of the values are kept; the values
-- stay in the customer's file, so this record can be shared without them.
CREATE TABLE IF NOT EXISTS source_records (
    source_id   INTEGER NOT NULL REFERENCES sources(id),
    key         TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    PRIMARY KEY (source_id, key)
);

-- What the profiler measured about one source snapshot. Profiling again adds
-- a new row; the latest one is current.
CREATE TABLE IF NOT EXISTS profiles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id),
    profile     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL
);

-- The reconciliation ledger: what happened to each input record. A record
-- can be given a new outcome later; the latest one counts and the history stays.
CREATE TABLE IF NOT EXISTS dispositions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL,
    key         TEXT NOT NULL,
    disposition TEXT NOT NULL,
    targets     TEXT NOT NULL DEFAULT '[]',
    reason      TEXT NOT NULL DEFAULT '',
    author      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (source_id, key) REFERENCES source_records(source_id, key)
);

CREATE INDEX IF NOT EXISTS dispositions_record ON dispositions(source_id, key);

CREATE TRIGGER IF NOT EXISTS dispositions_no_change
BEFORE UPDATE ON dispositions
BEGIN
    SELECT RAISE(ABORT, 'the ledger is append-only: record a new outcome instead');
END;

CREATE TRIGGER IF NOT EXISTS dispositions_no_delete
BEFORE DELETE ON dispositions
BEGIN
    SELECT RAISE(ABORT, 'the ledger is append-only: record a new outcome instead');
END;

CREATE TRIGGER IF NOT EXISTS profiles_no_change
BEFORE UPDATE ON profiles
BEGIN
    SELECT RAISE(ABORT, 'profiles are append-only: profile again instead');
END;

CREATE TRIGGER IF NOT EXISTS profiles_no_delete
BEFORE DELETE ON profiles
BEGIN
    SELECT RAISE(ABORT, 'profiles are append-only: profile again instead');
END;

CREATE TRIGGER IF NOT EXISTS sources_no_change
BEFORE UPDATE ON sources
BEGIN
    SELECT RAISE(ABORT, 'sources are append-only: add a new snapshot instead');
END;

CREATE TRIGGER IF NOT EXISTS sources_no_delete
BEFORE DELETE ON sources
BEGIN
    SELECT RAISE(ABORT, 'sources are append-only: add a new snapshot instead');
END;

CREATE TRIGGER IF NOT EXISTS source_records_no_change
BEFORE UPDATE ON source_records
BEGIN
    SELECT RAISE(ABORT, 'the record inventory is append-only');
END;

CREATE TRIGGER IF NOT EXISTS source_records_no_delete
BEFORE DELETE ON source_records
BEGIN
    SELECT RAISE(ABORT, 'the record inventory is append-only');
END;

CREATE TRIGGER IF NOT EXISTS entries_no_update
BEFORE UPDATE ON entries
BEGIN
    SELECT RAISE(ABORT, 'the decision log is append-only: entries cannot be edited');
END;

CREATE TRIGGER IF NOT EXISTS entries_no_delete
BEFORE DELETE ON entries
BEGIN
    SELECT RAISE(ABORT, 'the decision log is append-only: entries cannot be deleted');
END;

CREATE TRIGGER IF NOT EXISTS project_no_update
BEFORE UPDATE ON project
BEGIN
    SELECT RAISE(ABORT, 'the project record cannot be edited; log a scope entry instead');
END;

CREATE TRIGGER IF NOT EXISTS project_no_delete
BEFORE DELETE ON project
BEGIN
    SELECT RAISE(ABORT, 'the project record cannot be deleted');
END;
"""


class RecordError(Exception):
    """Raised for anything the caller asked that the record cannot do."""


@dataclass(frozen=True)
class Project:
    name: str
    goal: str
    created_at: str
    created_by: str


@dataclass(frozen=True)
class Source:
    id: int
    name: str
    kind: str
    location: str
    fingerprint: str
    fields: list[str]
    record_count: int
    added_at: str
    added_by: str


@dataclass(frozen=True)
class Entry:
    id: int
    kind: str
    subject: str
    body: str
    evidence: list[Any]
    refers_to: int | None
    author: str
    created_at: str


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _row_to_entry(row: sqlite3.Row) -> Entry:
    return Entry(
        id=row["id"],
        kind=row["kind"],
        subject=row["subject"],
        body=row["body"],
        evidence=json.loads(row["evidence"]),
        refers_to=row["refers_to"],
        author=row["author"],
        created_at=row["created_at"],
    )


class Record:
    """One project's record, backed by one SQLite file."""

    def __init__(self, conn: sqlite3.Connection, path: Path) -> None:
        self._conn = conn
        self.path = path

    # -- opening -----------------------------------------------------------

    @classmethod
    def create(cls, path: Path, name: str, goal: str, author: str) -> Record:
        path = Path(path)
        if path.exists():
            raise RecordError(f"a record already exists at {path}")
        if not name.strip() or not goal.strip():
            raise RecordError("a project needs a name and a goal")
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = cls._connect(path)
        with conn:
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            conn.execute(
                "INSERT INTO project (id, name, goal, created_at, created_by)"
                " VALUES (1, ?, ?, ?, ?)",
                (name.strip(), goal.strip(), _now(), author),
            )
        return cls(conn, path)

    @classmethod
    def open(cls, path: Path) -> Record:
        path = Path(path)
        if not path.exists():
            raise RecordError(f"no record at {path}; create one with `fieldos init`")
        conn = cls._connect(path)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.DatabaseError:
            row = None
        version = int(row["value"]) if row else None
        if version != SCHEMA_VERSION and version not in _UPGRADABLE:
            conn.close()
            raise RecordError(f"{path} is not a fieldOS record this version can read")
        if version != SCHEMA_VERSION:
            # Every change so far only adds tables, so upgrading is re-running the schema.
            with conn:
                conn.executescript(_SCHEMA)
                conn.execute(
                    "UPDATE meta SET value = ? WHERE key = 'schema_version'",
                    (str(SCHEMA_VERSION),),
                )
        return cls(conn, path)

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- reading -----------------------------------------------------------

    def project(self) -> Project:
        row = self._conn.execute(
            "SELECT name, goal, created_at, created_by FROM project WHERE id = 1"
        ).fetchone()
        return Project(**dict(row))

    def get(self, entry_id: int) -> Entry:
        row = self._conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise RecordError(f"no entry #{entry_id}")
        return _row_to_entry(row)

    def entries(self, kind: str | None = None, subject: str | None = None) -> list[Entry]:
        sql = "SELECT * FROM entries WHERE 1 = 1"
        params: list[Any] = []
        if kind is not None:
            sql += " AND kind = ?"
            params.append(kind)
        if subject is not None:
            sql += " AND subject = ?"
            params.append(subject)
        sql += " ORDER BY id"
        return [_row_to_entry(r) for r in self._conn.execute(sql, params)]

    def responses(self, entry_id: int) -> list[Entry]:
        """Entries that refer back to this one, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM entries WHERE refers_to = ? ORDER BY id", (entry_id,)
        )
        return [_row_to_entry(r) for r in rows]

    def status_of(self, entry_id: int) -> str:
        """Where an entry stands now, worked out from the responses to it.

        A hypothesis is open until a person confirms or rejects it; the latest
        verdict wins, so changing your mind is just another entry. A question
        is open until it has an answer.
        """
        entry = self.get(entry_id)
        responses = self.responses(entry_id)
        if entry.kind == "question":
            return "answered" if any(r.kind == "answer" for r in responses) else "open"
        verdicts = [r for r in responses if r.kind in ("confirmation", "rejection")]
        if not verdicts:
            return "open" if entry.kind == "hypothesis" else "recorded"
        return "confirmed" if verdicts[-1].kind == "confirmation" else "rejected"

    def open_items(self) -> list[Entry]:
        """Hypotheses awaiting a verdict and questions awaiting an answer."""
        return [
            e
            for e in self.entries()
            if e.kind in ("hypothesis", "question") and self.status_of(e.id) == "open"
        ]

    # -- writing -----------------------------------------------------------

    def add(
        self,
        kind: str,
        subject: str,
        body: str,
        author: str,
        evidence: list[Any] | None = None,
        refers_to: int | None = None,
    ) -> Entry:
        if kind not in KINDS:
            raise RecordError(f"unknown kind {kind!r}; use one of: {', '.join(KINDS)}")
        if not subject.strip() or not body.strip():
            raise RecordError("an entry needs a subject and a body")
        if not author.strip():
            raise RecordError("every entry needs an author")
        if kind in NEEDS_TARGET and refers_to is None:
            raise RecordError(f"a {kind} must refer to the entry it responds to")
        if refers_to is not None:
            target = self.get(refers_to)
            if kind == "answer" and target.kind != "question":
                raise RecordError(f"#{refers_to} is a {target.kind}, not a question")
            if kind in ("confirmation", "rejection") and target.kind in NEEDS_TARGET:
                raise RecordError(
                    f"#{refers_to} is itself a {target.kind}; respond to the original"
                )
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO entries (kind, subject, body, evidence, refers_to, author, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    kind,
                    subject.strip(),
                    body.strip(),
                    json.dumps(evidence or []),
                    refers_to,
                    author.strip(),
                    _now(),
                ),
            )
        return self.get(cur.lastrowid)

    # -- sources -------------------------------------------------------------

    def add_source(self, adapter: Any, name: str, author: str) -> Source:
        """Read a source through its adapter and record it with its full inventory.

        Also logs an observation, so the decision log shows when each source
        arrived and what it held.
        """
        if not name.strip():
            raise RecordError("a source needs a name")
        fingerprint = adapter.fingerprint()
        if self._conn.execute(
            "SELECT 1 FROM sources WHERE name = ? AND fingerprint = ?", (name, fingerprint)
        ).fetchone():
            raise RecordError(f"this exact snapshot of {name!r} has already been added")
        fields = [f.name for f in adapter.fields()]
        records = [(r.key, r.fingerprint()) for r in adapter.records()]
        if len({k for k, _ in records}) != len(records):
            raise RecordError(f"{name}: the adapter gave two records the same key")
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO sources (name, kind, location, fingerprint, fields, record_count,"
                " added_at, added_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    adapter.kind,
                    adapter.location,
                    fingerprint,
                    json.dumps(fields),
                    len(records),
                    _now(),
                    author,
                ),
            )
            source_id = cur.lastrowid
            self._conn.executemany(
                "INSERT INTO source_records (source_id, key, fingerprint) VALUES (?, ?, ?)",
                [(source_id, k, fp) for k, fp in records],
            )
        self.add(
            "observation",
            name,
            f"Added source: {len(records)} records, {len(fields)} fields ({adapter.kind})",
            author,
            evidence=[adapter.location, f"sha256 {fingerprint}"],
        )
        return self.source(source_id)

    def source(self, source_id: int) -> Source:
        row = self._conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        if row is None:
            raise RecordError(f"no source #{source_id}")
        return Source(**{**dict(row), "fields": json.loads(row["fields"])})

    def sources(self) -> list[Source]:
        ids = [r["id"] for r in self._conn.execute("SELECT id FROM sources ORDER BY id")]
        return [self.source(i) for i in ids]

    def inventory(self, source_id: int) -> list[tuple[str, str]]:
        """(key, fingerprint) for every record of one source, in source order."""
        rows = self._conn.execute(
            "SELECT key, fingerprint FROM source_records WHERE source_id = ? ORDER BY rowid",
            (source_id,),
        )
        return [(r["key"], r["fingerprint"]) for r in rows]

    def latest_source(self, name: str) -> Source:
        """The most recent snapshot of the source with this name."""
        row = self._conn.execute(
            "SELECT id FROM sources WHERE name = ? ORDER BY id DESC LIMIT 1", (name,)
        ).fetchone()
        if row is None:
            raise RecordError(f"no source named {name!r}; add it with `fieldos add-source`")
        return self.source(row["id"])

    # -- profiles ------------------------------------------------------------

    def add_profile(self, source_id: int, profile: dict[str, Any], author: str) -> list[Entry]:
        """Store a profile, and log each finding as a hypothesis for a person to judge.

        A finding already in the log for this source is not logged again, so
        profiling twice doesn't ask the same question twice. Returns the
        hypotheses that were newly logged.
        """
        src = self.source(source_id)
        with self._conn:
            self._conn.execute(
                "INSERT INTO profiles (source_id, profile, created_at, created_by)"
                " VALUES (?, ?, ?, ?)",
                (source_id, json.dumps(profile), _now(), author),
            )
        keys = [" + ".join(k) for k in profile["candidate_keys"]]
        self.add(
            "observation",
            src.name,
            f"Profiled {profile['record_count']} records and {len(profile['fields'])} fields."
            f" Unique in this snapshot: {', '.join(keys) or 'no single field or pair'}",
            author,
        )
        existing = {(e.subject, e.body) for e in self.entries(kind="hypothesis")}
        logged = []
        for f in profile["findings"]:
            if (f["subject"], f["statement"]) in existing:
                continue
            logged.append(
                self.add("hypothesis", f["subject"], f["statement"], author, evidence=f["evidence"])
            )
        return logged

    def latest_profile(self, source_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT profile FROM profiles WHERE source_id = ? ORDER BY id DESC LIMIT 1",
            (source_id,),
        ).fetchone()
        return json.loads(row["profile"]) if row else None

    def current_sources(self) -> list[Source]:
        """The latest snapshot of each source name; older snapshots are superseded."""
        latest: dict[str, Source] = {}
        for src in self.sources():
            latest[src.name] = src
        return list(latest.values())

    # -- ledger --------------------------------------------------------------

    def add_dispositions(
        self, items: list[tuple[int, str, str, list[str], str]], author: str
    ) -> None:
        """Record outcomes as (source_id, key, disposition, targets, reason), all or none.

        Rules are checked by the ledger module; this only stores.
        """
        now = _now()
        try:
            with self._conn:
                self._conn.executemany(
                    "INSERT INTO dispositions"
                    " (source_id, key, disposition, targets, reason, author, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(s, k, d, json.dumps(t), r, author, now) for s, k, d, t, r in items],
                )
        except sqlite3.IntegrityError as err:
            raise RecordError(f"could not record outcome: {err}") from err

    def latest_dispositions(self, source_id: int) -> dict[str, dict[str, Any]]:
        """The current outcome of each record of a source that has one, by key."""
        rows = self._conn.execute(
            "SELECT * FROM dispositions WHERE source_id = ? ORDER BY id", (source_id,)
        )
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            out[r["key"]] = {**dict(r), "targets": json.loads(r["targets"])}
        return out

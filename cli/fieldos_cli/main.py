"""fieldOS command line.

Every command works on one project record: a single SQLite file, by default
`fieldos.db` in the current folder. Point at another with --record or the
FIELDOS_RECORD environment variable.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path
from typing import Annotated

import typer
from fieldos_engine.ledger import (
    DISPOSITIONS,
    build_ledger,
    import_outcomes,
    outcome_rows,
    record_outcomes,
)
from fieldos_engine.profiler import profile_source
from fieldos_engine.record import KINDS, Entry, Record, RecordError
from fieldos_engine.sources import FORMATS, open_source

app = typer.Typer(help="fieldOS: figure out a customer system and keep a record of why.")

DEFAULT_RECORD = Path(os.environ.get("FIELDOS_RECORD", "fieldos.db"))

RecordOpt = Annotated[Path, typer.Option("--record", help="Path to the project record.")]
ByOpt = Annotated[
    str | None,
    typer.Option("--by", help="Who is writing this. Defaults to FIELDOS_AUTHOR or your login."),
]
EvidenceOpt = Annotated[
    list[str] | None,
    typer.Option("--evidence", "-e", help="A piece of evidence. Repeat for more than one."),
]


def _author(by: str | None) -> str:
    return by or os.environ.get("FIELDOS_AUTHOR") or getpass.getuser()


def _fail(err: RecordError) -> None:
    typer.secho(f"error: {err}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def _open(path: Path) -> Record:
    try:
        return Record.open(path)
    except RecordError as err:
        _fail(err)
        raise  # unreachable; keeps type checkers happy


def _line(record: Record, e: Entry) -> str:
    status = record.status_of(e.id)
    tag = f" [{status}]" if status != "recorded" else ""
    ref = f" (re #{e.refers_to})" if e.refers_to else ""
    return f"#{e.id} {e.kind}{tag}{ref}  {e.subject}: {e.body}  — {e.author}, {e.created_at}"


@app.command()
def init(
    name: Annotated[str, typer.Argument(help="Short name for the customer system.")],
    goal: Annotated[str, typer.Option("--goal", help="What we are trying to produce.")],
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Start a project: one customer system we are figuring out."""
    try:
        Record.create(record, name, goal, _author(by)).close()
    except RecordError as err:
        _fail(err)
    typer.echo(f"Created project '{name}' at {record}")


@app.command()
def log(
    kind: Annotated[str, typer.Argument(help=f"One of: {', '.join(KINDS)}.")],
    subject: Annotated[
        str, typer.Argument(help="What this is about, e.g. a source, field or system.")
    ],
    body: Annotated[str, typer.Argument(help="What was seen, thought, decided or asked.")],
    evidence: EvidenceOpt = None,
    refers_to: Annotated[
        int | None, typer.Option("--re", help="The earlier entry this responds to.")
    ] = None,
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Add an entry to the decision log."""
    with _open(record) as rec:
        try:
            entry = rec.add(kind, subject, body, _author(by), evidence, refers_to)
        except RecordError as err:
            _fail(err)
        typer.echo(f"Logged #{entry.id} ({entry.kind})")


def _respond(kind: str, entry_id: int, reason: str, record: Path, by: str | None) -> None:
    with _open(record) as rec:
        try:
            target = rec.get(entry_id)
            entry = rec.add(kind, target.subject, reason, _author(by), refers_to=entry_id)
        except RecordError as err:
            _fail(err)
        typer.echo(f"Logged #{entry.id}: #{entry_id} is now {rec.status_of(entry_id)}")


@app.command()
def confirm(
    entry_id: Annotated[int, typer.Argument(help="The entry being confirmed.")],
    reason: Annotated[str, typer.Argument(help="Why.")],
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Confirm an earlier entry, usually a hypothesis."""
    _respond("confirmation", entry_id, reason, record, by)


@app.command()
def reject(
    entry_id: Annotated[int, typer.Argument(help="The entry being rejected.")],
    reason: Annotated[str, typer.Argument(help="Why.")],
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Reject an earlier entry, usually a hypothesis."""
    _respond("rejection", entry_id, reason, record, by)


@app.command()
def answer(
    entry_id: Annotated[int, typer.Argument(help="The question being answered.")],
    text: Annotated[str, typer.Argument(help="The answer, and who gave it.")],
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Record the answer to an open question."""
    _respond("answer", entry_id, text, record, by)


@app.command()
def show(
    entry_id: Annotated[int | None, typer.Argument(help="Show one entry in full.")] = None,
    kind: Annotated[str | None, typer.Option("--kind", help="Only this kind.")] = None,
    subject: Annotated[str | None, typer.Option("--subject", help="Only this subject.")] = None,
    record: RecordOpt = DEFAULT_RECORD,
) -> None:
    """List the log, or show one entry with its evidence and responses."""
    with _open(record) as rec:
        if entry_id is None:
            for e in rec.entries(kind=kind, subject=subject):
                typer.echo(_line(rec, e))
            return
        try:
            e = rec.get(entry_id)
        except RecordError as err:
            _fail(err)
        typer.echo(_line(rec, e))
        for item in e.evidence:
            typer.echo(f"    evidence: {item}")
        for r in rec.responses(e.id):
            typer.echo("    " + _line(rec, r))


@app.command("add-source")
def add_source(
    path: Annotated[Path, typer.Argument(help="The file to read.")],
    name: Annotated[
        str | None, typer.Option("--name", help="What to call it. Defaults to the file name.")
    ] = None,
    fmt: Annotated[
        str | None,
        typer.Option("--format", help=f"One of {', '.join(FORMATS)}. Defaults to the extension."),
    ] = None,
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Read a source file into the project and record every one of its records."""
    with _open(record) as rec:
        try:
            src = rec.add_source(open_source(path, fmt), name or path.stem, _author(by))
        except RecordError as err:
            _fail(err)
        typer.echo(
            f"Added source #{src.id} '{src.name}': {src.record_count} records, "
            f"{len(src.fields)} fields"
        )


@app.command()
def sources(record: RecordOpt = DEFAULT_RECORD) -> None:
    """List the sources in the project, with record counts and the total."""
    with _open(record) as rec:
        all_sources = rec.sources()
        for s in all_sources:
            typer.echo(
                f"#{s.id} {s.name} ({s.kind}): {s.record_count} records, "
                f"{len(s.fields)} fields — added {s.added_at} by {s.added_by}"
            )
            typer.echo(f"    fields: {', '.join(s.fields)}")
        total = sum(s.record_count for s in all_sources)
        typer.echo(f"{len(all_sources)} sources, {total} records in total")


def _print_profile(p: dict) -> None:
    typer.echo(f"\n{p['source']}: {p['record_count']} records")
    typer.echo(f"  {'field':<22}{'type':<10}{'empty':>6}{'distinct':>10}  common format / range")
    for f in p["fields"]:
        detail = f["formats"][0][0] if f["formats"] else ""
        if f["min"] is not None:
            detail = f"{f['min']} to {f['max']}"
        typer.echo(
            f"  {f['name'][:21]:<22}{f['main_type']:<10}{f['empty']:>6}{f['distinct']:>10}  {detail}"
        )
    keys = [" + ".join(k) for k in p["candidate_keys"]]
    typer.echo(f"  unique in this snapshot: {', '.join(keys) or 'none'}")


@app.command()
def profile(
    name: Annotated[
        str | None, typer.Argument(help="The source to profile. Leave out to profile all.")
    ] = None,
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Measure every field of a source and flag the traps for a person to check."""
    with _open(record) as rec:
        try:
            targets = [rec.latest_source(name)] if name else []
            if not name:
                latest = {s.name: s for s in rec.sources()}
                targets = list(latest.values())
            if not targets:
                raise RecordError("no sources yet; add one with `fieldos add-source`")
            for src in targets:
                adapter = open_source(Path(src.location), src.kind)
                if adapter.fingerprint() != src.fingerprint:
                    raise RecordError(
                        f"{src.name} has changed since it was added; add it again as a new snapshot"
                    )
                result = profile_source(src.name, adapter).to_json()
                logged = rec.add_profile(src.id, result, _author(by))
                _print_profile(result)
                if logged:
                    typer.echo("  needs a look (confirm or reject by number):")
                    for e in logged:
                        typer.echo(f"    #{e.id} {e.subject}: {e.body}")
                        for item in e.evidence:
                            typer.echo(f"        {item}")
        except RecordError as err:
            _fail(err)


@app.command()
def dispose(
    source: Annotated[str, typer.Argument(help="The source the records come from.")],
    records: Annotated[list[str], typer.Argument(help="Row numbers, or values of --field.")],
    outcome: Annotated[str, typer.Option("--as", help=f"One of: {', '.join(DISPOSITIONS)}.")],
    to: Annotated[
        list[str] | None,
        typer.Option("--to", help="Output record(s) it went to. Repeat for split."),
    ] = None,
    reason: Annotated[
        str, typer.Option("--reason", help="Why. Required for excluded and unresolved.")
    ] = "",
    by_field: Annotated[
        str | None,
        typer.Option("--field", help="Pick records by this field (e.g. an ID) instead of row."),
    ] = None,
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Record what happened to one or more input records."""
    with _open(record) as rec:
        try:
            n = record_outcomes(
                rec, source, records, outcome, to or [], reason, _author(by), by_field
            )
        except RecordError as err:
            _fail(err)
        typer.echo(f"Recorded '{outcome}' for {n} record{'' if n == 1 else 's'} of {source}")


@app.command("import-outcomes")
def import_outcomes_cmd(
    path: Annotated[
        Path,
        typer.Argument(help="CSV with source, key or field+value, disposition, targets, reason."),
    ],
    record: RecordOpt = DEFAULT_RECORD,
    by: ByOpt = None,
) -> None:
    """Load many outcomes from a file at once. Nothing is recorded if any line is wrong."""
    with _open(record) as rec:
        try:
            n = import_outcomes(rec, path, _author(by))
        except RecordError as err:
            _fail(err)
        typer.echo(f"Recorded {n} outcomes")


@app.command()
def ledger(
    rows: Annotated[
        bool, typer.Option("--rows", help="List every record with its outcome.")
    ] = False,
    check: Annotated[
        bool, typer.Option("--check", help="Exit with an error if export would be blocked.")
    ] = False,
    record: RecordOpt = DEFAULT_RECORD,
) -> None:
    """Where every input record went, and whether export is allowed yet."""
    with _open(record) as rec:
        led = build_ledger(rec)
        for s in led.sources:
            parts = [f"{n} {d}" for d, n in s.counts.items()]
            if s.unaccounted:
                parts.append(f"{len(s.unaccounted)} NO OUTCOME")
            typer.echo(f"{s.source}: {s.total} in = {' + '.join(parts) or 'nothing yet'}")
        typer.echo(f"total: {led.total} records, {led.total - led.unaccounted} accounted for")
        if rows:
            for r in outcome_rows(rec):
                typer.echo(
                    f"  {r['source']} row {r['key']}: {r['disposition'] or 'NO OUTCOME'}"
                    f" {r['targets']} {r['reason']}".rstrip()
                )
        blockers = led.export_blockers()
        if blockers:
            typer.echo("export: BLOCKED")
            for b in blockers:
                typer.echo(f"  - {b}")
            if check:
                raise typer.Exit(1)
        else:
            typer.echo("export: ready, every record is accounted for")


@app.command()
def status(record: RecordOpt = DEFAULT_RECORD) -> None:
    """The project, how many entries of each kind, and what is still open."""
    with _open(record) as rec:
        p = rec.project()
        typer.echo(f"{p.name}: {p.goal}")
        typer.echo(f"started {p.created_at} by {p.created_by}")
        entries = rec.entries()
        counts = {k: sum(1 for e in entries if e.kind == k) for k in KINDS}
        typer.echo(", ".join(f"{n} {k}" for k, n in counts.items() if n) or "no entries yet")
        open_items = rec.open_items()
        typer.echo(f"\n{len(open_items)} open:")
        for e in open_items:
            typer.echo("  " + _line(rec, e))


if __name__ == "__main__":
    app()

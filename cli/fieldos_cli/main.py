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

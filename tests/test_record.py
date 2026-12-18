import sqlite3

import pytest
from fieldos_cli.main import app
from fieldos_engine.record import Record, RecordError
from typer.testing import CliRunner


@pytest.fixture
def rec(tmp_path):
    r = Record.create(tmp_path / "p.db", "acme-billing", "one row per facility", "abheesht")
    yield r
    r.close()


def test_project_is_created_and_reopened(tmp_path):
    path = tmp_path / "p.db"
    Record.create(path, "acme", "a goal", "abheesht").close()
    with Record.open(path) as r:
        assert r.project().name == "acme"
        assert r.project().goal == "a goal"


def test_cannot_create_twice(tmp_path):
    path = tmp_path / "p.db"
    Record.create(path, "acme", "a goal", "a").close()
    with pytest.raises(RecordError):
        Record.create(path, "acme", "a goal", "a")


def test_entries_cannot_be_edited_or_deleted(rec):
    e = rec.add("observation", "file1", "35 rows", "a")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        rec._conn.execute("UPDATE entries SET body = 'x' WHERE id = ?", (e.id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        rec._conn.execute("DELETE FROM entries WHERE id = ?", (e.id,))
    assert rec.get(e.id).body == "35 rows"


def test_project_cannot_be_edited(rec):
    with pytest.raises(sqlite3.IntegrityError):
        rec._conn.execute("UPDATE project SET goal = 'other'")


def test_evidence_round_trips(rec):
    e = rec.add("hypothesis", "file1.ccn", "is an identifier", "a", evidence=["leading zeros", 42])
    assert rec.get(e.id).evidence == ["leading zeros", 42]


def test_hypothesis_status_follows_latest_verdict(rec):
    h = rec.add("hypothesis", "grain", "file2 rows are buildings", "a")
    assert rec.status_of(h.id) == "open"
    rec.add("confirmation", "grain", "checked 5 rows", "b", refers_to=h.id)
    assert rec.status_of(h.id) == "confirmed"
    rec.add("rejection", "grain", "campus case breaks it", "b", refers_to=h.id)
    assert rec.status_of(h.id) == "rejected"
    assert len(rec.entries()) == 3  # nothing was overwritten


def test_questions_stay_open_until_answered(rec):
    q = rec.add("question", "file1", "what does status=X mean?", "a")
    assert [e.id for e in rec.open_items()] == [q.id]
    rec.add("answer", "file1", "closed site, per customer IT", "a", refers_to=q.id)
    assert rec.status_of(q.id) == "answered"
    assert rec.open_items() == []


def test_responses_must_point_at_something(rec):
    with pytest.raises(RecordError, match="must refer"):
        rec.add("confirmation", "x", "yes", "a")
    with pytest.raises(RecordError, match="no entry"):
        rec.add("confirmation", "x", "yes", "a", refers_to=99)
    obs = rec.add("observation", "x", "seen", "a")
    with pytest.raises(RecordError, match="not a question"):
        rec.add("answer", "x", "y", "a", refers_to=obs.id)


def test_rejects_unknown_kind_and_empty_fields(rec):
    with pytest.raises(RecordError, match="unknown kind"):
        rec.add("mapping", "x", "y", "a")
    with pytest.raises(RecordError):
        rec.add("note", " ", "y", "a")
    with pytest.raises(RecordError):
        rec.add("note", "x", "y", "")


def test_filter_by_kind_and_subject(rec):
    rec.add("observation", "file1", "a", "a")
    rec.add("observation", "file2", "b", "a")
    rec.add("question", "file1", "c", "a")
    assert [e.body for e in rec.entries(kind="observation")] == ["a", "b"]
    assert [e.body for e in rec.entries(subject="file1")] == ["a", "c"]


def test_cli_end_to_end(tmp_path):
    db = str(tmp_path / "p.db")
    run = CliRunner().invoke

    def ok(*args):
        writes = args[0] not in ("show", "status")
        result = run(app, [*args, "--record", db, *(["--by", "tester"] if writes else [])])
        assert result.exit_code == 0, result.output
        return result.output

    ok("init", "acme", "--goal", "one row per facility")
    ok("log", "hypothesis", "grain", "file2 rows are buildings", "-e", "addresses repeat")
    ok("log", "question", "file1", "what does status X mean?")
    assert "2 open" in ok("status")
    assert "is now confirmed" in ok("confirm", "1", "checked")
    assert "is now answered" in ok("answer", "2", "closed site")
    assert "0 open" in ok("status")
    assert "evidence: addresses repeat" in ok("show", "1")

    bad = run(app, ["log", "confirmation", "x", "y", "--record", db])
    assert bad.exit_code == 1
    assert "must refer" in bad.output

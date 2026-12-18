import json
import sqlite3
from pathlib import Path

import pytest
from fieldos_cli.main import app
from fieldos_engine.record import Record, RecordError
from fieldos_engine.sources import open_source
from typer.testing import CliRunner

RUN1 = Path(__file__).parent / "fixtures" / "run1"
CMS = RUN1 / "file1_cms_richmond_area.csv"
HIFLD = RUN1 / "file2_hifld_richmond_area.csv"


@pytest.fixture
def rec(tmp_path):
    r = Record.create(tmp_path / "p.db", "richmond", "one row per hospital", "tester")
    yield r
    r.close()


# -- phase 0 acceptance --------------------------------------------------------


def test_run1_inventory_is_reproduced(rec):
    """Both run-1 files ingest and the 35-record inventory comes out."""
    cms = rec.add_source(open_source(CMS), "cms", "tester")
    hifld = rec.add_source(open_source(HIFLD), "hifld", "tester")
    assert (cms.record_count, hifld.record_count) == (12, 23)
    assert sum(s.record_count for s in rec.sources()) == 35
    assert len(rec.inventory(cms.id)) == 12
    assert len(rec.inventory(hifld.id)) == 23
    assert cms.fields[0] == "Facility ID"
    assert len(cms.fields) == 11
    assert "BEDS" in hifld.fields


def test_values_are_read_exactly_as_published():
    first = next(open_source(CMS).records())
    assert first.values["Facility ID"] == "490020"  # text, not the number 490020
    hifld_first = next(open_source(HIFLD).records())
    assert hifld_first.values["ALT_NAME"] == "NOT AVAILABLE"  # sentinel kept for the profiler


# -- adapters ------------------------------------------------------------------


def test_csv_keeps_leading_zeros_and_empty_cells(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text('id,note,zip\n007,,02139\n8,"",10001\n')
    rows = [r.values for r in open_source(p).records()]
    assert rows == [
        {"id": "007", "note": "", "zip": "02139"},
        {"id": "8", "note": "", "zip": "10001"},
    ]


def test_tsv(tmp_path):
    p = tmp_path / "t.tsv"
    p.write_text("a\tb\n1\tx, y\n")
    assert [r.values for r in open_source(p).records()] == [{"a": "1", "b": "x, y"}]


def test_json_and_jsonl(tmp_path):
    objs = [{"id": "A1", "n": 3}, {"id": "A2", "extra": True}]
    j = tmp_path / "t.json"
    j.write_text(json.dumps(objs))
    jl = tmp_path / "t.jsonl"
    jl.write_text("\n".join(json.dumps(o) for o in objs) + "\n")
    for p in (j, jl):
        src = open_source(p)
        assert [f.name for f in src.fields()] == ["id", "n", "extra"]
        assert [r.values for r in src.records()] == objs


def test_json_that_is_not_a_list_of_objects_is_refused(tmp_path):
    p = tmp_path / "t.json"
    p.write_text('{"data": []}')
    with pytest.raises(RecordError, match="list of objects"):
        list(open_source(p).records())


def test_unknown_extension_needs_format(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("a,b\n1,2\n")
    with pytest.raises(RecordError, match="--format"):
        open_source(p)
    assert [r.values for r in open_source(p, "csv").records()] == [{"a": "1", "b": "2"}]


# -- the record ----------------------------------------------------------------


def test_same_snapshot_cannot_be_added_twice_but_a_new_one_can(rec, tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("a\n1\n")
    rec.add_source(open_source(p), "t", "tester")
    with pytest.raises(RecordError, match="already been added"):
        rec.add_source(open_source(p), "t", "tester")
    p.write_text("a\n1\n2\n")
    newer = rec.add_source(open_source(p), "t", "tester")
    assert newer.record_count == 2


def test_record_fingerprint_changes_only_when_values_change(rec, tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("a,b\n1,x\n2,y\n")
    old = dict(rec.inventory(rec.add_source(open_source(p), "t", "tester").id))
    p.write_text("a,b\n1,x\n2,CHANGED\n")
    new = dict(rec.inventory(rec.add_source(open_source(p), "t", "tester").id))
    assert old["1"] == new["1"]
    assert old["2"] != new["2"]


def test_sources_and_inventory_are_append_only(rec):
    src = rec.add_source(open_source(CMS), "cms", "tester")
    for sql in (
        "UPDATE sources SET record_count = 0",
        "DELETE FROM sources",
        "UPDATE source_records SET fingerprint = 'x'",
        "DELETE FROM source_records",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            rec._conn.execute(sql)
    assert len(rec.inventory(src.id)) == 12


def test_adding_a_source_is_logged(rec):
    rec.add_source(open_source(CMS), "cms", "tester")
    (entry,) = rec.entries(kind="observation", subject="cms")
    assert "12 records" in entry.body


def test_version_1_record_is_upgraded_on_open(tmp_path):
    path = tmp_path / "old.db"
    Record.create(path, "p", "g", "a").close()
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("DROP TABLE source_records")
        conn.execute("DROP TABLE sources")
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    conn.close()
    with Record.open(path) as r:
        assert r.sources() == []
        r.add_source(open_source(CMS), "cms", "a")


def test_cli_add_source_and_list(tmp_path):
    db = str(tmp_path / "p.db")
    run = CliRunner().invoke
    assert run(app, ["init", "richmond", "--goal", "g", "--record", db]).exit_code == 0
    out = run(app, ["add-source", str(CMS), "--name", "cms", "--record", db]).output
    assert "12 records, 11 fields" in out
    assert run(app, ["add-source", str(HIFLD), "--record", db]).exit_code == 0
    out = run(app, ["sources", "--record", db]).output
    assert "2 sources, 35 records in total" in out
    assert "file2_hifld_richmond_area" in out
    bad = run(app, ["add-source", str(CMS), "--name", "cms", "--record", db])
    assert bad.exit_code == 1


def test_ragged_csv_is_refused_not_silently_trimmed(tmp_path):
    p = tmp_path / "rag.csv"
    p.write_text("a,b\n1,2\n3,4,5\n6\n")
    with pytest.raises(RecordError, match="could not read"):
        list(open_source(p).records())

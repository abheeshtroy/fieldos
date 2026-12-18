import sqlite3
from pathlib import Path

import pytest
from fieldos_cli.main import app
from fieldos_engine.ledger import build_ledger, import_outcomes, record_outcomes
from fieldos_engine.record import Record, RecordError
from fieldos_engine.sources import open_source
from typer.testing import CliRunner

RUN1 = Path(__file__).parent / "fixtures" / "run1"
CMS = RUN1 / "file1_cms_richmond_area.csv"
HIFLD = RUN1 / "file2_hifld_richmond_area.csv"
OUTCOMES = RUN1 / "outcomes.csv"


@pytest.fixture
def rec(tmp_path):
    r = Record.create(tmp_path / "p.db", "richmond", "one row per hospital", "tester")
    r.add_source(open_source(CMS), "cms", "tester")
    r.add_source(open_source(HIFLD), "hifld", "tester")
    yield r
    r.close()


# -- phase 1 acceptance ------------------------------------------------------------


def test_export_is_blocked_until_every_run1_record_has_an_outcome(rec):
    led = build_ledger(rec)
    assert led.total == 35
    assert led.unaccounted == 35
    assert led.export_blockers()


def test_run1_outcome_counts_are_reproduced(rec):
    assert import_outcomes(rec, OUTCOMES, "tester") == 35
    led = build_ledger(rec)
    by = {s.source: s for s in led.sources}
    assert by["cms"].counts == {"used": 8, "split": 2, "excluded": 2}
    assert by["hifld"].counts == {"merged": 13, "excluded": 8, "unresolved": 2}
    assert led.unaccounted == 0
    assert led.export_blockers() == []


def test_one_missing_outcome_blocks_export(rec):
    lines = OUTCOMES.read_text().splitlines()
    partial = rec.path.parent / "partial.csv"
    partial.write_text("\n".join(lines[:-1]) + "\n")  # drop the last record
    import_outcomes(rec, partial, "tester")
    led = build_ledger(rec)
    assert led.unaccounted == 1
    (blocker,) = led.export_blockers()
    assert blocker.startswith("hifld: 1 records have no outcome")


# -- rules ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "targets", "reason", "message"),
    [
        ("used", [], "", "exactly one"),
        ("merged", ["F1", "F2"], "", "exactly one"),
        ("split", ["F1"], "", "two or more"),
        ("excluded", [], "", "needs a reason"),
        ("unresolved", [], " ", "needs a reason"),
        ("excluded", ["F1"], "dup", "don't go to an output"),
        ("dropped", [], "x", "unknown outcome"),
    ],
)
def test_outcomes_that_make_no_sense_are_refused(rec, outcome, targets, reason, message):
    with pytest.raises(RecordError, match=message):
        record_outcomes(rec, "cms", ["1"], outcome, targets, reason, "tester")


def test_pick_by_field_value(rec):
    record_outcomes(rec, "cms", ["49010F"], "used", ["F007"], "", "tester", by_field="Facility ID")
    led = build_ledger(rec)
    assert led.sources[0].counts == {"used": 1}
    assert "8" not in led.sources[0].unaccounted  # 49010F is row 8


def test_unknown_record_or_value_is_refused(rec):
    with pytest.raises(RecordError, match="no record 99"):
        record_outcomes(rec, "cms", ["99"], "excluded", [], "x", "tester")
    with pytest.raises(RecordError, match="no record in cms has"):
        record_outcomes(rec, "cms", ["000"], "excluded", [], "x", "tester", by_field="Facility ID")


def test_ambiguous_field_value_is_refused(rec):
    with pytest.raises(RecordError, match="12 records in cms have State"):
        record_outcomes(rec, "cms", ["VA"], "excluded", [], "x", "tester", by_field="State")


def test_latest_outcome_counts_and_history_is_kept(rec):
    record_outcomes(rec, "cms", ["1"], "unresolved", [], "waiting on customer", "a")
    record_outcomes(rec, "cms", ["1"], "used", ["F001"], "", "b")
    assert build_ledger(rec).sources[0].counts == {"used": 1}
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        rec._conn.execute("DELETE FROM dispositions")
    assert rec._conn.execute("SELECT COUNT(*) FROM dispositions").fetchone()[0] == 2


def test_two_records_used_for_the_same_output_is_a_conflict(rec):
    record_outcomes(rec, "cms", ["1", "2"], "used", ["F001"], "", "a")
    blockers = build_ledger(rec).export_blockers()
    assert any("F001 is 'used' by more than one record" in b for b in blockers)


def test_bad_line_in_import_records_nothing(rec):
    bad = rec.path.parent / "bad.csv"
    bad.write_text("source,key,disposition,targets,reason\ncms,1,used,F001,\ncms,2,excluded,,\n")
    with pytest.raises(RecordError, match="line 3"):
        import_outcomes(rec, bad, "tester")
    assert build_ledger(rec).unaccounted == 35


def test_new_snapshot_starts_unaccounted(rec, tmp_path):
    record_outcomes(rec, "cms", [str(i) for i in range(1, 13)], "excluded", [], "test", "a")
    assert build_ledger(rec).sources[0].unaccounted == []
    newer = tmp_path / "cms_v2.csv"
    newer.write_text(
        CMS.read_text() + "999999,NEW HOSPITAL,1 MAIN ST,RICHMOND,VA,23219,"
        "RICHMOND CITY,(804) 000-0000,Acute Care Hospitals,Proprietary,Yes\n"
    )
    rec.add_source(open_source(newer), "cms", "a")
    led = build_ledger(rec)
    assert led.sources[0].total == 13
    assert led.sources[0].unaccounted == [str(i) for i in range(1, 14)]


# -- CLI ---------------------------------------------------------------------------


def test_cli_ledger(tmp_path):
    db = str(tmp_path / "p.db")
    run = CliRunner().invoke
    run(app, ["init", "p", "--goal", "g", "--record", db])
    run(app, ["add-source", str(CMS), "--name", "cms", "--record", db])
    run(app, ["add-source", str(HIFLD), "--name", "hifld", "--record", db])

    blocked = run(app, ["ledger", "--check", "--record", db])
    assert blocked.exit_code == 1
    assert "export: BLOCKED" in blocked.output

    out = run(
        app,
        [
            "dispose",
            "cms",
            "49010F",
            "--as",
            "used",
            "--to",
            "F007",
            "--field",
            "Facility ID",
            "--record",
            db,
        ],
    ).output
    assert "Recorded 'used' for 1 record of cms" in out

    assert run(app, ["import-outcomes", str(OUTCOMES), "--record", db]).exit_code == 0
    ok = run(app, ["ledger", "--check", "--record", db])
    assert ok.exit_code == 0, ok.output
    assert "cms: 12 in = 8 used + 2 split + 2 excluded" in ok.output
    assert "hifld: 23 in = 13 merged + 8 excluded + 2 unresolved" in ok.output
    assert "export: ready" in ok.output

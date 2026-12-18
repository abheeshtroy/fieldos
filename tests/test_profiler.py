from pathlib import Path

from fieldos_cli.main import app
from fieldos_engine.profiler import profile_field, profile_records, profile_source, value_type
from fieldos_engine.record import Record
from fieldos_engine.sources import open_source
from typer.testing import CliRunner

RUN1 = Path(__file__).parent / "fixtures" / "run1"
CMS = RUN1 / "file1_cms_richmond_area.csv"
HIFLD = RUN1 / "file2_hifld_richmond_area.csv"


def kinds(p):
    return {(f.kind, tuple(f.fields)) for f in p.findings}


# -- on run 1 --------------------------------------------------------------------


def test_run1_hifld_placeholder_is_one_finding_across_three_fields():
    p = profile_source("hifld", open_source(HIFLD))
    assert ("placeholder", ("OWNER", "WEBSITE", "ALT_NAME")) in kinds(p)
    alt = next(f for f in p.fields if f.name == "ALT_NAME")
    assert alt.placeholders == {"NOT AVAILABLE": 19}


def test_run1_identifiers_are_flagged_and_letter_ids_are_not_called_placeholders():
    cms = profile_source("cms", open_source(CMS))
    assert ("numeric-identifier", ("Facility ID", "ZIP Code")) in kinds(cms)
    fid = next(f for f in cms.fields if f.name == "Facility ID")
    assert fid.placeholders == {}
    assert fid.id_exceptions == {"49010F": 1}
    hifld = profile_source("hifld", open_source(HIFLD))
    assert ("numeric-identifier", ("ID", "ZIP")) in kinds(hifld)


def test_run1_measurements():
    p = profile_source("hifld", open_source(HIFLD))
    by = {f.name: f for f in p.fields}
    assert by["BEDS"].main_type == "integer"
    assert (by["BEDS"].min, by["BEDS"].max) == ("16", "811")
    assert by["SOURCEDATE"].main_type == "datetime"
    assert by["STATE"].distinct == 1
    assert by["TELEPHONE"].formats[0] == ("(999) 999-9999", 23)
    assert ["ID"] in p.candidate_keys
    assert ["LATITUDE"] not in p.candidate_keys  # decimals are unique by accident


# -- the rules, on small made-up columns -----------------------------------------


def test_value_types():
    assert value_type("") == "empty"
    assert value_type("42") == "integer"
    assert value_type("-3.5") == "decimal"
    assert value_type("2024-01-31") == "date"
    assert value_type("2020/11/26 00:00:00+00") == "datetime"
    assert value_type("Yes") == "boolean"
    assert value_type("hello") == "text"


def test_minority_text_in_a_number_field_is_a_placeholder():
    f = profile_field("beds", ["10", "20", "30", "40", "N.A.", "50"])
    assert f.placeholders == {"N.A.": 1}


def test_known_placeholder_numbers():
    f = profile_field("beds", ["10", "-999", "30"])
    assert f.placeholders == {"-999": 1}


def test_default_dates():
    f = profile_field("opened", ["2019-05-01", "1900-01-01", "2020-02-02", "1970-01-01"])
    assert set(f.default_dates) == {"1900-01-01", "1970-01-01"}


def test_leading_zeros_mark_an_identifier():
    f = profile_field("account", ["0012", "0345", "1200"])
    assert f.numeric_identifier and "start with 0" in f.numeric_identifier
    assert f.min is None  # no numeric range for an identifier


def test_quantities_are_not_identifiers():
    f = profile_field("beds", ["10", "20", "20", "300"])
    assert f.numeric_identifier is None
    assert (f.min, f.max) == ("10", "300")


def test_json_numbers_are_not_flagged_as_text_identifiers():
    f = profile_field("id", [1, 2, 3])
    assert f.numeric_identifier is None


def test_pair_key_when_no_single_field_is_unique():
    rows = [{"a": "1", "b": "x"}, {"a": "1", "b": "y"}, {"a": "2", "b": "x"}]
    p = profile_records("s", ["a", "b"], rows)
    assert p.candidate_keys == [["a", "b"]]


def test_empty_values_are_counted():
    f = profile_field("note", ["", "x", None, "y"])
    assert (f.empty, f.main_type) == (2, "text")


# -- in the record and the CLI --------------------------------------------------


def test_profiling_twice_does_not_ask_twice(tmp_path):
    with Record.create(tmp_path / "p.db", "p", "g", "a") as rec:
        src = rec.add_source(open_source(HIFLD), "hifld", "a")
        result = profile_source("hifld", open_source(HIFLD)).to_json()
        first = rec.add_profile(src.id, result, "a")
        second = rec.add_profile(src.id, result, "a")
        assert len(first) == 2
        assert second == []
        assert rec.latest_profile(src.id)["record_count"] == 23


def test_cli_profile(tmp_path):
    db = str(tmp_path / "p.db")
    run = CliRunner().invoke
    run(app, ["init", "p", "--goal", "g", "--record", db])
    run(app, ["add-source", str(HIFLD), "--name", "hifld", "--record", db])
    out = run(app, ["profile", "--record", db]).output
    assert "hifld: 23 records" in out
    assert "'NOT AVAILABLE' probably means 'no value'" in out
    assert "ALT_NAME: 19 records" in out


def test_cli_refuses_a_changed_file(tmp_path):
    db = str(tmp_path / "p.db")
    f = tmp_path / "t.csv"
    f.write_text("a\n1\n")
    run = CliRunner().invoke
    run(app, ["init", "p", "--goal", "g", "--record", db])
    run(app, ["add-source", str(f), "--record", db])
    f.write_text("a\n1\n2\n")
    result = run(app, ["profile", "t", "--record", db])
    assert result.exit_code == 1
    assert "changed since it was added" in result.output


def test_long_fixed_length_unique_numbers_look_like_ids():
    f = profile_field("ref", ["4839201", "5938102", "1029384"])
    assert f.numeric_identifier and "same length" in f.numeric_identifier

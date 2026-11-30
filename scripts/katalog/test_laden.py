import csv
import io
from decimal import Decimal

from extrahieren import CSV_COLUMNS
import pytest
from laden import COLUMNS, blocks, ddl, reader_statements, rows_from_csv

COL = {c: i for i, c in enumerate(COLUMNS)}


def csv_text(*rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, CSV_COLUMNS)
    w.writeheader()
    for r in rows:
        w.writerow({"ausgabe": 2027, "seite": 86, "abschnitt": "vorkrieg", "pruefung": "ok", **r})
    return buf.getvalue()


def get(row, col):
    return row[COL[col]]


def test_rows_from_csv_types_values_and_adds_key():
    (r,) = rows_from_csv(csv_text({"serie": "ADAMSON", "verlag": "Erich Zander", "format": "BQ", "erschienen": "1924",
                                   "z1": 100.0, "z2": 50.0, "z3": 25.0}))
    assert get(r, "z1") == Decimal("100.00") and get(r, "seite") == 86 and get(r, "nr") is None
    assert get(r, "serie_key") == "adamson" and get(r, "titel") is None and get(r, "pruefung") == "ok"


def test_one_row_per_issue():
    rows = rows_from_csv(csv_text({"serie": "MICKY MAUS", "nr_text": "1, 5-7", "z1": 30.0}))
    assert [get(r, "nr") for r in rows] == [1, 5, 6, 7]
    assert {get(r, "nr_text") for r in rows} == {"1, 5-7"} and {get(r, "z1") for r in rows} == {Decimal("30.0")}


def test_year_lists_set_the_year_per_issue():
    rows = rows_from_csv(csv_text({"serie": "A-I-Z", "nr_text": "1930: 14, 16; 1931: 8", "z1": 100.0}))
    assert [(get(r, "jahrgang"), get(r, "nr")) for r in rows] == [(1930, 14), (1930, 16), (1931, 8)]


def test_unreadable_number_keeps_one_row_and_is_flagged():
    (r,) = rows_from_csv(csv_text({"serie": "BILDERBOGEN", "nr_text": "3211-A.3B", "z1": 40.0}))
    assert get(r, "nr") is None and get(r, "pruefung") == "nummer_unlesbar"


def test_rows_without_series_are_skipped():
    assert rows_from_csv(csv_text({"serie": "", "z1": 10.0})) == []


def test_blocks_respect_dsql_limit():
    assert [len(b) for b in blocks(list(range(1201)))] == [500, 500, 201]


def test_ddl_uses_async_index_only_on_dsql():
    assert any(s.startswith("CREATE INDEX eintrag_serie_nr") for s in ddl(dsql=False))
    assert not any("ASYNC" in s for s in ddl(dsql=False))
    assert any(s.startswith("CREATE INDEX ASYNC eintrag_serie_nr") for s in ddl(dsql=True))


def test_reader_statements_map_the_iam_role_and_grant_select():
    arn = "arn:aws:iam::389656351684:role/comics-katalog-leser"
    before, after = reader_statements("katalog_leser", arn)
    assert before == [f"AWS IAM GRANT katalog_leser TO '{arn}'"]  # DSQL rejects GRANT USAGE on the system schema public
    assert after == ["GRANT SELECT ON eintrag TO katalog_leser"]  # after the load: DROP TABLE drops the grant


@pytest.mark.parametrize("role,arn", [("x; DROP TABLE eintrag", "arn:aws:iam::1:role/r"), ("katalog_leser", "arn:' OR 1=1 --")])
def test_reader_statements_reject_anything_but_a_name_and_an_arn(role, arn):
    with pytest.raises(ValueError):
        reader_statements(role, arn)

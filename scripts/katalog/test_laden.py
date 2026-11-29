from decimal import Decimal

from extrahieren import CSV_COLUMNS
from laden import COLUMNS, blocks, rows_from_csv

HEADER = ",".join(CSV_COLUMNS)
COL = {c: i for i, c in enumerate(COLUMNS)}


def test_rows_from_csv_types_values_and_adds_key():
    (r,) = rows_from_csv(HEADER + "\n2027,86,vorkrieg,ADAMSON,,Erich Zander,BQ,1924,,,,,,100.0,50.0,25.0,,\n")
    assert r[COL["z1"]] == Decimal("100.00") and r[COL["seite"]] == 86 and r[COL["jahrgang"]] is None
    assert r[COL["serie_key"]] == "adamson" and r[COL["titel"]] is None and r[COL["verlag"]] == "Erich Zander"


def test_rows_without_series_are_skipped():
    assert rows_from_csv(HEADER + "\n2027,86,vorkrieg,,,,,,,,,,10.0,,,,\n") == []


def test_blocks_respect_dsql_limit():
    assert [len(b) for b in blocks(list(range(1201)))] == [500, 500, 201]

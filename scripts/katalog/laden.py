#!/usr/bin/env python3
"""Load the extracted price catalog (eintraege.csv from extrahieren.py) into the database `katalog`.

Rebuilds the table on every run, so it can be repeated at will (plan docs/plaene/2026-11-29-preiskatalog-lokal.md):

    python scripts/katalog/laden.py --dsn "host=localhost port=5433 dbname=katalog user=n8n password=..." \\
        --csv scripts/katalog/arbeit/eintraege.csv

SQL stays Aurora-DSQL compatible: separate DDL statements, inserts in blocks of 500 rows (DSQL: max 3,000 per transaction).
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from decimal import Decimal
from pathlib import Path
from typing import Iterator

import psycopg
from psycopg import conninfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "comic-helper"))

from comic_helper.katalog import series_key  # noqa: E402

COLUMNS = ["ausgabe", "seite", "abschnitt", "serie", "serie_key", "reihe", "verlag", "format", "erschienen", "jahrgang",
           "nr_von", "nr_bis", "nr_text", "titel", "z1", "z2", "z3", "zuschlag", "hinweis"]
INTS = {"ausgabe", "seite", "jahrgang", "nr_von", "nr_bis"}
PRICES = {"z1", "z2", "z3"}
BLOCK = 500
DDL = [
    "DROP TABLE IF EXISTS eintrag",
    """CREATE TABLE eintrag (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), ausgabe smallint NOT NULL,
  seite smallint NOT NULL, abschnitt text NOT NULL, serie text NOT NULL, serie_key text NOT NULL,
  reihe text, verlag text, format text, erschienen text, jahrgang smallint, nr_von integer, nr_bis integer,
  nr_text text, titel text, z1 numeric(10,2), z2 numeric(10,2), z3 numeric(10,2), zuschlag text, hinweis text)""",
    "CREATE INDEX eintrag_serie_key ON eintrag (serie_key)",  # Aurora DSQL: CREATE INDEX ASYNC
]


def _value(column: str, raw: str):
    if raw == "":
        return None
    if column in INTS:
        return int(float(raw))
    if column in PRICES:
        return Decimal(raw)
    return raw


def rows_from_csv(text: str) -> list[tuple]:
    """Typed rows in COLUMNS order; rows without a series (start of the catalog) cannot be matched and are skipped."""
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r["serie"]:
            continue
        r["serie_key"] = series_key(r["serie"])
        rows.append(tuple(_value(c, r[c]) for c in COLUMNS))
    return rows


def blocks(items: list, size: int = BLOCK) -> Iterator[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def ensure_database(dsn: str) -> None:
    name = conninfo.conninfo_to_dict(dsn).get("dbname", "katalog")
    with psycopg.connect(conninfo.make_conninfo(dsn, dbname="postgres"), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(f'CREATE DATABASE "{name}"')
            print(f"Datenbank {name} angelegt")


def load(dsn: str, rows: list[tuple]) -> int:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for statement in DDL:  # each statement on its own, never mixed with the inserts
            conn.execute(statement)
    insert = f"INSERT INTO eintrag ({', '.join(COLUMNS)}) VALUES ({', '.join(['%s'] * len(COLUMNS))})"
    with psycopg.connect(dsn) as conn:
        for block in blocks(rows):
            with conn.cursor() as cur:
                cur.executemany(insert, block)
            conn.commit()
        return conn.execute("SELECT count(*) FROM eintrag").fetchone()[0]


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", required=True, help="libpq connection string to the catalog database")
    p.add_argument("--csv", required=True, action="append", help="eintraege.csv (repeat for several editions)")
    args = p.parse_args(argv)
    rows = [r for path in args.csv for r in rows_from_csv(Path(path).read_text(encoding="utf-8"))]
    ensure_database(args.dsn)
    count = load(args.dsn, rows)
    print(f"{count} Einträge geladen ({len(rows)} aus {len(args.csv)} Datei(en))")


if __name__ == "__main__":
    main()

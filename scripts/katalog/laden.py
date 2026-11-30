#!/usr/bin/env python3
"""Load the extracted price catalog (eintraege.csv from extrahieren.py) into the database `katalog`.

Rebuilds the table on every run, so it can be repeated at will (plan docs/plaene/2026-11-29-preiskatalog-lokal.md):

    python scripts/katalog/laden.py --dsn "host=localhost port=5433 dbname=katalog user=n8n password=..." \\
        --csv scripts/katalog/arbeit/eintraege.csv

Aurora DSQL (production): the DSN has no password, the IAM token comes from the AWS credentials in the environment
(AWS_PROFILE=admin) and the database user must be `admin`; --leser creates the read-only role for the comic helper:

    AWS_PROFILE=admin python scripts/katalog/laden.py --dsn "host=<id>.dsql.eu-central-1.on.aws dbname=postgres user=admin" \\
        --csv eintraege.csv --leser katalog_leser arn:aws:iam::<account>:role/comics-katalog-leser

SQL stays Aurora-DSQL compatible: separate DDL statements, inserts in blocks of 500 rows (DSQL: max 3,000 per transaction).
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Iterator

import psycopg
from psycopg import conninfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "comic-helper"))

from comic_helper.katalog import DSQL_HOST, conninfo as with_token, expand_issues, series_key  # noqa: E402

COLUMNS = ["ausgabe", "seite", "abschnitt", "serie", "serie_key", "reihe", "verlag", "format", "erschienen", "jahrgang",
           "nr", "nr_text", "titel", "z1", "z2", "z3", "zuschlag", "hinweis", "pruefung"]
INTS = {"ausgabe", "seite", "jahrgang", "nr_von", "nr_bis"}
PRICES = {"z1", "z2", "z3"}
BLOCK = 500
DDL = [
    "DROP TABLE IF EXISTS eintrag",
    """CREATE TABLE eintrag (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), ausgabe smallint NOT NULL,
  seite smallint NOT NULL, abschnitt text NOT NULL, serie text NOT NULL, serie_key text NOT NULL,
  reihe text, verlag text, format text, erschienen text, jahrgang smallint, nr integer,
  nr_text text, titel text, z1 numeric(10,2), z2 numeric(10,2), z3 numeric(10,2), zuschlag text, hinweis text,
  pruefung text NOT NULL)""",
    "CREATE INDEX eintrag_serie_nr ON eintrag (serie_key, nr)",
]
ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
ARN = re.compile(r"^arn:aws:iam::\d{12}:role/[\w+=,.@/-]+$")


def ddl(dsql: bool) -> list[str]:
    """Aurora DSQL builds indexes only asynchronously (CREATE INDEX ASYNC, then wait for the job)."""
    return [s.replace("CREATE INDEX ", "CREATE INDEX ASYNC ") if dsql else s for s in DDL]


def reader_statements(role: str, arn: str) -> tuple[list[str], list[str]]:
    """(before the load, after the load): database role for the IAM role `arn` with read access to `eintrag`.
    The SELECT grant goes after the load because DROP TABLE drops it. Both values end up inside SQL text."""
    if not ROLE.match(role) or not ARN.match(arn):
        raise ValueError("--leser needs a role name like katalog_leser and an IAM role ARN")
    return ([f"AWS IAM GRANT {role} TO '{arn}'", f"GRANT USAGE ON SCHEMA public TO {role}"],
            [f"GRANT SELECT ON eintrag TO {role}"])


def _value(column: str, raw: str):
    if raw == "":
        return None
    if column in INTS:
        return int(float(raw))
    if column in PRICES:
        return Decimal(raw)
    return raw


def rows_from_csv(text: str) -> list[tuple]:
    """One typed row per issue in COLUMNS order ("1, 5-7" gives four rows), so lookups are plain `nr = …`.

    Rows without a series (start of the catalog) cannot be matched and are skipped. A line whose number cannot be
    read stays one row without nr and gets the check flag nummer_unlesbar.
    """
    rows = []
    for raw in csv.DictReader(io.StringIO(text)):
        if not raw.get("serie"):
            continue
        r = {c: _value(c, raw[c] or "") for c in raw if c in INTS | PRICES | set(COLUMNS)}
        r["serie_key"] = series_key(raw["serie"])
        issues = expand_issues(r.get("nr_text"), r.get("nr_von"), r.get("nr_bis"), r.get("jahrgang"))
        if issues is None:
            flags = [f for f in (r.get("pruefung") or "").split(",") if f and f != "ok"] + ["nummer_unlesbar"]
            r["pruefung"], issues = ",".join(flags), [(r.get("jahrgang"), None)]
        r["pruefung"] = r.get("pruefung") or "ok"
        for jahrgang, nr in issues:
            rows.append(tuple({**r, "jahrgang": jahrgang, "nr": nr}.get(c) for c in COLUMNS))
    return rows


def blocks(items: list, size: int = BLOCK) -> Iterator[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def is_dsql(dsn: str) -> bool:
    return bool(DSQL_HOST.match(conninfo.conninfo_to_dict(dsn).get("host", "")))


def connect(dsn: str, **kw) -> psycopg.Connection:
    """An Aurora DSQL token lasts 15 minutes for connecting, an open session up to an hour: one load fits in."""
    return psycopg.connect(with_token(dsn), **kw)


def ensure_database(dsn: str) -> None:
    if is_dsql(dsn):
        return  # DSQL has exactly one database, `postgres`
    name = conninfo.conninfo_to_dict(dsn).get("dbname", "katalog")
    with psycopg.connect(conninfo.make_conninfo(dsn, dbname="postgres"), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(f'CREATE DATABASE "{name}"')
            print(f"Datenbank {name} angelegt")


def _tolerate_existing(conn: psycopg.Connection, statement: str) -> None:
    try:
        conn.execute(statement)
    except psycopg.Error as e:  # a repeated run: the role or the mapping exists already
        if "already" not in str(e).lower():
            raise


def load(dsn: str, rows: list[tuple], reader: tuple[str, str] | None = None) -> int:
    dsql = is_dsql(dsn)
    before, after = reader_statements(*reader) if reader else ([], [])
    with connect(dsn, autocommit=True) as conn:
        if reader:
            _tolerate_existing(conn, f"CREATE ROLE {reader[0]} WITH LOGIN")
            for statement in before:
                _tolerate_existing(conn, statement)
        for statement in ddl(dsql):  # each statement on its own, never mixed with the inserts
            result = conn.execute(statement)
            if dsql and statement.startswith("CREATE INDEX ASYNC"):
                conn.execute("SELECT sys.wait_for_job(%s)", (str(result.fetchone()[0]),))
    insert = f"INSERT INTO eintrag ({', '.join(COLUMNS)}) VALUES ({', '.join(['%s'] * len(COLUMNS))})"
    with connect(dsn) as conn:
        for block in blocks(rows):
            with conn.cursor() as cur:
                cur.executemany(insert, block)
            conn.commit()
        count = conn.execute("SELECT count(*) FROM eintrag").fetchone()[0]
    if after:
        with connect(dsn, autocommit=True) as conn:
            for statement in after:
                conn.execute(statement)
    return count


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", required=True, help="libpq connection string to the catalog database")
    p.add_argument("--csv", required=True, action="append", help="eintraege.csv (repeat for several editions)")
    p.add_argument("--leser", nargs=2, metavar=("ROLLE", "IAM_ROLLEN_ARN"),
                   help="Aurora DSQL: database role for the IAM role the comic helper assumes, with read access")
    args = p.parse_args(argv)
    rows = [r for path in args.csv for r in rows_from_csv(Path(path).read_text(encoding="utf-8"))]
    ensure_database(args.dsn)
    count = load(args.dsn, rows, tuple(args.leser) if args.leser else None)
    print(f"{count} Einträge geladen ({len(rows)} aus {len(args.csv)} Datei(en))")


if __name__ == "__main__":
    main()

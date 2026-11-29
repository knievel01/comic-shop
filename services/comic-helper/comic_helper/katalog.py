"""Price suggestion from the printed comic price catalog (ADR-0004 reference data, ADR-0011).

The catalog lives in a Postgres-compatible database (sandbox: database `katalog`, loaded by scripts/katalog/laden.py).
SQL stays Aurora-DSQL compatible: no extensions, fuzzy title matching happens here in Python.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
import unicodedata

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger(__name__)

ARTICLE = re.compile(r"^(der|die|das|ein|eine|the|le|la|les|el|il) ")
SERIES_TTL_S = 24 * 3600
MAX_RANGE = 2000  # longer printed ranges are treated as misread
COLUMNS = "ausgabe, seite, serie, serie_key, reihe, verlag, jahrgang, nr, nr_text, titel, z1, pruefung"


def series_key(text: str) -> str:
    """Comparable form of a series title: ASCII, lower case, no leading article, letters/digits/spaces only."""
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    s = " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())
    return ARTICLE.sub("", s)


def _connect(dsn: str) -> psycopg.Connection:
    # the only place that opens connections (Aurora DSQL would pass an IAM token as password here)
    return psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row)


class Catalog:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._series: dict[str, str] | None = None
        self._loaded = 0.0

    def series(self) -> dict[str, str]:
        """series_key -> printed series title, cached for a day."""
        if self._series is None or time.monotonic() - self._loaded > SERIES_TTL_S:
            with _connect(self.dsn) as conn:
                rows = conn.execute("SELECT DISTINCT serie_key, serie FROM eintrag").fetchall()
            self._series = {r["serie_key"]: r["serie"] for r in rows}
            self._loaded = time.monotonic()
        return self._series

    def entries(self, keys: list[str], nr: int | None) -> list[dict]:
        """Rows of these series from the newest edition: issue `nr`, or without a number all rows that have no nr
        plus the only row of single-row series (flag `einzeln`). One row per issue, see scripts/katalog/laden.py."""
        if not keys:
            return []
        marks = ", ".join(["%s"] * len(keys))
        newest = "ausgabe = (SELECT max(ausgabe) FROM eintrag)"
        with _connect(self.dsn) as conn:
            if nr is not None:
                return conn.execute(f"SELECT {COLUMNS} FROM eintrag WHERE serie_key IN ({marks}) AND nr = %s "
                                    f"AND {newest}", [*keys, nr]).fetchall()
            single = (f"SELECT serie_key FROM eintrag WHERE serie_key IN ({marks}) AND {newest} "
                      "GROUP BY serie_key HAVING count(*) = 1")
            return conn.execute(f"SELECT {COLUMNS}, serie_key IN ({single}) AS einzeln FROM eintrag "
                                f"WHERE serie_key IN ({marks}) AND {newest} AND (nr IS NULL OR serie_key IN ({single}))",
                                [*keys, *keys, *keys]).fetchall()


YEAR_LIST = re.compile(r"^(?:\s*(?:18|19|20)\d\d\s*:[^;]+;?)+$")
COMMENT = re.compile(r"\((?![\d\s]*\))[^)]*\)")         # "(2. Aufl.)", but not "(3)"
PREFIXES = [re.compile(r"^\d+\.(?:\s*-\s*\d+\.)?\s*Jg\.\s*"), re.compile(r"^(?:SC|HC|Bd\.?|Nr\.?|Heft)\s*:?\s*", re.I)]
VARIANT = re.compile(r"\s+VC(?:\s+[A-Z])?$")


def _numbers(text: str) -> list[int] | None:
    """ "1, 5-7", "(3)", "1/2" (double issue) -> issue numbers in printed order; None if not a plain number list."""
    out: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if m := re.fullmatch(r"\(?(\d+)\)?(?:\s*[-–]\s*\(?(\d+)\)?)?", part):
            lo, hi = int(m[1]), int(m[2] or m[1])
            if hi < lo or hi - lo > MAX_RANGE:
                return None
            out += range(lo, hi + 1)
        elif (m := re.fullmatch(r"(\d+)/(\d+)", part)) and int(m[2]) == int(m[1]) + 1:
            out += [int(m[1]), int(m[2])]
        else:
            return None
    return out


def expand_issues(nr_text: str | None, nr_von: int | None, nr_bis: int | None,
                  jahrgang: int | None) -> list[tuple[int | None, int | None]] | None:
    """(jahrgang, nr) for every issue a printed catalog line covers; [(jahrgang, None)] without a number,
    None if the line has a number we cannot read ("3211-A.3B", "35/49") - such lines never match an issue."""
    text = COMMENT.sub("", (nr_text or "")).strip()
    text = re.sub(r"^\d+\.\s*Jg\.\s*(?=(?:18|19|20)\d\d\s*:)", "", text)  # "1. Jg. 1972: 26-47"
    if YEAR_LIST.match(text):
        pairs = []
        for part in filter(None, (p.strip() for p in text.split(";"))):
            year, numbers = part.split(":", 1)
            found = _numbers(numbers)
            if found is None:
                return None
            pairs += [(int(year), n) for n in found]
        return pairs
    for prefix in PREFIXES:
        text = prefix.sub("", text)
    text = VARIANT.sub("", text).strip()
    if not text and nr_von is None:
        return [(jahrgang, None)]
    found = _numbers(text) if text else None
    if found is None and nr_von is not None and (nr_bis or nr_von) - nr_von <= MAX_RANGE:
        found = list(range(nr_von, (nr_bis or nr_von) + 1))  # the model's reading as fallback
    return None if found is None else [(jahrgang, n) for n in found]


def _numbered(entry: dict) -> bool:
    """Any printed number counts, also ones we cannot parse ("42/1-42/2", "Sonderheft 2")."""
    return entry["nr"] is not None or bool(re.search(r"\d", entry["nr_text"] or ""))


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def matches(proposal: dict, catalog, cfg: dict) -> list[dict]:
    """Best matching catalog entries for a recognized comic, best first, at most 3."""
    key = series_key(proposal.get("titel") or "")
    if not key:
        return []
    cutoff = float(cfg["katalog"]["mindest_aehnlichkeit"])
    candidates = difflib.get_close_matches(key, list(catalog.series()), n=5, cutoff=cutoff)
    issue = str(proposal.get("ausgabe") or "")
    if issue.isdigit():
        entries = catalog.entries(candidates, int(issue))
    else:  # without a number: unnumbered lines, or the only line of a series
        entries = [x for x in catalog.entries(candidates, None) if x["einzeln"] or not _numbered(x)]
    entries = [x for x in entries if x["z1"] is not None]
    verlag, jahr = series_key(proposal.get("verlag") or ""), proposal.get("jahr")
    sub = series_key(proposal.get("untertitel") or "")

    def sub_series(x: dict) -> float:  # sub-series (reihe) vs. recognized subtitle; without subtitle the main series
        return _ratio(sub, series_key(x["reihe"] or "")) if sub else float(x["reihe"] is None)

    entries.sort(key=lambda x: (-_ratio(key, x["serie_key"]),
                                -sub_series(x),
                                not (x["jahrgang"] is not None and x["jahrgang"] == jahr),
                                -_ratio(verlag, series_key(x["verlag"] or "")) if verlag else 0,
                                x["titel"] is not None,  # the plain issue before variants (VC, Nullnummer, ...)
                                x["seite"]))
    return entries[:3]


def _describe(x: dict) -> str:
    parts = [f"Katalog {x['ausgabe']}, S. {x['seite']}: {x['serie']}" + (f" – {x['reihe']}" if x["reihe"] else "")]
    parts += [p for p in (x["verlag"], f"Nr. {x['nr_text']}" if x["nr_text"] else "", x["titel"]) if p]
    check = x.get("pruefung") or "ok"
    return (" · ".join(parts) + (f" ({x['jahrgang']})" if x["jahrgang"] else "")
            + (f" – bitte im Katalog prüfen: {check}" if check != "ok" else ""))


def suggest(proposal: dict, cfg: dict, catalog) -> dict | None:
    """Price suggestion in the format of marktpreis.suggest(); None without catalog, match or on database errors."""
    if catalog is None:
        return None
    try:
        found = matches(proposal, catalog, cfg)
    except psycopg.Error as e:
        log.warning("catalog lookup failed: %s", e)
        return None
    if not found:
        return None
    best, rest = found[0], found[1:]
    hint = _describe(best)
    notiz = f"Preis aus dem Comic-Preiskatalog: {hint}, Zustand 1 = {float(best['z1']):.2f} €."
    if rest:
        notiz += "\nWeitere Treffer: " + "; ".join(f"{_describe(x)} = {float(x['z1']):.2f} €" for x in rest)
    return {"basis_z1": float(best["z1"]), "quelle": "katalog", "beleg": "", "hinweis": hint, "notiz": notiz,
            "alternativen": [{"basis_z1": float(x["z1"]), "hinweis": _describe(x)} for x in rest]}

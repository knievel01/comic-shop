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
PREFIX = re.compile(r"^(SC|HC|Bd\.?|Nr\.?|Heft)\s*:?\s*", re.I)
NUMBER = r"\(?\d+\)?(?:\s*[-–]\s*\(?\d+\)?)?"
NUMBER_LIST = re.compile(rf"^{NUMBER}(?:\s*,\s*{NUMBER})*$")
MAX_RANGE = 2000
COLUMNS = "ausgabe, seite, serie, serie_key, reihe, verlag, jahrgang, nr_von, nr_bis, nr_text, titel, z1"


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

    def entries(self, keys: list[str]) -> list[dict]:
        """All entries of these series from the newest catalog edition."""
        if not keys:
            return []
        marks = ", ".join(["%s"] * len(keys))
        with _connect(self.dsn) as conn:
            return conn.execute(f"SELECT {COLUMNS} FROM eintrag WHERE serie_key IN ({marks}) "
                                "AND ausgabe = (SELECT max(ausgabe) FROM eintrag)", keys).fetchall()


def issue_numbers(entry: dict) -> set[int]:
    """Issue numbers an entry covers: nr_von..nr_bis, else read from the printed text ("1, 5-7", "SC: (1)", "2-4 VC")."""
    if entry["nr_von"] is not None:
        lo, hi = entry["nr_von"], entry["nr_bis"] or entry["nr_von"]
        return set(range(lo, hi + 1)) if hi - lo <= MAX_RANGE else set()  # misread range: compare, don't enumerate
    text = PREFIX.sub("", (entry["nr_text"] or "").strip())
    text = re.sub(r"\s+VC$", "", text)
    if not NUMBER_LIST.match(text):
        return set()  # e.g. "1930: 14, 16" (by year) or "Sonderheft"
    numbers: set[int] = set()
    for part in text.split(","):
        bounds = [int(b) for b in re.findall(r"\d+", part)]
        if bounds[-1] - bounds[0] <= MAX_RANGE:
            numbers.update(range(bounds[0], bounds[-1] + 1))
    return numbers


def _covers(entry: dict, n: int) -> bool:
    if entry["nr_von"] is not None:
        return entry["nr_von"] <= n <= (entry["nr_bis"] or entry["nr_von"])
    return n in issue_numbers(entry)


def _numbered(entry: dict) -> bool:
    """Any printed number counts, also ones we cannot parse ("1930: 14, 16", "42/1-42/2", "Sonderheft 2")."""
    return entry["nr_von"] is not None or bool(re.search(r"\d", entry["nr_text"] or ""))


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def matches(proposal: dict, catalog, cfg: dict) -> list[dict]:
    """Best matching catalog entries for a recognized comic, best first, at most 3."""
    key = series_key(proposal.get("titel") or "")
    if not key:
        return []
    cutoff = float(cfg["katalog"]["mindest_aehnlichkeit"])
    candidates = difflib.get_close_matches(key, list(catalog.series()), n=5, cutoff=cutoff)
    entries = [x for x in catalog.entries(candidates) if x["z1"] is not None]
    issue = str(proposal.get("ausgabe") or "")
    if issue.isdigit():
        entries = [x for x in entries if _covers(x, int(issue))]
    else:
        per_series: dict[str, int] = {}
        for x in entries:
            per_series[x["serie_key"]] = per_series.get(x["serie_key"], 0) + 1
        entries = [x for x in entries if not _numbered(x) or per_series[x["serie_key"]] == 1]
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
    return " · ".join(parts) + (f" ({x['jahrgang']})" if x["jahrgang"] else "")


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

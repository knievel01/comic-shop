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

import boto3
import psycopg
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import conninfo as pg_conninfo
from psycopg.rows import dict_row

log = logging.getLogger(__name__)

ARTICLE = re.compile(r"^(der|die|das|ein|eine|the|le|la|les|el|il) ")
SERIES_TTL_S = 24 * 3600
MAX_RANGE = 2000  # longer printed ranges are treated as misread
COLUMNS = "ausgabe, seite, abschnitt, serie, serie_key, reihe, verlag, jahrgang, nr, nr_text, titel, z1, z2, z3, pruefung"


def series_key(text: str) -> str:
    """Comparable form of a series title: ASCII, lower case, no leading article, letters/digits/spaces only."""
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    s = " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())
    return ARTICLE.sub("", s)


DSQL_HOST = re.compile(r"^[a-z0-9]+\.dsql\.([a-z0-9-]+)\.on\.aws$")


def conninfo(dsn: str, role_arn: str = "") -> str:
    """Aurora DSQL has no passwords: the DSN gets a short-lived IAM token (15 min) as password. A reader takes the IAM
    role `role_arn` first (DSQL maps database roles to IAM roles); user `admin` (laden.py) uses its own credentials.
    Any other DSN (local Postgres) stays as it is."""
    params = pg_conninfo.conninfo_to_dict(dsn)
    m = DSQL_HOST.match(params.get("host", ""))
    if not m or params.get("password"):
        return dsn
    host, region = params["host"], m.group(1)
    creds = {}
    if params.get("user") != "admin" and role_arn:
        c = boto3.client("sts", region_name=region).assume_role(
            RoleArn=role_arn, RoleSessionName="comic-helper", DurationSeconds=900)["Credentials"]
        creds = {"aws_access_key_id": c["AccessKeyId"], "aws_secret_access_key": c["SecretAccessKey"],
                 "aws_session_token": c["SessionToken"]}
    dsql = boto3.client("dsql", region_name=region, **creds)
    token = (dsql.generate_db_connect_admin_auth_token(host, region) if params.get("user") == "admin"
             else dsql.generate_db_connect_auth_token(host, region))
    return pg_conninfo.make_conninfo(dsn, password=token, sslmode="require")


def _connect(dsn: str, role_arn: str = "") -> psycopg.Connection:
    # the only place that opens connections
    return psycopg.connect(conninfo(dsn, role_arn), connect_timeout=5, row_factory=dict_row)


class Catalog:
    def __init__(self, dsn: str, role_arn: str = "") -> None:
        self.dsn, self.role_arn = dsn, role_arn
        self._series: dict[str, str] | None = None
        self._loaded = 0.0

    def series(self) -> dict[str, str]:
        """series_key -> printed series title, cached for a day."""
        if self._series is None or time.monotonic() - self._loaded > SERIES_TTL_S:
            with _connect(self.dsn, self.role_arn) as conn:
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
        with _connect(self.dsn, self.role_arn) as conn:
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


FIRST = re.compile(r"\b1\.(?:\s*(?:[/+–-]|und)\s*\d+\.)?\s*Aufl|\bErst(?:aufl|ausg)", re.I)
LATER = re.compile(r"\b(?:[2-9]|\d{2,})\.,?\s*(?:[^\W\d]+\.?\s+)?Aufl|\bh(?:ö|oe)h(?:\.|ere)\s*Aufl|\bspätere\s+Aufl"
                   r"|\b(?:Zweit|Neu|Nach)(?:aufl|ausg)|\bNachdr|\bNd\b|Reprint|Faksimile", re.I)
FROM_TO = re.compile(r"Aufl\w*\.?\s+(ab|bis)\s+Bd\.\s*(\d+)", re.I)


def is_first_edition(x: dict) -> bool | None:
    """What the printed line says about issue `nr`: first edition, later printing, or None (nothing, or both)."""
    nr, nr_text, titel = x["nr"], x["nr_text"] or "", x["titel"] or ""
    parts = re.split(r",\s*(?![^()]*\))", nr_text)
    if nr is not None and len(parts) > 1:  # "1-4 (2. Aufl.), 5-88": the note belongs to the numbers in front of it
        numbers = [[n for _, n in expand_issues(p, None, None, None) or []] for p in parts]
        flat = [n for ns in numbers for n in ns if n is not None]
        # the only note at the end of an ascending list covers all of it: "31, 33, 36 (1. Aufl.)"
        if [p for p in parts if COMMENT.search(p)] != parts[-1:] or flat != sorted(flat):
            nr_text = " ".join(p for p, ns in zip(parts, numbers) if nr in ns)
    if nr is not None and (m := FROM_TO.search(titel)) and (nr < int(m[2]) if m[1].lower() == "ab" else nr > int(m[2])):
        titel = ""
    text = " | ".join((nr_text, titel, x["reihe"] or ""))
    first, later = bool(FIRST.search(text)), bool(LATER.search(text))
    return None if first == later else first


def _wanted_edition(proposal: dict) -> bool | None:
    """The reviewer's answer to "Erstausgabe"; None = not answered."""
    return {"ja": True, "nein": False}.get(proposal.get("erstausgabe"))


def _numbered(entry: dict) -> bool:
    """Any printed number counts, also ones we cannot parse ("42/1-42/2", "Sonderheft 2")."""
    return entry["nr"] is not None or bool(re.search(r"\d", entry["nr_text"] or ""))


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


NOTE = re.compile(r"\(([^)]*)\)")
SECONDARY = {"sekundaerliteratur", "sammelmappen"}  # books about comics, club articles: after the comics themselves
SHOWN = 5  # best entry and alternatives offered in the review form
PUBLISHER_MIN = 0.7
PUBLISHER_WORDS = re.compile(r"\b(verlag|verlags|media|gmbh|ag|kg|co)\b")  # not in the catalog: "Egmont Ehapa Verlag"
SUB_SERIES_MIN = 0.7
DOUBTS = {"preis_unbestaetigt", "unleserlich", "nummer_unlesbar", "serie_pruefen", "hauptserie_unbekannt", "reihenfolge"}


def _aliases(serie: str) -> set[str]:
    """Keys a series is found by: as printed, and without its note in brackets ("BATMAN (Panini)" -> "batman")."""
    return {k for k in (series_key(serie), series_key(NOTE.sub(" ", serie or ""))) if k}


_alias_cache: tuple[object, dict[str, set[str]]] = (None, {})


def _alias_map(series: dict[str, str]) -> dict[str, set[str]]:
    """alias -> series keys, built once per loaded series list."""
    global _alias_cache
    if _alias_cache[0] is not series:
        aliases: dict[str, set[str]] = {}
        for key, serie in series.items():
            for a in _aliases(serie) | {key}:
                aliases.setdefault(a, set()).add(key)
        _alias_cache = (series, aliases)
    return _alias_cache[1]


def _issue(proposal: dict) -> tuple[int | None, int | None]:
    """(issue number, year) from the recognized issue: "12", "1987/23" (year/issue), "21/3" (volume/issue)."""
    issue, year = str(proposal.get("ausgabe") or "").strip(), proposal.get("jahr")
    if issue.isdigit():
        return int(issue), year
    if m := re.fullmatch(r"(\d{1,4})\s*/\s*(\d{1,4})", issue):
        a, b = int(m[1]), int(m[2])
        if b == a + 1 and a < 1800:
            return a, year  # double issue "12/13"
        return b, a  # catalog year lists and volume numbers both sit in jahrgang
    return None, year


def matches(proposal: dict, catalog, cfg: dict) -> list[dict]:
    """Matching catalog entries for a recognized comic, best first."""
    key = series_key(proposal.get("titel") or "")
    if not key:
        return []
    cutoff = float(cfg["katalog"]["mindest_aehnlichkeit"])
    aliases = _alias_map(catalog.series())
    candidates = sorted({k for a in difflib.get_close_matches(key, list(aliases), n=8, cutoff=cutoff) for k in aliases[a]})
    nr, jahr = _issue(proposal)
    if nr is not None:
        entries = catalog.entries(candidates, nr)
    else:  # without a number: unnumbered lines, or the only line of a series
        entries = [x for x in catalog.entries(candidates, None) if x["einzeln"] or not _numbered(x)]
    entries = [x for x in entries if x["z1"] is not None]
    verlag, sub = series_key(proposal.get("verlag") or ""), series_key(proposal.get("untertitel") or "")

    def title(x: dict) -> float:
        return max(_ratio(key, a) for a in _aliases(x["serie"]) | {x["serie_key"]})

    def sub_series(x: dict) -> float:
        """A sub-series (reihe) only wins when the recognized subtitle names it; a story title ("Die goldene Sichel")
        keeps the main series."""
        if x["reihe"] is None:
            return 0.5
        return 1.0 if sub and _ratio(sub, series_key(x["reihe"])) >= SUB_SERIES_MIN else 0.0

    wanted = _wanted_edition(proposal)

    def edition(x: dict) -> int:  # the wanted edition, then lines that name none, then the other edition
        found = is_first_edition(x) if wanted is not None else None
        return 1 if found is None else 0 if found is wanted else 2

    def publisher(x: dict) -> float:  # the publisher may also be the note of the series: "SIGURD (Hethke)"
        texts = [series_key(t) for t in (x["verlag"], " ".join(NOTE.findall(x["serie"] or ""))) if t]
        names = {verlag, " ".join(PUBLISHER_WORDS.sub(" ", verlag).split())} - {""}
        scores = [1.0 if f" {n} " in f" {t} " else _ratio(n, t) for t in texts if t for n in names]
        return max((v for v in scores if v >= PUBLISHER_MIN), default=0.0)  # "Ehapa" vs "Delta" (0.4) is noise

    entries.sort(key=lambda x: (-title(x),
                                x.get("abschnitt") in SECONDARY,
                                -sub_series(x),
                                not (x["jahrgang"] is not None and x["jahrgang"] == jahr),
                                -publisher(x) if verlag else 0,
                                edition(x),
                                float(x["z1"]),  # several printings/variants: the cheapest, the range goes into the hint
                                x["seite"]))
    return entries


def _euro(v) -> str:
    return f"{float(v):.2f}".replace(".", ",").removesuffix(",00")


def _describe(x: dict) -> str:
    parts = [f"Katalog {x['ausgabe']}, S. {x['seite']}: {x['serie']}" + (f" – {x['reihe']}" if x["reihe"] else "")]
    parts += [p for p in (x["verlag"], f"Nr. {x['nr_text']}" if x["nr_text"] else "", x["titel"]) if p]
    doubts = [f for f in (x.get("pruefung") or "").split(",") if f in DOUBTS]  # not "serie_geerbt", "korrigiert"
    return (" · ".join(parts) + (f" ({x['jahrgang']})" if x["jahrgang"] else "")
            + (f" – bitte im Katalog prüfen: {', '.join(doubts)}" if doubts else ""))


def suggest(proposal: dict, cfg: dict, catalog) -> dict | None:
    """Price suggestion in the format of marktpreis.suggest(); None without catalog, match or on database errors."""
    if catalog is None:
        return None
    try:
        found = matches(proposal, catalog, cfg)
    except (psycopg.Error, BotoCoreError, ClientError) as e:
        log.warning("catalog lookup failed: %s", e)
        return None
    if not found:
        return None
    best, rest = found[0], found[1:SHOWN]
    hint = _describe(best)
    variant = lambda x: (x["serie_key"], x["nr"], x["reihe"], x["jahrgang"])  # noqa: E731
    same = [x for x in found if variant(x) == variant(best)]
    if (wanted := _wanted_edition(proposal)) is not None:
        edition = is_first_edition(best)
        same = [x for x in same if is_first_edition(x) is edition]
        if edition is None:
            hint += " – die Auflage nennt der Katalog hier nicht, bitte prüfen"
        elif edition is not wanted:
            hint += " – im Katalog steht nur die andere Auflage, bitte prüfen"
    if best["nr"] is not None and len({float(x["z1"]) for x in same}) > 1:
        hint += (f" – {len(same)} Einträge für Nr. {best['nr']}: {_euro(min(x['z1'] for x in same))}–"
                 f"{_euro(max(x['z1'] for x in same))} €, bitte Auflage/Variante prüfen")
    notiz = f"Preis aus dem Comic-Preiskatalog: {hint}, Zustand 1 = {float(best['z1']):.2f} €."
    if rest:
        notiz += "\nWeitere Treffer: " + "; ".join(f"{_describe(x)} = {float(x['z1']):.2f} €" for x in rest)
    return {"basis_z1": float(best["z1"]), "quelle": "katalog", "hinweis": hint, "notiz": notiz,
            "zustandspreise": _condition_prices(best), "fundstelle": _place(best),
            "alternativen": [{"basis_z1": float(x["z1"]), "hinweis": _describe(x), "zustandspreise": _condition_prices(x),
                              "fundstelle": _place(x)}
                             for x in rest]}


def _condition_prices(x: dict) -> dict[str, float]:
    """The catalog's own prices per condition; they are final prices."""
    return {str(z): float(x[f"z{z}"]) for z in (1, 2, 3) if x.get(f"z{z}") is not None}


def _place(x: dict) -> dict:
    """Where the entry is printed, for its picture in the review (katalogbild)."""
    return {"ausgabe": x["ausgabe"], "seite": x["seite"], "serie": x["serie"], "nr_text": x["nr_text"], "titel": x["titel"],
            "preise": list(_condition_prices(x).values())}

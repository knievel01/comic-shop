import logging

import psycopg

from comic_helper.katalog import expand_issues, series_key, suggest

CFG = {"katalog": {"mindest_aehnlichkeit": 0.8}}


def prop(titel, ausgabe, jahr, verlag=""):
    return {"titel": titel, "ausgabe": ausgabe, "jahr": jahr, "verlag": verlag}


def e(serie, nr_von=None, nr_bis=None, z1=None, seite=100, jahrgang=None, verlag=None, nr_text=None, titel=None):
    if nr_text is None:
        nr_text = "" if nr_von is None else f"{nr_von}-{nr_bis}" if nr_bis and nr_bis != nr_von else str(nr_von)
    return {"ausgabe": 2027, "seite": seite, "serie": serie, "serie_key": series_key(serie), "reihe": None,
            "verlag": verlag,
            "jahrgang": jahrgang, "nr_von": nr_von, "nr_bis": nr_bis, "nr_text": nr_text, "titel": titel, "z1": z1}


class FakeCatalog:
    """Stands in for katalog.Catalog: printed lines are expanded to one row per issue like laden.py does."""

    def __init__(self, *entries, error=None):
        self._error = error
        self._rows = []
        for x in entries:
            issues = expand_issues(x["nr_text"], x.get("nr_von"), x.get("nr_bis"), x["jahrgang"]) or [(x["jahrgang"], None)]
            self._rows += [{**{k: v for k, v in x.items() if k not in ("nr_von", "nr_bis")}, "jahrgang": j, "nr": n,
                            "pruefung": "ok"} for j, n in issues]

    def series(self):
        if self._error:
            raise self._error
        return {x["serie_key"]: x["serie"] for x in self._rows}

    def entries(self, keys, nr):
        rows = [x for x in self._rows if x["serie_key"] in keys]
        count = {k: sum(1 for x in rows if x["serie_key"] == k) for k in keys}
        if nr is not None:
            return [x for x in rows if x["nr"] == nr]
        return [{**x, "einzeln": count[x["serie_key"]] == 1} for x in rows
                if x["nr"] is None or count[x["serie_key"]] == 1]


def fake(*entries, error=None):
    return FakeCatalog(*entries, error=error)


def test_series_key_ignores_case_umlauts_and_articles():
    assert series_key("Die Abenteuer des Prof. Gütterli") == "abenteuer des prof gutterli"
    assert series_key("MICKY MAUS") == series_key("Micky  Maus") == "micky maus"


def test_suggest_finds_issue_in_range():
    hint = suggest(prop("Micky Maus", "12", 1958), CFG, fake(e("MICKY MAUS", 1, 52, z1=30, seite=123, jahrgang=1958)))
    assert hint["basis_z1"] == 30.0 and hint["quelle"] == "katalog" and hint["beleg"] == ""
    assert "S. 123" in hint["hinweis"] and "Nr. 1-52" in hint["hinweis"] and "(1958)" in hint["hinweis"]
    assert hint["alternativen"] == [] and "S. 123" in hint["notiz"]


def test_suggest_prefers_matching_year():                  # Review Focus 2
    hint = suggest(prop("Micky Maus", "12", 1958), CFG, fake(
        e("MICKY MAUS", 1, 52, z1=25, jahrgang=1959, seite=124), e("MICKY MAUS", 1, 52, z1=30, jahrgang=1958)))
    assert hint["basis_z1"] == 30.0 and hint["alternativen"][0]["basis_z1"] == 25.0


def test_suggest_prefers_matching_publisher():             # Review Focus 2
    hint = suggest(prop("Micky Maus", "12", 1958, verlag="Ehapa"), CFG, fake(
        e("MICKY MAUS", 1, 52, z1=5, verlag="Condor"), e("MICKY MAUS", 1, 52, z1=30, verlag="Ehapa, Stuttgart")))
    assert hint["basis_z1"] == 30.0


def test_suggest_without_issue_number_needs_unambiguous_entry():   # Review Focus 3
    two = fake(e("ASTERIX", 1, 1, z1=50), e("ASTERIX", 2, 2, z1=20))
    assert suggest(prop("Asterix", "", None), CFG, two) is None
    assert suggest(prop("Ein Fall für Fix", "", None), CFG, fake(e("EIN FALL FÜR FIX", z1=12)))["basis_z1"] == 12.0


def test_suggest_skips_entries_without_z1():               # Review Focus 5
    assert suggest(prop("Micky Maus", "12", None), CFG, fake(e("MICKY MAUS", 1, 52, z1=None))) is None


def test_suggest_none_without_title_match():
    assert suggest(prop("Asterix", "12", None), CFG, fake(e("MICKY MAUS", 1, 52, z1=30))) is None


def test_suggest_none_when_number_outside_ranges():
    assert suggest(prop("Micky Maus", "99", None), CFG, fake(e("MICKY MAUS", 1, 52, z1=30))) is None


def test_suggest_db_error_returns_none(caplog):            # Review Focus 4
    with caplog.at_level(logging.WARNING):
        hint = suggest(prop("Micky Maus", "12", None), CFG, fake(error=psycopg.OperationalError("connection refused")))
    assert hint is None and "catalog lookup failed" in caplog.text


def test_suggest_disabled_without_catalog():
    assert suggest(prop("Micky Maus", "12", 1958), CFG, None) is None


def test_suggest_prefers_plain_issue_over_variant():
    hint = suggest(prop("Firestorm", "1", None), CFG, fake(
        e("FIRESTORM", 1, 1, z1=30, titel="VC (CA 2012, 222 Ex.)"), e("FIRESTORM", 1, 3, z1=20)))
    assert hint["basis_z1"] == 20.0 and hint["alternativen"][0]["basis_z1"] == 30.0


def test_suggest_matches_issue_from_printed_text():
    hint = suggest(prop("Marvel Now!", "3", None), CFG, fake(e("Marvel Now!", z1=12, nr_text="SC: 1-2"),
                                                             e("Marvel Now!", z1=14, nr_text="SC: 3-4")))
    assert hint["basis_z1"] == 14.0
    assert suggest(prop("Marvel Now!", "", None), CFG, fake(e("Marvel Now!", z1=12, nr_text="SC: 1-2"),
                                                            e("Marvel Now!", z1=14, nr_text="SC: 3-4"))) is None


def test_suggest_ranks_sub_series_by_subtitle():
    entries = (e("MASTERS OF THE UNIVERSE", 1, 4, z1=5), dict(e("MASTERS OF THE UNIVERSE", 1, 4, z1=9), reihe="Revelation"))
    with_sub = suggest(dict(prop("Masters of the Universe", "2", None), untertitel="Revelation"), CFG, fake(*entries))
    without = suggest(prop("Masters of the Universe", "2", None), CFG, fake(*entries))
    assert with_sub["basis_z1"] == 9.0 and "Revelation" in with_sub["hinweis"] and without["basis_z1"] == 5.0


def test_suggest_without_issue_number_ignores_unparsable_numbered_entries():   # review finding 1
    catalog = fake(e("MICKY MAUS", 1, 52, z1=30), e("MICKY MAUS", 53, 99, z1=20),
                   e("MICKY MAUS", z1=900, nr_text="1930: 14, 16"), e("MICKY MAUS", z1=40, nr_text="42/1-42/2"))
    assert suggest(prop("Micky Maus", "", None), CFG, catalog) is None


def test_misread_huge_range_never_matches():              # review finding (re-graded): misread nr_bis
    assert suggest(prop("Micky Maus", "7", None), CFG, fake(e("MICKY MAUS", 1, 10**6, z1=5, nr_text="?"))) is None


def test_suggest_finds_issue_in_a_year_list():
    hint = suggest(prop("A-I-Z", "16", 1930), CFG, fake(e("A-I-Z", z1=100, nr_text="1930: 14, 16; 1931: 8")))
    assert hint["basis_z1"] == 100.0 and "1930: 14, 16" in hint["hinweis"]


def test_hint_shows_the_check_status_when_not_ok():
    catalog = fake(e("MICKY MAUS", 1, 52, z1=30))
    catalog._rows = [{**x, "pruefung": "preis_unbestaetigt"} for x in catalog._rows]
    hint = suggest(prop("Micky Maus", "12", None), CFG, catalog)
    assert "bitte im Katalog prüfen: preis_unbestaetigt" in hint["hinweis"]
    assert "prüfen" not in suggest(prop("Micky Maus", "12", None), CFG, fake(e("MICKY MAUS", 1, 52, z1=30)))["hinweis"]

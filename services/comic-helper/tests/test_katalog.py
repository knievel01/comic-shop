import logging

import psycopg

from psycopg.conninfo import conninfo_to_dict

from comic_helper import katalog
from comic_helper.katalog import expand_issues, series_key, suggest

CFG = {"katalog": {"mindest_aehnlichkeit": 0.8}}


def prop(titel, ausgabe, jahr, verlag=""):
    return {"titel": titel, "ausgabe": ausgabe, "jahr": jahr, "verlag": verlag}


def e(serie, nr_von=None, nr_bis=None, z1=None, seite=100, z2=None, z3=None, jahrgang=None, verlag=None, nr_text=None, titel=None,
      abschnitt="nachkrieg", pruefung="ok"):
    if nr_text is None:
        nr_text = "" if nr_von is None else f"{nr_von}-{nr_bis}" if nr_bis and nr_bis != nr_von else str(nr_von)
    return {"ausgabe": 2027, "seite": seite, "serie": serie, "serie_key": series_key(serie), "reihe": None,
            "verlag": verlag,
            "jahrgang": jahrgang, "nr_von": nr_von, "nr_bis": nr_bis, "nr_text": nr_text, "titel": titel, "z1": z1,
            "z2": z2, "z3": z3, "abschnitt": abschnitt, "pruefung": pruefung}


class FakeCatalog:
    """Stands in for katalog.Catalog: printed lines are expanded to one row per issue like laden.py does."""

    def __init__(self, *entries, error=None):
        self._error = error
        self._rows = []
        for x in entries:
            issues = expand_issues(x["nr_text"], x.get("nr_von"), x.get("nr_bis"), x["jahrgang"]) or [(x["jahrgang"], None)]
            self._rows += [{**{k: v for k, v in x.items() if k not in ("nr_von", "nr_bis")}, "jahrgang": j, "nr": n} for j, n in issues]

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
    assert hint["basis_z1"] == 30.0 and hint["quelle"] == "katalog"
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


def test_a_series_with_a_publisher_note_matches_the_title_on_the_cover():
    hint = suggest(prop("Batman", "104", None), CFG, fake(e("BATMAN (Panini)", 1, 200, z1=5), e("BATMANN", 1, 200, z1=1)))
    assert hint["basis_z1"] == 5.0


def test_the_publisher_note_decides_between_editions_of_a_series():
    cat = fake(e("SIGURD (Lehning Piccolos + ND)", 1, 300, z1=8), e("SIGURD (Hethke)", 1, 100, z1=3))
    assert suggest(prop("Sigurd", "33", None, "Hethke"), CFG, cat)["basis_z1"] == 3.0
    assert suggest(prop("Sigurd", "33", None, "Lehning"), CFG, cat)["basis_z1"] == 8.0


def test_year_and_issue_in_the_issue_field():
    cat = fake(e("MICKYVISION", nr_text="1966: 1-12", z1=40), e("MICKYVISION", nr_text="1967: 1-12", z1=30),
               e("MICKYVISION", z1=99))
    assert suggest(prop("Mickyvision", "1966/2", None), CFG, cat)["basis_z1"] == 40.0
    assert suggest(prop("Mickyvision", "1967/2", None), CFG, cat)["basis_z1"] == 30.0


def test_secondary_literature_comes_after_the_comic_itself():
    cat = fake(e("ASTERIX", nr_text="5", titel="Die goldene Sichel, 2. Aufl.", z1=20, seite=124),
               e("ASTERIX", nr_text="1-12", titel="Characterbooks", z1=14, verlag="Ehapa", seite=747,
                 abschnitt="sekundaerliteratur"))
    assert suggest(prop("Asterix", "5", None, "Ehapa"), CFG, cat)["basis_z1"] == 20.0


def test_only_variants_suggest_the_cheapest_and_show_the_price_range():
    cat = fake(e("ASTERIX", nr_text="5", titel="1. Aufl. a)", z1=400, seite=124),
               e("ASTERIX", nr_text="5", titel="2. Aufl.", z1=20, seite=124),
               e("ASTERIX", nr_text="5", titel="Nd. 2020", z1=10, seite=124))
    hint = suggest(prop("Asterix", "5", None), CFG, cat)
    assert hint["basis_z1"] == 10.0 and "3 Einträge für Nr. 5: 10–400 €" in hint["hinweis"]
    assert sorted(a["basis_z1"] for a in hint["alternativen"]) == [20.0, 400.0]


def test_a_weak_publisher_similarity_does_not_beat_a_missing_publisher():
    cat = fake(e("ASTERIX", nr_text="5", titel="2. Aufl.", z1=20, seite=124),
               e("ASTERIX", nr_text="2-7", titel="(1. Aufl. 1984)", verlag="Delta", z1=50, seite=125))
    assert suggest(prop("Asterix", "5", None, "Ehapa"), CFG, cat)["basis_z1"] == 20.0


def test_the_variant_range_only_counts_entries_of_the_same_year():
    cat = fake(e("MICKY MAUS", nr_text="1987: 1-53", z1=4), e("MICKY MAUS", nr_text="1951: 1-30", z1=320))
    hint = suggest(prop("Micky Maus", "1987/23", None), CFG, cat)
    assert hint["basis_z1"] == 4.0 and "Einträge für Nr." not in hint["hinweis"]


def test_only_real_doubts_ask_to_check_the_catalog():
    for flag, warned in (("serie_geerbt", False), ("korrigiert", False), ("preis_unbestaetigt", True),
                         ("serie_geerbt,nummer_unlesbar", True), ("nachgetragen,serie_pruefen", True)):
        hint = suggest(prop("Asterix", "5", None), CFG, fake(e("ASTERIX", 5, z1=10, pruefung=flag)))
        assert ("bitte im Katalog prüfen" in hint["hinweis"]) == warned, flag


def test_a_story_title_as_subtitle_keeps_the_main_series():
    gesamt = {**e("ASTERIX", nr_text="1-5", titel="(1. Aufl.)", z1=35, seite=125), "reihe": "Gesamtausgabe"}
    cat = fake(e("ASTERIX", nr_text="1-40", titel="höh. Aufl. ab Bd. 25", z1=8, seite=124), gesamt)
    p = {**prop("Asterix", "5", None, "Egmont Ehapa"), "untertitel": "Die goldene Sichel"}
    assert suggest(p, CFG, cat)["basis_z1"] == 8.0
    assert suggest({**p, "untertitel": "Gesamtausgabe"}, CFG, cat)["basis_z1"] == 35.0


def test_the_cheapest_entry_wins_even_against_a_line_without_variant_note():
    cat = fake(e("ASTERIX", nr_text="25", z1=25, seite=124), e("ASTERIX", nr_text="1-40", titel="höh. Aufl. ab Bd. 25", z1=8, seite=124))
    hint = suggest(prop("Asterix", "25", None), CFG, cat)
    assert hint["basis_z1"] == 8.0 and "2 Einträge für Nr. 25: 8–25 €" in hint["hinweis"]


def test_the_suggestion_carries_the_catalog_prices_of_all_conditions():
    hint = suggest(prop("Rex Danny", "29", None), CFG, fake(e("REX DANNY", 16, 30, z1=18, z2=6, z3=3),
                                                           e("REX DANNY", 16, 30, z1=25, z2=8, z3=4)))
    assert hint["zustandspreise"] == {"1": 18.0, "2": 6.0, "3": 3.0}
    assert hint["alternativen"][0]["zustandspreise"] == {"1": 25.0, "2": 8.0, "3": 4.0}


# --- Aurora DSQL: IAM token instead of a password (plan 2026-11-30) -----------------------------------------
HOST = "abc123.dsql.eu-central-1.on.aws"


class FakeBoto:
    """Records which token method ran with which credentials."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def client(self, service, region_name=None, **creds):
        boto = self

        class C:
            def assume_role(self, **kw):
                if boto.fail:
                    raise boto.fail
                boto.calls.append(("assume_role", kw["RoleArn"]))
                return {"Credentials": {"AccessKeyId": "AK", "SecretAccessKey": "SK", "SessionToken": "ST"}}

            def generate_db_connect_auth_token(self, host, region):
                boto.calls.append(("reader", host, region, creds.get("aws_session_token")))
                return "reader-token"

            def generate_db_connect_admin_auth_token(self, host, region):
                boto.calls.append(("admin", host, region, creds.get("aws_session_token")))
                return "admin-token"
        return C()


def test_conninfo_assumes_role_for_reader(monkeypatch):
    fake = FakeBoto()
    monkeypatch.setattr(katalog, "boto3", fake)
    params = conninfo_to_dict(katalog.conninfo(f"host={HOST} dbname=postgres user=katalog_leser", "arn:aws:iam::1:role/r"))
    assert params["password"] == "reader-token" and params["sslmode"] == "require"
    assert fake.calls == [("assume_role", "arn:aws:iam::1:role/r"), ("reader", HOST, "eu-central-1", "ST")]


def test_conninfo_uses_admin_token_for_admin(monkeypatch):
    fake = FakeBoto()
    monkeypatch.setattr(katalog, "boto3", fake)
    params = conninfo_to_dict(katalog.conninfo(f"host={HOST} dbname=postgres user=admin", "arn:aws:iam::1:role/r"))
    assert params["password"] == "admin-token" and fake.calls == [("admin", HOST, "eu-central-1", None)]


def test_conninfo_leaves_local_postgres_alone(monkeypatch):
    fake = FakeBoto()
    monkeypatch.setattr(katalog, "boto3", fake)
    dsn = "host=postgres port=5432 dbname=katalog user=n8n password=x"
    assert katalog.conninfo(dsn, "arn:aws:iam::1:role/r") == dsn and fake.calls == []


def test_suggest_returns_none_when_role_fails(monkeypatch, caplog):  # Review Focus 1
    from botocore.exceptions import ClientError
    monkeypatch.setattr(katalog, "boto3", FakeBoto(fail=ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")))
    cat = katalog.Catalog(f"host={HOST} dbname=postgres user=katalog_leser", role_arn="arn:aws:iam::1:role/r")
    with caplog.at_level(logging.WARNING):
        assert suggest(prop("Micky Maus", "12", 1958), CFG, cat) is None
    assert "catalog lookup failed" in caplog.text


ASTERIX_5 = (e("ASTERIX", nr_text="5", titel="Die goldene Sichel, 1. Aufl., 5 TH, a)", z1=400),
             e("ASTERIX", nr_text="5", titel="Die goldene Sichel, 1. Aufl., 5 TH, b)", z1=80),
             e("ASTERIX", nr_text="1-9", z1=5),
             e("ASTERIX", nr_text="5", titel="Nd. 2020, +16 Seiten", z1=10),
             e("ASTERIX", nr_text="4-10", titel="2. Aufl.", z1=25))


def edition(value, *entries, nr="5"):
    return suggest({**prop("Asterix", nr, None), "erstausgabe": value}, CFG, fake(*entries))


def test_a_first_edition_gets_the_price_of_the_first_printing():
    hint = edition("ja", *ASTERIX_5)
    assert hint["basis_z1"] == 80.0 and "2 Einträge für Nr. 5: 80–400 €" in hint["hinweis"]
    assert [a["basis_z1"] for a in hint["alternativen"]] == [400.0, 5.0, 10.0, 25.0]  # marked, unmarked, later ones


def test_a_later_printing_never_gets_the_price_of_the_first_one():
    hint = edition("nein", *ASTERIX_5)
    assert hint["basis_z1"] == 10.0
    assert [a["basis_z1"] for a in hint["alternativen"]] == [25.0, 5.0, 80.0, 400.0]


def test_without_an_answer_the_cheapest_entry_stays_the_suggestion():
    assert edition("", *ASTERIX_5)["basis_z1"] == edition(None, *ASTERIX_5)["basis_z1"] == 5.0
    assert "Auflage nennt" not in edition("", e("ASTERIX", 5, z1=4))["hinweis"]


def test_an_unmarked_line_counts_as_first_edition_next_to_a_later_printing():
    lines = (e("ASTERIX", 1, 99, z1=1, titel="Zweitauflage"), e("ASTERIX", 1, 99, z1=4))
    first, later = edition("ja", *lines), edition("nein", *lines)
    assert first["basis_z1"] == 4.0 and "Auflage nennt der Katalog hier nicht, bitte prüfen" in first["hinweis"]
    assert later["basis_z1"] == 1.0 and "Auflage nennt" not in later["hinweis"]


def test_the_hint_says_when_only_the_other_edition_is_printed():
    hint = edition("ja", e("ASTERIX", 5, z1=4, titel="höhere Auflagen (Farbe)"))
    assert hint["basis_z1"] == 4.0 and "im Katalog steht nur die andere Auflage, bitte prüfen" in hint["hinweis"]


def test_edition_notes_of_the_catalog():
    def erst(nr_text, nr=None, titel=None):
        return katalog.is_first_edition({"nr_text": nr_text, "nr": nr, "titel": titel, "reihe": None})
    for text in ("1. Aufl. (1964)", "1. Auflage (Coverpreis)", "Erstauflagen (1953)"):
        assert erst(text) is True, text
    for text in ("2. Aufl.", "12. Auflage", "Zweitauflage", "höhere Aufl.", "höh. Aufl.", "Nd. 1998", "Nachdr. 0, 1", "Neuaufl. (Mai 2020)",
                 "2., erw. Aufl.", "3. veränd. Aufl.", "2.-3. Aufl.", "Farbfaksimile"):
        assert erst(text) is False, text
    for text in ("", None, "1./2. Aufl.", "1.-3. Aufl.", "alle Aufl.", "Aufl. 300 Ex.", "Der Hund"):
        assert erst(text) is None, text
    # a note belongs to the numbers in front of it
    assert erst("1-4 (2. Aufl.), 5-88", 3) is False and erst("1-4 (2. Aufl.), 5-88", 39) is None
    assert erst("5 (1. Aufl.), 6-7, 8 (1. Aufl.), 9", 8) is True and erst("5 (1. Aufl.), 6-7, 8 (1. Aufl.), 9", 7) is None
    assert erst("1 (1. Aufl., 2,50 DM), 2", 1) is True and erst("SC: 1 (2. Aufl.), 2-3", 1) is False
    # the only note at the end of an ascending list covers the whole list
    assert erst("1-5, 12, 27-34 (1. Aufl.)", 3) is True and erst("0, 2-13, 19-58, 1 (2. Aufl.)", 5) is None
    # "ab/bis Bd." limits the note
    assert erst("1-40", 5, "höh. Aufl. ab Bd. 25") is None and erst("1-40", 25, "höh. Aufl. ab Bd. 25") is False
    assert erst("1-40", 25, "höh. Aufl. bis Bd. 24") is None and erst("1-23", 5, "höh. Aufl. bis Bd. 24") is False


def test_words_like_verlag_do_not_hide_the_publisher():
    cat = fake(e("ASTERIX", 2, 7, z1=50, titel="(1. Aufl. 1984)", verlag="Delta"),
               e("ASTERIX", 5, z1=80, titel="1. Aufl.", verlag="Delta, ab Bd. 25: (Egmont) Ehapa"))
    for verlag in ("Egmont Ehapa Verlag", "Egmont Ehapa Media", "Ehapa Verlag GmbH", "Ehapa"):
        assert suggest({**prop("Asterix", "5", None, verlag), "erstausgabe": "ja"}, CFG, cat)["basis_z1"] == 80.0, verlag

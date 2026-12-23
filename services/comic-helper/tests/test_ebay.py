"""eBay metafields of a confirmed comic (config/pricing.yaml: ebay, zustaende.*.ebay_id)."""
import json

import pytest

from comic_helper import ebay
from comic_helper.config import load_pricing

LL45 = {"titel": "Lucky Luke", "untertitel": "Der Daily Star", "ausgabe": "45", "verlag": "Delta Verlag / Ehapa",
        "jahr": None, "sprache": "de", "format": "Softcover",
        "ebay": {"herkunft": "frankobelgisch", "charaktere": ["Lucky Luke"], "zeichner_autor": ["Morris", "Fauche", "Léturgie"],
                 "genres": ["Western"], "superheldenteams": [], "ursprungsland": "Deutschland"}}


@pytest.fixture(scope="module")
def cfg():
    return load_pricing()


def comic(**ebay_felder):
    return {**LL45, "ebay": {**LL45["ebay"], **ebay_felder}}


def felder(d, zustaende, cfg):
    return {m["key"]: m["value"] for m in ebay.metafelder(d, zustaende, cfg)}


@pytest.mark.parametrize("zustaende,id_,name", [
    ([0], "1000", "Neu"), ([1], "2750", "Neuwertig"), ([2], "4000", "Sehr gut"), ([3], "5000", "Gut"),
    ([4], "6000", "Akzeptabel"), ([1, 2], "4000", "Sehr gut")])
def test_zustand_schlechtester_gilt(cfg, zustaende, id_, name):
    f = felder(LL45, zustaende, cfg)
    assert (f["condition_id"], f["condition_name"]) == (id_, name)
    assert f["condition_description"] == cfg["zustaende"][max(zustaende)]["hilfe"]


def test_merkmale_wie_vorlage(cfg):
    assert ebay.merkmale(LL45, cfg) == {
        "Produktart": ["Comic"], "Serie": ["Lucky Luke"], "Albumtitel": ["Der Daily Star"],
        "Verlag": ["Delta Verlag / Ehapa"], "Zeichner/Autor": ["Morris", "Fauche", "Léturgie"],
        "Charakter": ["Lucky Luke"], "Genre": ["Western"], "Format": ["Softcover"], "Sprache": ["Deutsch"],
        "Ursprungsland": ["Deutschland"], "Comic-Tradition": ["Frankobelgisch"], "Verkaufseinheit": ["Einzelne Einheit"]}


def test_metafelder_haben_die_typen_der_definitionen_im_shop(cfg):
    m = {x["key"]: x for x in ebay.metafelder(LL45, [2], cfg)}
    assert {k: x["type"] for k, x in m.items()} == {
        "category_id": "single_line_text_field", "category_name": "single_line_text_field", "item_specifics": "json",
        "condition_id": "number_integer", "condition_name": "single_line_text_field",
        "condition_description": "multi_line_text_field"}
    assert {x["namespace"] for x in m.values()} == {"ebay"}
    assert m["category_id"]["value"] == "121889" and "Frankobelgische" in m["category_name"]["value"]
    assert json.loads(m["item_specifics"]["value"]) == ebay.merkmale(LL45, cfg)
    assert "Léturgie" in m["item_specifics"]["value"]   # readable in the Shopify admin, not \u00e9


@pytest.mark.parametrize("herkunft,kategorie", [
    ("disney", "259104"), ("manga", "259104"), ("amerikanisch", "259104"), ("britisch", "259104"),
    ("deutsch", "121889"), ("italienisch", "121889"), ("frankobelgisch", "121889")])
def test_kategorie_nach_herkunft(cfg, herkunft, kategorie):
    assert felder(comic(herkunft=herkunft), [2], cfg)["category_id"] == kategorie


def test_amerikanische_kategorie_hat_eigene_merkmale(cfg):
    d = {**comic(herkunft="amerikanisch", superheldenteams=["X-Men"]), "jahr": 1985}
    m = ebay.merkmale(d, cfg)
    assert m["Titel"] == ["Der Daily Star"] and "Albumtitel" not in m
    assert m["Epoche"] == ["Copper Age (1984-1991)"] and m["Superheldenteam"] == ["X-Men"]
    europa = ebay.merkmale({**comic(superheldenteams=["X-Men"]), "jahr": 1985}, cfg)
    assert europa["Erscheinungsjahr"] == ["1985"]
    assert "Epoche" not in europa and "Superheldenteam" not in europa


def test_disney_und_manga_ohne_comic_tradition(cfg):
    disney, manga = (ebay.merkmale(comic(herkunft=h), cfg) for h in ("disney", "manga"))
    assert disney["Universum"] == ["Disney"] and "Comic-Tradition" not in disney
    assert "Universum" not in manga and "Comic-Tradition" not in manga


def test_unklares_bleibt_leer(cfg):
    d = {"titel": "Travis", "untertitel": "", "verlag": "", "jahr": None, "sprache": "xx", "format": "Sonstiges",
         "ebay": {"herkunft": "manga"}}
    assert ebay.merkmale(d, cfg) == {"Produktart": ["Comic"], "Serie": ["Travis"], "Verkaufseinheit": ["Einzelne Einheit"]}


def test_auflagennummer_nie(cfg):
    assert "Auflagennummer" not in ebay.merkmale({**LL45, "auflagennummer": "3"}, cfg)


def test_lange_werte_werden_am_wort_gekuerzt(cfg):
    m = ebay.merkmale({**LL45, "untertitel": "Wort " * 14 + "Ende"}, cfg)
    assert m["Albumtitel"] == [("Wort " * 13).strip()] and len(m["Albumtitel"][0]) <= 65
    assert ebay.kuerzen("aaa bbb ccc", 8) == "aaa bbb"
    assert ebay.kuerzen("aaa bbb ccc", 7) == "aaa bbb"
    assert ebay.kuerzen("x" * 10, 8) == "x" * 8
    assert ebay.kuerzen("kurz", 8) == "kurz"


@pytest.mark.parametrize("angaben", [{}, {"ebay": {}}, {"ebay": {"herkunft": "marsianisch"}}])
def test_ohne_gueltige_herkunft_kein_artikel(cfg, angaben):
    d = {k: v for k, v in LL45.items() if k != "ebay"} | angaben
    with pytest.raises(ValueError, match="Herkunft"):
        ebay.metafelder(d, [2], cfg)

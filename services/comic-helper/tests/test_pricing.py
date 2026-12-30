from datetime import date

import pytest

from comic_helper import pricing
from comic_helper.config import load_pricing


@pytest.fixture(scope="module")
def cfg():
    return load_pricing()


def test_condition_factors_match_plan(cfg):
    assert {z: v.get("faktor") for z, v in cfg["zustaende"].items()} == {0: 1.5, 1: 1.0, 2: 0.75, 3: 0.5, 4: None}
    assert cfg["zustaende"][4]["festpreis"] == 1.0


@pytest.mark.parametrize(
    "value,expected",
    [
        (14.20, 13.99),
        (14.30, 14.50),
        (14.74, 14.50),
        (14.75, 14.99),
        (15.30, 15.50),
        (0.40, 2.50),   # minimum price 2.00 -> nearest ending above it
        (2.00, 2.50),
        (8.745, 8.99),  # tie between 8.50 and 8.99: up, also when float subtraction says otherwise
        (8.245, 8.50),
    ],
)
def test_round_nearest(cfg, value, expected):
    assert pricing.round_shop_price(value, cfg) == expected


def test_round_up_mode(cfg):
    up = {**cfg, "rundung": {**cfg["rundung"], "modus": "aufrunden"}}
    assert pricing.round_shop_price(14.20, up) == 14.50
    assert pricing.round_shop_price(14.51, up) == 14.99
    assert pricing.round_shop_price(14.995, up) == 15.50


def test_calculate_example(cfg):
    # Comicguide Z1 = 10 EUR, condition 2 (75 %) -> 7.50
    r = pricing.calculate(10.0, 2, "comicguide", cfg)
    assert (r.roh, r.final, r.faktor) == (7.5, 7.5, 0.75)


def test_condition_zero_is_premium(cfg):
    assert pricing.calculate(20.0, 0, "comicguide", cfg).roh == 30.0


@pytest.mark.parametrize("zustand,final", [(0, 37.50), (1, 24.99), (2, 18.99), (3, 12.50), (4, 1.0)])
def test_every_source_uses_the_same_percentages(cfg, zustand, final):
    assert {pricing.calculate(25.0, zustand, q, cfg).final for q in cfg["preisquellen"]} == {final}


def test_condition_4_always_costs_one_euro(cfg):
    for basis in (0.5, 25.0, 400.0):
        assert pricing.calculate(basis, 4, "katalog", cfg, multiplikator=3.0).final == 1.0  # no rounding, minimum or multiplier


def test_a_lot_down_to_condition_4_takes_the_mean_of_the_prices(cfg):
    r = pricing.calculate(20.0, [3, 4], "katalog", cfg, multiplikator=2.0)  # (20 x 0.5 x 2 + 1) / 2
    assert (r.roh, r.final) == (10.5, 10.5)


@pytest.mark.parametrize("typed,shop", [(18, 17.99), (2, 1.99), (100, 99.99), (18.5, 18.5), (7.77, 7.77), (17.99, 17.99), (1, 1.0)])
def test_own_price_loses_a_cent_when_it_is_a_whole_amount(cfg, typed, shop):
    assert pricing.own_price(typed, cfg) == shop


def test_cover_price_rule(cfg):
    assert pricing.base_from_cover_price(6.99, cfg) == 4.66
    today = date(2026, 10, 27)
    assert pricing.cover_rule_applies("EUR", 2025, cfg, today)
    assert not pricing.cover_rule_applies("EUR", 2019, cfg, today)
    assert not pricing.cover_rule_applies("DEM", 2025, cfg, today)
    assert not pricing.cover_rule_applies(None, 2025, cfg, today)
    assert not pricing.cover_rule_applies("EUR", None, cfg, today)


@pytest.mark.parametrize("bad", [dict(basis_z1=0, zustand=1, quelle="comicguide"),
                                 dict(basis_z1=5, zustand=5, quelle="comicguide"),
                                 dict(basis_z1=5, zustand=1, quelle="ebay")])
def test_invalid_input(cfg, bad):
    with pytest.raises(ValueError):
        pricing.calculate(cfg=cfg, **bad)


def test_condition_label(cfg):
    assert pricing.condition_label(1, cfg) == "1 – Neuwertig"


def test_no_source_has_a_markup(cfg):
    assert cfg["standard_preisquelle"] == "booklooker"
    assert {q: pricing.calculate(4.50, 1, q, cfg).final for q in cfg["preisquellen"]} == dict.fromkeys(cfg["preisquellen"], 4.50)


def test_lot_range_is_filled_and_priced_by_mean(cfg):
    r = pricing.calculate(10.0, [3, 1], "comicguide", cfg)
    assert r.zustand == [1, 2, 3] and r.faktor == 0.75
    assert r.roh == 7.5 and r.final == 7.50
    assert pricing.calculate(10.0, [2], "comicguide", cfg).zustand == 2   # one condition stays a number


@pytest.mark.parametrize("rule,factor", [("schlechtester", 0.5), ("bester", 1.0), ("mittelwert", 0.75)])
def test_lot_price_rule(cfg, rule, factor):
    assert pricing.calculate(10.0, [1, 2, 3], "katalog", {**cfg, "sammelposten": {"preisregel": rule}}).faktor == factor


def test_lot_texts(cfg):
    assert pricing.lot_label([1, 2, 3]) == "Sammelposten · Zustand 1–3"
    assert pricing.lot_label([2]) == "Sammelposten · Zustand 2"
    assert pricing.condition_key([2, 3]) == "2-3"
    assert pricing.lot_range_words([1, 2], cfg) == "Zustand 1 bis 2 (Neuwertig bis Sehr gut)"


def test_production_config_searches_the_web_only_on_request(cfg):
    assert cfg["marktpreis"]["automatisch"] is False  # the catalog answers first (ADR-0011); the button still searches


def test_sandbox_can_override_sku_prefix_and_product_status(monkeypatch):
    """The sandbox shares the shop with production: its SKUs get their own prefix, its products stay drafts."""
    assert load_pricing()["sku"]["praefix"] == "cmx-" and load_pricing()["shopify"]["produkt_status"] == "DRAFT"
    assert load_pricing()["ebay"]["tag_neu"] == "ebay-pending"
    monkeypatch.setenv("SKU_PRAEFIX", "cmx-sbx-")
    monkeypatch.setenv("SHOPIFY_PRODUKT_STATUS", "ARCHIVED")
    monkeypatch.setenv("EBAY_TAG_NEU", "")   # its test articles must not be picked up for eBay
    cfg = load_pricing()
    assert cfg["sku"]["praefix"] == "cmx-sbx-" and cfg["shopify"]["produkt_status"] == "ARCHIVED"
    assert cfg["ebay"]["tag_neu"] == ""


def test_product_status_override_rejects_typos(monkeypatch):
    monkeypatch.setenv("SHOPIFY_PRODUKT_STATUS", "draft ")
    with pytest.raises(ValueError, match="SHOPIFY_PRODUKT_STATUS"):
        load_pricing()


@pytest.mark.parametrize("m,final", [(1.0, 13.50), (1.5, 20.50), (2.0, 26.99)])
def test_multiplikator_hebt_katalogpreise(cfg, m, final):
    r = pricing.calculate(18.0, 2, "katalog", cfg, multiplikator=m)
    assert (r.final, r.multiplikator) == (final, m)


def test_multiplikator_gilt_auch_fuer_von_hand_geaenderten_katalogpreis(cfg):
    assert pricing.calculate(10.0, 1, "katalog", cfg, multiplikator=1.5).final == 14.99


@pytest.mark.parametrize("quelle,final,m", [
    ("comicguide", 14.99, 2.0), ("coverpreis", 14.99, 2.0), ("manuell", 14.99, 2.0),
    ("booklooker", 7.5, 1.0)])   # offers are already retail prices
def test_multiplikator_wirkt_auf_alle_quellen_ausser_booklooker(cfg, quelle, final, m):
    r = pricing.calculate(10.0, 2, quelle, cfg, multiplikator=2.0)
    assert (r.final, r.multiplikator) == (final, m)

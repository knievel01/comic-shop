from datetime import date

import pytest

from comic_helper import pricing
from comic_helper.config import load_pricing


@pytest.fixture(scope="module")
def cfg():
    return load_pricing()


def test_condition_factors_match_plan(cfg):
    assert {z: v["faktor"] for z, v in cfg["zustaende"].items()} == {0: 1.5, 1: 1.0, 2: 0.4, 3: 0.2, 4: 0.1}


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
    # Comicguide Z1 = 10 EUR, condition 2 (40 %), markup 1.5 -> 6.00 -> 5.99
    r = pricing.calculate(10.0, 2, "comicguide", cfg)
    assert (r.roh, r.final, r.faktor, r.aufschlag) == (6.0, 5.99, 0.4, 1.5)


def test_condition_zero_is_premium(cfg):
    assert pricing.calculate(20.0, 0, "comicguide", cfg).roh == 45.0


KAT = {1: 18.0, 2: 6.0, 3: 3.0}  # catalog prices for conditions 1-3 (Rex Danny 29, Katalog 2027 S. 481)


def test_catalog_prices_are_final_prices(cfg):
    assert pricing.markup_for("katalog", cfg) == 1.0


@pytest.mark.parametrize("zustand,roh,final", [(1, 18.0, 17.99), (2, 6.0, 5.99), (3, 3.0, 2.99),
                                                (0, 27.0, 26.99),  # Z1 x 1.5/1.0
                                                (4, 1.5, 2.50)])   # Z3 x 0.1/0.2, minimum price
def test_catalog_price_of_the_chosen_condition(cfg, zustand, roh, final):
    r = pricing.calculate(18.0, zustand, "katalog", cfg, katalog=KAT)
    assert (r.roh, r.final, r.aufschlag) == (roh, final, 1.0)


def test_catalog_lot_takes_the_mean_of_the_catalog_prices(cfg):
    r = pricing.calculate(18.0, [1, 3], "katalog", cfg, katalog=KAT)  # (18 + 6 + 3) / 3
    assert (r.roh, r.final) == (9.0, 8.99)


def test_a_missing_catalog_column_is_derived_from_the_nearest_one(cfg):
    assert pricing.calculate(18.0, 3, "katalog", cfg, katalog={1: 18.0, 2: 6.0}).roh == 3.0  # Z2 x 0.2/0.4
    assert pricing.calculate(18.0, 2, "katalog", cfg).roh == 7.2  # no catalog prices: Z1 x factor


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


def test_booklooker_offer_has_no_markup(cfg):
    # PoC (ADR-0011): Booklooker offer is already a retail price
    assert cfg["standard_preisquelle"] == "booklooker"
    r = pricing.calculate(4.50, 1, "booklooker", cfg)
    assert (r.aufschlag, r.final) == (1.0, 4.50)
    assert pricing.calculate(4.50, 1, "comicguide", cfg).aufschlag == 1.5


def test_lot_range_is_filled_and_priced_by_mean(cfg):
    r = pricing.calculate(10.0, [3, 1], "comicguide", cfg)
    assert r.zustand == [1, 2, 3] and r.faktor == 0.5333
    assert r.roh == 8.0 and r.final == 7.99
    assert pricing.calculate(10.0, [2], "comicguide", cfg).zustand == 2   # one condition stays a number


@pytest.mark.parametrize("rule,factor", [("schlechtester", 0.2), ("bester", 1.0), ("mittelwert", 0.5333)])
def test_lot_price_rule(cfg, rule, factor):
    assert pricing.combined_factor([1, 2, 3], {**cfg, "sammelposten": {"preisregel": rule}}) == factor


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


@pytest.mark.parametrize("m,final", [(1.0, 5.99), (1.5, 8.99), (2.0, 11.99)])
def test_multiplikator_hebt_katalogpreise(cfg, m, final):
    r = pricing.calculate(18.0, 2, "katalog", cfg, katalog=KAT, multiplikator=m)
    assert (r.final, r.multiplikator) == (final, m)


def test_multiplikator_gilt_auch_fuer_von_hand_geaenderten_katalogpreis(cfg):
    assert pricing.calculate(10.0, 1, "katalog", cfg, multiplikator=1.5).final == 14.99


def test_multiplikator_wirkt_nur_auf_den_katalog(cfg):
    r = pricing.calculate(10.0, 2, "comicguide", cfg, multiplikator=2.0)
    assert (r.final, r.multiplikator) == (5.99, 1.0)

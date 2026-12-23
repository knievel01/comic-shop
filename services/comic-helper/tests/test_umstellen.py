"""One-off: existing products get the eBay details of ADR-0012 (comic_helper/umstellen.py)."""

import copy
import json

import pytest

from comic_helper import umstellen
from comic_helper.config import load_pricing
from comic_helper.shopify import Shopify, ShopifyError

CFG = load_pricing()
ANGABEN = {"titel": "Lucky Luke", "untertitel": "Der Daily Star", "ausgabe": "45", "verlag": "Ehapa", "jahr": None,
           "sprache": "de", "format": "Album",
           "ebay": {"herkunft": "frankobelgisch", "charaktere": ["Lucky Luke"], "genres": ["Western"]}}


def produkt(sku="cmx-11000", **over):
    return {"id": "P1", "title": "Lucky Luke 45 – Der Daily Star (Ehapa)", "handle": "lucky-luke-45-ehapa",
            "status": "ACTIVE", "tags": ["comic", "comic-key:lucky-luke-45-ehapa", "von Hand"],
            "descriptionHtml": "<ul><li>\n<strong>Verlag:</strong> Ehapa</li></ul><p>Von Hand ergänzt.</p><p><strong>Unsere "
                               "Zustandsstufen</strong></p><ul><li>\n<strong>2 – gut:</strong> Deutliche Lesespuren</li>"
                               "<li><strong>3 – noch sammelwürdig:</strong> Mängel</li></ul>",
            "options": [{"id": "O1", "name": "Zustand", "optionValues": [{"id": "W1", "name": "2 – gut"}]}],
            "metafields": {"nodes": [{"namespace": "comic", "key": "inhalt", "type": "multi_line_text_field", "value": "Text"},
                                     {"namespace": "ebay", "key": "condition_id", "type": "number_integer", "value": "5000"}]},
            "variants": {"nodes": [{"id": "V1", "sku": sku, "price": "7.50", "inventoryQuantity": 1}]}, **over}


class FakeShop:
    _check = staticmethod(Shopify._check)

    def __init__(self, *produkte):
        self.p = {p["variants"]["nodes"][0]["sku"]: p for p in produkte}
        self.writes, self.fail_on = [], None

    def gql(self, query, v):
        if "productVariants" in query:
            p = self.p.get(v["q"].removeprefix("sku:"))
            return {"productVariants": {"nodes": [{"sku": v["q"].removeprefix("sku:"), "product": copy.deepcopy(p)}] if p else []}}
        op = "productOptionUpdate" if "productOptionUpdate" in query else "productUpdate"
        if op == self.fail_on:
            self.fail_on = None
            raise ShopifyError("HTTP 503")
        self.writes.append((op, v))
        p = next(p for p in self.p.values() if p["id"] == (v.get("productId") or v["product"]["id"]))
        if op == "productOptionUpdate":
            p["options"][0]["optionValues"][0]["name"] = v["values"][0]["name"]
        else:
            new = dict(v["product"])
            assert new.pop("redirectNewHandle") is True
            for m in new.pop("metafields"):
                p["metafields"]["nodes"] = [x for x in p["metafields"]["nodes"] if (x["namespace"], x["key"]) != (m["namespace"], m["key"])]
                # Shopify stores JSON without the spaces
                p["metafields"]["nodes"].append(dict(m, value=json.dumps(json.loads(m["value"])) if m["type"] == "json" else m["value"]))
            p.update(new, tags=sorted(new["tags"]))
        return {op: {"userErrors": []}}


def feld(p, key):
    return next(m["value"] for m in p["metafields"]["nodes"] if m["key"] == key)


def test_vorschau_schreibt_nichts_und_zeigt_alt_und_neu():
    shop = FakeShop(produkt())
    s = umstellen.schritt(shop, "cmx-11000", ANGABEN, CFG)
    assert shop.writes == []
    assert s["aenderungen"]["status"] == ("ACTIVE", "DRAFT")
    assert s["aenderungen"]["handle"] == ("lucky-luke-45-ehapa", "lucky-luke-45-ehapa-z2")
    assert s["aenderungen"]["Zustand"] == ("2 – gut", "2 – Sehr gut")
    assert s["aenderungen"]["ebay.condition_id"] == ("5000", "4000")
    assert "title" not in s["aenderungen"]                    # already right


def test_schreiben_aendert_nur_das_geplante():
    shop = FakeShop(produkt())
    umstellen.schreiben(shop, umstellen.schritt(shop, "cmx-11000", ANGABEN, CFG), ANGABEN, CFG)
    p = shop.p["cmx-11000"]
    assert (p["status"], p["handle"]) == ("DRAFT", "lucky-luke-45-ehapa-z2")
    assert set(p["tags"]) == {"comic", "comic-key:lucky-luke-45-ehapa", "von Hand", "ebay-pending"}
    assert p["options"][0]["optionValues"][0]["name"] == "2 – Sehr gut"
    assert (feld(p, "condition_id"), feld(p, "condition_name"), feld(p, "inhalt")) == ("4000", "Sehr gut", "Text")
    assert p["descriptionHtml"] == produkt()["descriptionHtml"].replace("2 – gut:", "2 – Sehr gut:").replace(
        "3 – noch sammelwürdig:", "3 – Gut:")
    assert p["variants"] == produkt()["variants"]


@pytest.mark.parametrize("abbruch", [None, "productUpdate", "productOptionUpdate"])
def test_zweiter_lauf_macht_weiter_und_tut_nichts_doppelt(abbruch):
    shop = FakeShop(produkt())
    shop.fail_on = abbruch
    for _ in range(2):
        try:
            umstellen.schreiben(shop, umstellen.schritt(shop, "cmx-11000", ANGABEN, CFG), ANGABEN, CFG)
        except ShopifyError:
            pass
    assert umstellen.schritt(shop, "cmx-11000", ANGABEN, CFG)["aenderungen"] == {}
    assert sorted(op for op, _ in shop.writes) == ["productOptionUpdate", "productUpdate"]


@pytest.mark.parametrize("sku,over", [
    ("LUL-SC-015", {}),                                                                        # made by hand
    ("cmx-1", {"variants": {"nodes": [{"id": "V1", "sku": "cmx-1"}, {"id": "V2", "sku": "x"}]}}),
    ("cmx-1", {"options": [{"id": "O", "name": "Band", "optionValues": [{"id": "W", "name": "15"}]}]}),
    ("cmx-1", {"options": [{"id": "O", "name": "Zustand", "optionValues": [{"id": "W", "name": "Sammelposten · Zustand 1–3"}]}]}),
    ("cmx-1", {"tags": ["comic", "comic-key:asterix-1-ehapa"]}),                               # details of another comic
])
def test_fremde_artikel_werden_abgelehnt(sku, over):
    shop = FakeShop(produkt(sku, **over))
    with pytest.raises(ShopifyError):
        umstellen.schritt(shop, sku, ANGABEN, CFG)
    assert shop.writes == []


def test_unbekannte_sku_und_fehlendes_tag_werden_abgelehnt():
    with pytest.raises(ShopifyError, match="cmx-9"):
        umstellen.schritt(FakeShop(), "cmx-9", ANGABEN, CFG)
    ohne = dict(CFG, ebay=dict(CFG["ebay"], tag_neu=""))      # the sandbox has no tag
    with pytest.raises(ShopifyError, match="EBAY_TAG_NEU"):
        umstellen.schritt(FakeShop(produkt()), "cmx-11000", ANGABEN, ohne)


def test_veraenderter_bestand_bricht_ab():
    shop = FakeShop(produkt())
    s = umstellen.schritt(shop, "cmx-11000", ANGABEN, CFG)
    shop.p["cmx-11000"]["variants"]["nodes"][0]["inventoryQuantity"] = 0
    with pytest.raises(ShopifyError, match="Variante"):
        umstellen.schreiben(shop, s, ANGABEN, CFG)


def test_angaben_datei_passt_zur_konfiguration():
    """The file for the ten existing products: every value is one eBay's lists know."""
    import yaml
    from pathlib import Path
    daten = yaml.safe_load((Path(__file__).parents[3] / "docs/plaene/2026-12-23-ebay-umstellung.yaml").read_text("utf-8"))
    assert len(daten) == 10
    for d in daten.values():
        assert d["ebay"]["herkunft"] in CFG["ebay"]["herkunft"] and set(d["ebay"]["genres"]) <= set(CFG["ebay"]["genres"])
        assert d["format"].lower() in CFG["ebay"]["formate"]

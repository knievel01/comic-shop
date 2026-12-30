"""End-to-end flow through the HTTP API with fake Claude and fake Shopify:
scan -> claim -> recognize -> review -> Shopify -> finalize."""

import io
import json
import re
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import unquote_plus

import httpx2
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from comic_helper import app as app_module
from comic_helper import pdf, report, storage
from comic_helper import shopify as shopify_module
from comic_helper.config import Settings, load_pricing
from comic_helper.inhalt import InhaltErgebnis
from comic_helper.recognition import Erkennung, Feld
from comic_helper.shopify import Shopify, ShopifyError, artikel_felder, artikel_handle, make_sku

from .conftest import BUCKET, upload_scan
from .test_katalog import e, fake

TOKEN = "t0ken"


def feld(w, s=0.95):
    return Feld(wert=w, sicherheit=s)


class FakeClaude:
    def __init__(self, titel_sicherheit=0.95, stop_reason="end_turn"):
        self.calls = 0
        self.titel_sicherheit = titel_sicherheit
        self.stop_reason = stop_reason
        self.offers = []  # (price, url) the fake web search "finds"
        self.search_calls = []
        self.inhalt = InhaltErgebnis(text="Obelix verliert seine Sichel. Eine Reise quer durch Gallien beginnt.",
                                     quelle="rueckseite", sicherheit=0.9)
        self.inhalt_error = None
        self.inhalt_calls = []
        self.drehung = (0, 0)  # clockwise degrees the fake wants the images turned
        self.format = "Softcover"
        self.ebay = {"herkunft": "frankobelgisch", "charaktere": ["Asterix", "Obelix"],
                     "zeichner_autor": ["Albert Uderzo", "René Goscinny"], "genres": ["Humor/Satire", "Römer"],
                     "superheldenteams": []}
        self.rahmen = (None, None)  # frames of the comic on cover/back the fake "sees" (relative 0..1)
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self.parse))
        self.messages = SimpleNamespace(create=self.search)

    def search(self, **kwargs):
        self.search_calls.append(kwargs)
        assert kwargs["tools"][0]["allowed_domains"] == ["booklooker.de", "zvab.com"]
        body = {"angebote": [{"preis": p, "beschreibung": "gut", "url": u} for p, u in self.offers]}
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="Hier: " + json.dumps(body))],
                               usage=SimpleNamespace(input_tokens=500, output_tokens=40,
                                                     server_tool_use=SimpleNamespace(web_search_requests=2)))

    def parse_inhalt(self, **kwargs):
        self.inhalt_calls.append(kwargs)
        if self.inhalt_error:
            raise self.inhalt_error
        return SimpleNamespace(stop_reason="end_turn", parsed_output=self.inhalt, model=kwargs["model"],
                               usage=SimpleNamespace(input_tokens=1200, output_tokens=150))

    def parse(self, **kwargs):
        if kwargs["output_format"] is InhaltErgebnis:
            return self.parse_inhalt(**kwargs)
        self.calls += 1
        assert kwargs["model"] == "claude-opus-5-5"
        assert kwargs["fallbacks"] == "default"
        images = [b for b in kwargs["messages"][0]["content"] if b["type"] == "image"]
        assert len(images) == 4   # cover, its 4-tile turn sheet, back, its sheet
        out = Erkennung(
            titel=feld("Asterix", self.titel_sicherheit), untertitel=feld("Asterix bei den Olympischen Spielen"),
            ausgabe=feld("12"), verlag=feld("Ehapa"), jahr=feld(str(datetime.now().year)), sprache=feld("de"),
            ean_isbn=feld("978-3-7704-0012-3"), coverpreis=feld("6.99"), waehrung=feld("EUR"),
            format=feld(self.format), auffaelligkeiten="leichter Knick oben rechts",
            zustand_empfehlung=1, zustand_begruendung="Kanten minimal bestoßen, sonst sauber.",
            inhalt_text=self.inhalt.text, inhalt_quelle=self.inhalt.quelle, inhalt_sicherheit=self.inhalt.sicherheit,
            cover_rahmen=self.rahmen[0], rueckseite_rahmen=self.rahmen[1],
            cover_drehung=self.drehung[0], rueckseite_drehung=self.drehung[1], **self.ebay,
        )
        self.recognition_kwargs = kwargs
        return SimpleNamespace(stop_reason=self.stop_reason, parsed_output=out, model=kwargs["model"],
                               usage=SimpleNamespace(input_tokens=3000, output_tokens=400))


class FakeShopifyAPI:
    """Minimal in-memory Admin GraphQL for the operations shopify.py uses."""

    def __init__(self):
        self.products = {}   # handle -> {id, variants: [...]}
        self.metafields = {}  # product id -> {"value", "type"} (comic.inhalt)
        self.metafield_error = None
        self.lagerpositionen = {}   # variant id -> comic.lagerposition
        self.definitionen = []      # variant metafield definitions created
        self.calls = []
        self.fail_once = None       # operation that fails the next time it is called
        self.adjust_keys = set()    # idempotency keys of inventoryAdjustQuantities already applied

    def node(self, var):
        """A variant as the queries in shopify.py read it."""
        lager = self.lagerpositionen.get(var["id"])
        return dict(var, lagerposition={"value": lager} if lager else None)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        q, v = body["query"], body["variables"]
        op = re.search(r"(metafieldDefinitionCreate|metafieldDefinitions|productVariantsBulkCreate|inventoryAdjustQuantities|productVariants|productByIdentifier|productCreate|productUpdate|publishablePublish|metafieldsSet|products(?=\())", q).group(1)
        self.calls.append(op)
        if op == self.fail_once:
            self.fail_once = None
            return httpx2.Response(503, text="Service Unavailable")
        if op == "metafieldsSet" and v["metafields"][0]["key"] == "lagerposition":
            self.calls[-1] = "lagerpositionSet"   # keeps the content-text assertions about metafieldsSet as they were
        if op == "productVariants":
            sku = v["q"].removeprefix("sku:")
            nodes = [dict(self.node(var), product={"id": p["id"]}) for p in self.products.values() for var in p["variants"] if var["sku"] == sku]
            data = {"productVariants": {"nodes": nodes}}
        elif op == "productByIdentifier":
            p = self.products.get(v["handle"])
            data = {"productByIdentifier": p and {"id": p["id"], "descriptionHtml": p["input"]["descriptionHtml"],
                                                  "metafield": self.metafields.get(p["id"]),
                                                  "variants": {"nodes": [self.node(var) for var in p["variants"]]}}}
        elif op == "products":
            data = {"products": {"nodes": [
                {"id": p["id"], "handle": h, "title": p["input"]["title"], "metafield": self.metafields.get(p["id"])}
                for h, p in self.products.items()], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        elif op == "metafieldDefinitions":
            data = {"metafieldDefinitions": {"nodes": [{"id": "gid://shopify/MetafieldDefinition/1"}] if self.definitionen else []}}
        elif op == "metafieldDefinitionCreate":
            self.definitionen.append(v["definition"])
            data = {"metafieldDefinitionCreate": {"createdDefinition": {"id": "gid://shopify/MetafieldDefinition/1"}, "userErrors": []}}
        elif op == "lagerpositionSet" or (op == "metafieldsSet" and v["metafields"][0]["key"] == "lagerposition"):
            (m,) = v["metafields"]
            assert (m["namespace"], m["type"]) == ("comic", "single_line_text_field")
            assert m["ownerId"].startswith("gid://shopify/ProductVariant/")
            self.lagerpositionen[m["ownerId"]] = m["value"]
            data = {"metafieldsSet": {"metafields": [{"id": "gid://shopify/Metafield/2"}], "userErrors": []}}
        elif op == "metafieldsSet":
            (m,) = v["metafields"]
            assert (m["namespace"], m["key"], m["type"]) == ("comic", "inhalt", "multi_line_text_field")
            if self.metafield_error:
                data = {"metafieldsSet": {"metafields": [], "userErrors": [{"field": ["metafields"], "message": self.metafield_error}]}}
            else:
                self.metafields[m["ownerId"]] = {"value": m["value"], "type": m["type"]}
                data = {"metafieldsSet": {"metafields": [{"id": "gid://shopify/Metafield/1"}], "userErrors": []}}
        elif op == "inventoryAdjustQuantities":
            assert "@idempotent(key: $key)" in q                       # mandatory since API 2026-04
            (change,) = v["input"]["changes"]
            assert (v["input"]["name"], change["changeFromQuantity"]) == ("available", None)   # null = opt out of compare-and-swap
            if v["key"] not in self.adjust_keys:
                self.adjust_keys.add(v["key"])
                var = next(x for p in self.products.values() for x in p["variants"] if x["inventoryItem"]["id"] == change["inventoryItemId"])
                var["qty"] += change["delta"]
            data = {"inventoryAdjustQuantities": {"userErrors": []}}
        elif op == "productCreate":
            pid = f"gid://shopify/Product/{len(self.products) + 1}"
            placeholder = {"id": pid.replace("Product", "ProductVariant"), "sku": None, "price": "0.00", "qty": 0,
                           "inventoryItem": {"id": pid.replace("Product", "InventoryItem")},
                           "selectedOptions": [{"name": o["name"], "value": o["values"][0]["name"]} for o in v["product"]["productOptions"]]}
            self.products[v["product"]["handle"]] = {"id": pid, "variants": [placeholder], "input": v["product"]}
            data = {"productCreate": {"product": {"id": pid}, "userErrors": []}}
        elif op == "productVariantsBulkCreate":
            p = next(p for p in self.products.values() if p["id"] == v["productId"])
            out = []
            if v["strategy"] == "REMOVE_STANDALONE_VARIANT":
                p["variants"] = []
            for var in v["variants"]:
                vid = f"gid://shopify/ProductVariant/{sum(len(x['variants']) for x in self.products.values()) + 100}"
                rec = {"id": vid, "sku": var["inventoryItem"]["sku"], "price": var["price"],
                       "inventoryItem": {"id": vid.replace("ProductVariant", "InventoryItem")},
                       "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in var["optionValues"]],
                       "qty": var["inventoryQuantities"][0]["availableQuantity"],
                       "barcode": var.get("barcode"), "alt": [m["alt"] for m in v["media"]]}
                p["variants"].append(rec)
                out.append({"id": vid, "sku": rec["sku"]})
            data = {"productVariantsBulkCreate": {"productVariants": out, "userErrors": []}}
        else:
            data = {"publishablePublish": {"userErrors": []}}
        return httpx2.Response(200, json={"data": data})


@pytest.fixture
def env(s3, store):
    settings = Settings(s3_bucket=BUCKET, helper_token=TOKEN, shopify_shop_domain="test.myshopify.com",
                        review_base_url="https://comics-01", n8n_internal_url="http://127.0.0.1:9")
    claude = FakeClaude()
    cfg = load_pricing()
    cfg["marktpreis"]["automatisch"] = True  # the flows test the automatic web search; pricing.yaml has it off
    shop_api = FakeShopifyAPI()
    shop = Shopify("test.myshopify.com", "tok", "2026-07", "1", transport=httpx2.MockTransport(shop_api))
    app = app_module.app
    app.dependency_overrides = {
        app_module.get_settings: lambda: settings,
        app_module.get_store: lambda: store,
        app_module.get_claude: lambda: claude,
        app_module.get_shopify: lambda: shop,
        app_module.get_cfg: lambda: cfg,
    }
    yield SimpleNamespace(client=TestClient(app), claude=claude, shop=shop_api, s3=s3, store=store, cfg=cfg)
    app.dependency_overrides = {}


H = {"X-Helper-Token": TOKEN}


def review_form(**over):
    form = dict(titel="Asterix", untertitel="Asterix bei den Olympischen Spielen", ausgabe="12", verlag="Ehapa",
                jahr="2025", sprache="de", ean_isbn="9783770400123", format="Softcover", zustand="2",
                basis_z1="10,00", preis_override="", notiz="", lagerposition="Regal1/Fach2")
    form.update(over)
    return form


def test_format_ist_ein_dropdown_mit_hardcover_und_softcover(env):
    cid = recognize_pdf(env)
    page = env.client.get(f"/review/{cid}").text
    assert '<select name="format">' in page
    assert "<option selected>Softcover</option>" in page and "<option>Hardcover</option>" in page
    assert env.claude.recognition_kwargs["system"].count("Hardcover oder Softcover") == 1


def test_ohne_formatwert_ist_softcover_vorausgewaehlt(env):
    cid = recognize_pdf(env)
    side = env.store.read_json(f"eingang/{cid}.json")
    side["vorschlag"]["format"] = ""
    env.store.write_json(f"eingang/{cid}.json", side)
    page = env.client.get(f"/review/{cid}").text
    assert "<option selected>Softcover</option>" in page and "<option>Hardcover</option>" in page
    assert "<option value=\"\"" not in page.split('<select name="format">')[1].split("</select>")[0]


def test_hardcover_der_ki_wird_vorausgewaehlt(env):
    env.claude.format = "Hardcover"
    cid = recognize_pdf(env)
    assert "<option selected>Hardcover</option>" in env.client.get(f"/review/{cid}").text


def test_alter_formatwert_bleibt_im_dropdown_erhalten(env):
    cid = recognize_pdf(env)
    side = env.store.read_json(f"eingang/{cid}.json")
    side["vorschlag"]["format"] = "Album"
    env.store.write_json(f"eingang/{cid}.json", side)
    page = env.client.get(f"/review/{cid}").text
    assert "<option selected>Album</option>" in page and "<option>Hardcover</option>" in page


def test_token_required(env):
    assert env.client.post("/api/scans/claim").status_code == 401
    assert env.client.get("/healthz").status_code == 200


def test_full_lifecycle(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)

    # ingest: claimed exactly once
    assert c.post("/api/scans/claim", headers=H).json()["ids"] == [cid]
    assert c.post("/api/scans/claim", headers=H).json()["ids"] == []

    # recognition
    r = c.post(f"/api/scans/{cid}/recognize", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["titel"], body["ki_status"], body["review_url"]) == ("Asterix", "sicher", f"https://comics-01/review/{cid}")
    side = env.store.read_json(f"eingang/{cid}.json")
    assert side["preis_vorschlag"] == {"basis_z1": 4.66, "quelle": "coverpreis"}  # 6.99 EUR, current year
    assert env.store.get_tags(f"eingang/{cid}.pdf")["status"] == "offen"
    assert env.store.exists(f"bilder/{cid}-1.jpg") and env.store.exists(f"bilder/{cid}-2.jpg")
    # repeated call (e.g. n8n retry) does not call Claude again
    assert c.post(f"/api/scans/{cid}/recognize", headers=H).json()["bereits_erkannt"] is True
    assert env.claude.calls == 1

    # review UI
    page = c.get("/review/")
    assert page.status_code == 200 and "Asterix" in page.text and "Zu prüfen" in page.text
    form = c.get(f"/review/{cid}")
    assert form.status_code == 200 and "4.66" in form.text and "Zu prüfen" in form.text
    assert c.get(f"/review/bild/{cid}/1").headers["content-type"] == "image/jpeg"
    r = c.post(f"/review/{cid}", data=review_form(), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/review/?fertig=1"
    side = env.store.read_json(f"eingang/{cid}.json")
    assert side["entscheidung"]["preis"]["final"] == 7.5   # 10 x 0.75
    assert side["entscheidung"]["korrigiert"] is False
    # the webhook takes a fresh confirmation to Shopify; the 15-minute poll must not run it a second time
    assert c.get("/api/scans/confirmed", headers=H).json()["ids"] == []
    side["entscheidung"]["am"] = "2026-01-01T10:00:00Z"   # webhook lost: the poll picks it up later
    env.store.write_json(f"eingang/{cid}.json", side)
    assert c.get("/api/scans/confirmed", headers=H).json()["ids"] == [cid]
    # confirmed copy stays visible with its status until Shopify, but no longer counts as open
    page = c.get("/review/?fertig=1")
    assert "Offene Comics (0)" in page.text and 'id="status-bestaetigt"' in page.text
    assert 'id="status-offen"' not in page.text   # empty groups are not shown
    assert f'href="/review/{cid}"' in page.text   # still opens, read-only, to take it back (ADR-0006)
    # second submit is rejected
    assert c.post(f"/review/{cid}", data=review_form(), follow_redirects=False).status_code == 409

    # finalize before Shopify is refused (Shopify first, so the variant id is known)
    assert c.post(f"/api/scans/{cid}/finalize", headers=H).status_code == 409

    # Shopify, idempotent
    r = c.post(f"/api/scans/{cid}/shopify", headers=H).json()
    sku = r["sku"]
    assert sku == "cmx-11000" and r["created"] and not r["zusammengefuehrt"]   # the shop's running number, ADR-0012
    assert c.post(f"/api/scans/{cid}/shopify", headers=H).json()["created"] is False
    product = env.shop.products["asterix-12-ehapa-z2"]
    assert [(v["sku"], v["price"], v["qty"]) for v in product["variants"]] == [(sku, "7.50", 1)]
    assert [o["name"] for o in product["variants"][0]["selectedOptions"]] == ["Zustand"]      # no Exemplar option any more
    assert list(env.shop.lagerpositionen.values()) == ["Regal1/Fach2"] and env.shop.calls.count("lagerpositionSet") == 1

    # finalize: metadata + move to aktiv/
    r = c.post(f"/api/scans/{cid}/finalize", headers=H).json()
    assert r["status"] == "aktiv"
    head = env.s3.head_object(Bucket=BUCKET, Key=f"aktiv/{cid}.pdf")
    meta = storage.decode_metadata(head["Metadata"])
    assert meta["titel"] == "Asterix" and meta["zustand"] == "2" and meta["preis-final"] == "7.50"
    assert meta["preis-quelle"] == "manuell" and meta["sku"] == sku and meta["shopify-variant-id"]
    assert meta["exemplar-id"] == cid and meta["ki-konfidenz"] == "0.95"
    assert meta["kurz-id"] == storage.short_id(cid) and meta["lagerposition"] == "Regal1/Fach2"
    assert c.post(f"/api/scans/{cid}/finalize", headers=H).json()["bereits_erledigt"] is True
    # copies in the shop stay visible in their own greyed-out group, read-only and not counted as open
    page = c.get("/review/").text
    assert 'id="status-aktiv"' in page and "Zuletzt in den Shop" in page and 'class="fall panel im-shop"' in page
    assert f'/review/bild/{cid}/1' in page and f'href="/review/{cid}"' not in page
    assert "Zustand 2 · 7,50 €" in page and "Offene Comics (0)" in page
    assert f'href="https://test.myshopify.com/admin/products/{product["id"].rsplit("/", 1)[1]}" target="_blank"' in page


def test_shop_group_shows_only_last_copies(env):
    """Sold copies stay in aktiv/ (ADR-0025), so the review shows only the latest SHOP_LIST_LIMIT."""
    for _ in range(app_module.SHOP_LIST_LIMIT + 1):
        upload_scan(env.s3, str(uuid.uuid4()), prefix="aktiv", tags="status=aktiv")
    page = env.client.get("/review/").text
    assert page.count('class="fall panel im-shop"') == app_module.SHOP_LIST_LIMIT == 30


def _confirm_and_shop(env, **form):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    c.post(f"/review/{cid}", data=review_form(**form), follow_redirects=False)
    return cid, c.post(f"/api/scans/{cid}/shopify", headers=H).json()


def test_same_condition_adds_to_the_quantity_of_one_variant(env):
    """ADR-0012: not every copy is scanned; 3 + 2 identical copies are one variant with quantity 5."""
    first_id, first = _confirm_and_shop(env, anzahl="3")
    second_id, second = _confirm_and_shop(env, anzahl="2")
    product = env.shop.products["asterix-12-ehapa-z2"]
    assert [(v["sku"], v["qty"]) for v in product["variants"]] == [(first["sku"], 5)]
    assert (second["zusammengefuehrt"], second["created"], second["sku"]) == (True, False, first["sku"])
    assert second["product_id"] == first["product_id"] and second["variant_id"] == first["variant_id"]
    assert env.shop.calls.count("productCreate") == env.shop.calls.count("productVariantsBulkCreate") == 1
    assert env.store.read_json(f"eingang/{second_id}.json")["shopify"]["zusammengefuehrt"] is True


def test_merging_keeps_the_price_and_notes_a_different_one(env):
    _confirm_and_shop(env)
    cid, second = _confirm_and_shop(env, basis_z1="20,00")             # would be 14.99
    assert env.shop.products["asterix-12-ehapa-z2"]["variants"][0]["price"] == "7.50"
    assert second["preis_abweichend"] == "7.50"
    assert env.store.read_json(f"eingang/{cid}.json")["shopify"]["preis_abweichend"] == "7.50"


def test_each_condition_is_its_own_product(env):
    """ADR-0012: the eBay condition is a product field, so one product holds exactly one condition."""
    for zustand, anzahl in (("2", "1"), ("3", "1"), (["1", "3"], "5")):
        assert _confirm_and_shop(env, zustand=zustand, anzahl=anzahl)[1]["created"] is True
    products = env.shop.products
    assert list(products) == ["asterix-12-ehapa-z2", "asterix-12-ehapa-z3", "asterix-12-ehapa-z1-3"]
    assert [[v["qty"] for v in p["variants"]] for p in products.values()] == [[1], [1], [5]]
    assert [ebay_felder(p)["condition_id"] for p in products.values()] == ["4000", "5000", "5000"]
    assert ["Sammelposten:</strong>" in p["input"]["descriptionHtml"] for p in products.values()] == [False, False, True]
    # the same comic in several conditions stays connected by its key
    assert all("comic-key:asterix-12-ehapa" in p["input"]["tags"] for p in products.values())


def ebay_felder(product):
    return {m["key"]: m["value"] for m in product["input"]["metafields"] if m["namespace"] == "ebay"}


def test_new_product_is_a_draft_for_ebay_with_one_condition(env):
    _confirm_and_shop(env, herkunft="frankobelgisch", zeichner_autor="Albert Uderzo")
    product = env.shop.products["asterix-12-ehapa-z2"]
    created = product["input"]
    assert created["status"] == "DRAFT" and "ebay-pending" in created["tags"]
    assert created["productOptions"] == [{"name": "Zustand", "values": [{"name": "2 – Sehr gut"}]}]
    assert len(product["variants"]) == 1
    f = ebay_felder(product)
    assert (f["condition_id"], f["condition_name"], f["category_id"]) == ("4000", "Sehr gut", "121889")
    assert json.loads(f["item_specifics"])["Zeichner/Autor"] == ["Albert Uderzo"]


def test_counting_into_a_product_changes_nothing_but_the_quantity(env):
    _confirm_and_shop(env)
    before = json.dumps(env.shop.products["asterix-12-ehapa-z2"]["input"])
    env.shop.calls.clear()
    _confirm_and_shop(env, herkunft="disney", titel="Asterix", anzahl="2")
    product = env.shop.products["asterix-12-ehapa-z2"]
    assert json.dumps(product["input"]) == before and product["variants"][0]["qty"] == 3
    assert not {"productCreate", "productUpdate", "metafieldsSet"} & set(env.shop.calls)


def test_product_left_unfinished_by_a_crash_is_completed(env):
    """productCreate went through, productVariantsBulkCreate did not: Shopify's placeholder variant has no SKU."""
    env.shop.fail_once = "productVariantsBulkCreate"
    cid, r = _confirm_and_shop(env, anzahl="3")
    assert "Shopify" in r["detail"] and env.shop.products["asterix-12-ehapa-z2"]["variants"][0]["sku"] is None
    r = env.client.post(f"/api/scans/{cid}/shopify", headers=H).json()
    (variant,) = env.shop.products["asterix-12-ehapa-z2"]["variants"]
    assert (variant["sku"], variant["price"], variant["qty"]) == (r["sku"], "7.50", 3) and r["created"]
    assert env.shop.calls.count("productCreate") == 1


def test_retry_counts_nothing_when_the_sku_search_lags(env, monkeypatch):
    """The variant was created, then the call failed; Shopify's search does not know the new SKU yet."""
    env.shop.fail_once = "metafieldsSet"   # writing the Lagerposition, after the variant exists
    cid, r = _confirm_and_shop(env, anzahl="3")
    assert "Shopify" in r["detail"]
    monkeypatch.setattr(Shopify, "find_variant_by_sku", lambda self, sku: None)
    r = env.client.post(f"/api/scans/{cid}/shopify", headers=H).json()
    (variant,) = env.shop.products["asterix-12-ehapa-z2"]["variants"]
    assert (variant["qty"], variant["sku"]) == (3, r["sku"]) and not r["zusammengefuehrt"]
    assert list(env.shop.lagerpositionen.values()) == ["Regal1/Fach2"]


def test_variant_whose_sku_was_emptied_in_shopify_is_kept(env):
    _confirm_and_shop(env, anzahl="7")
    env.shop.products["asterix-12-ehapa-z2"]["variants"][0].update(sku="", price="25.00")
    cid, r = _confirm_and_shop(env)
    (variant,) = env.shop.products["asterix-12-ehapa-z2"]["variants"]
    assert (variant["qty"], variant["price"]) == (8, "25.00") and r["zusammengefuehrt"]
    assert env.client.post(f"/api/scans/{cid}/finalize", headers=H).status_code == 200


def test_product_without_a_matching_variant_is_refused(env):
    _confirm_and_shop(env)
    env.shop.products["asterix-12-ehapa-z2"]["variants"][0]["selectedOptions"] = [{"name": "Zustand", "value": "geändert"}]
    _, r = _confirm_and_shop(env)
    assert "2 – Sehr gut" in r["detail"] and len(env.shop.products["asterix-12-ehapa-z2"]["variants"]) == 1


def test_comic_confirmed_before_the_ebay_details_is_refused(env):
    cid = erkannt(env)
    env.client.post(f"/review/{cid}", data=review_form(), follow_redirects=False)
    side = side_of(env, cid)
    del side["entscheidung"]["ebay"]
    env.store.write_json(f"eingang/{cid}.json", side)
    r = env.client.post(f"/api/scans/{cid}/shopify", headers=H)
    assert r.status_code == 502 and "Zurückholen" in r.json()["detail"] and env.shop.products == {}


def test_without_a_tag_for_new_products_none_is_set(env):
    env.cfg["ebay"]["tag_neu"] = ""   # sandbox: same shop, its test articles must not reach eBay
    _confirm_and_shop(env)
    tags = env.shop.products["asterix-12-ehapa-z2"]["input"]["tags"]
    assert "ebay-pending" not in tags and "" not in tags


ASTERIX = {"titel": "Asterix", "ausgabe": "12", "verlag": "Ehapa", "ebay": {"herkunft": "frankobelgisch"}}


def test_long_title_loses_the_publisher_first(env):
    titel = lambda untertitel: artikel_felder(ASTERIX | {"untertitel": untertitel}, [2], env.cfg)["title"]  # noqa: E731
    assert titel("Bei den Olympischen Spielen") == "Asterix 12 – Bei den Olympischen Spielen (Ehapa)"
    assert titel("Wort " * 12 + "Ende") == "Asterix 12 – " + "Wort " * 12 + "Ende"      # 77 characters without "(Ehapa)"
    assert titel("Wort " * 30) == ("Asterix 12 – " + "Wort " * 13).strip()
    lang = artikel_felder(ASTERIX | {"untertitel": "Wort " * 30, "erstauflage": True}, [2], env.cfg)["title"]
    assert lang.endswith("Wort – Erstauflage") and len(lang) <= 80   # the note is never cut off
    assert artikel_handle(ASTERIX | {"titel": "Wort " * 20}, [1, 2, 3]) == "wort-" * 20 + "12-ehapa-z1-3"


def test_too_long_sku_or_description_is_refused(env):
    shop = app_module.app.dependency_overrides[app_module.get_shopify]()
    args = dict(copy_short_id="aaaaaaaa", zustand=2, price=5.99, image_urls=[], cfg=env.cfg)
    with pytest.raises(ShopifyError, match="SKU"):
        shop.add_copy(proposal=ASTERIX, sku="x" * 51, **args)
    with pytest.raises(ShopifyError, match="Beschreibung"):
        shop.add_copy(proposal=ASTERIX | {"format": "x" * 500_000}, sku="cmx-1", **args)
    assert env.shop.products == {}
    assert len(make_sku("Sehr langer Titel " * 5, "1987/23-sonderheft", "1-3", "aaaaaaaa")) <= 50


def test_many_copies_in_one_condition_is_a_plain_variant_not_a_lot(env):
    _confirm_and_shop(env, zustand="2", anzahl="200")
    product = env.shop.products["asterix-12-ehapa-z2"]
    (variant,) = product["variants"]
    assert variant["qty"] == 200 and {"name": "Zustand", "value": "2 – Sehr gut"} in variant["selectedOptions"]
    assert "Sammelposten:</strong>" not in product["input"]["descriptionHtml"]


@pytest.mark.parametrize("eingabe,barcode", [
    ("9783551728005", "9783551728005"), ("978-3-551-72800-5", "9783551728005"),
    ("3551716684", "9783551716682"),        # old ISBN-10: as the 13 digits Shopify and eBay expect
    ("419160690595305", "4191606905953"),   # with the two digits of the add-on code
    ("9783551728006", None), ("3551716685", None), ("12345", None), ("", None)])   # misread: rather none than a wrong one
def test_barcode_nur_mit_gueltiger_pruefziffer(eingabe, barcode):
    assert shopify_module.barcode(eingabe) == barcode


def test_neuer_artikel_hat_barcode_und_bildtexte_mit_neuem_zustand(env):
    _confirm_and_shop(env, ean_isbn="978-3-551-72800-5")
    (variant,) = env.shop.products["asterix-12-ehapa-z2"]["variants"]
    assert variant["barcode"] == "9783551728005"
    assert variant["alt"] == ["Asterix 12, Zustand 2 – Sehr gut"] * 2


def test_description_says_the_pictures_are_own_photos(env):
    _confirm_and_shop(env)
    desc = env.shop.products["asterix-12-ehapa-z2"]["input"]["descriptionHtml"]
    assert "Einzelne Exemplare haben wir selbst gescannt" not in desc
    assert "eigene Fotos" in desc and "Beispielexemplar" not in desc   # eBay allows no stock photos for used items


def test_retry_of_a_merge_counts_once(env):
    shop = app_module.app.dependency_overrides[app_module.get_shopify]()
    args = dict(proposal=ASTERIX, zustand=2, price=5.99,
                image_urls=["https://x/1.jpg"], cfg=env.cfg)
    shop.add_copy(copy_short_id="aaa", sku="11000", anzahl=3, lagerposition="Regal1/Fach2", **args)
    for _ in range(2):                                                    # n8n retry after a crash before the sidecar write
        shop.add_copy(copy_short_id="bbb", sku="11001", anzahl=2, lagerposition="Regal1/Fach2",
                      idempotency_key="copy-b", **args)
    assert env.shop.products["asterix-12-ehapa-z2"]["variants"][0]["qty"] == 5


def test_merging_appends_a_different_lagerposition_once(env):
    shop = app_module.app.dependency_overrides[app_module.get_shopify]()
    args = dict(proposal=ASTERIX, zustand=2, price=5.99,
                image_urls=["https://x/1.jpg"], cfg=env.cfg)
    shop.add_copy(copy_short_id="aaa", sku="11000", lagerposition="Regal1/Fach2", **args)
    shop.add_copy(copy_short_id="bbb", sku="11001", lagerposition="Regal3/Fach4", idempotency_key="b", **args)
    shop.add_copy(copy_short_id="ccc", sku="11002", lagerposition="Regal3/Fach4", idempotency_key="c", **args)   # already in
    assert list(env.shop.lagerpositionen.values()) == ["Regal1/Fach2; Regal3/Fach4"]
    too_long = "Regal9/Fach9-" + "x" * 40
    with pytest.raises(ShopifyError, match="60 Zeichen"):
        shop.add_copy(copy_short_id="ddd", sku="11003", lagerposition=too_long, idempotency_key="d", **args)
    assert env.shop.products["asterix-12-ehapa-z2"]["variants"][0]["qty"] == 3   # refused before anything was counted


def test_shopify_calls_run_one_at_a_time(env, monkeypatch):
    """Two copies of a new title confirmed at the same moment must not both create the product (handle -1)."""
    seen = []
    original = Shopify.add_copy
    monkeypatch.setattr(Shopify, "add_copy", lambda self, **kw: (seen.append(app_module._SHOP_LOCK.locked()), original(self, **kw))[1])
    _confirm_and_shop(env)
    assert seen == [True]


def test_lagerposition_ist_pflicht_und_begrenzt(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    for wert in ("", "   ", "x1" * 31, "im Lager", "testbox"):   # without a number it is no place one can find
        r = c.post(f"/review/{cid}", data=review_form(lagerposition=wert), follow_redirects=False)
        assert r.status_code == 303 and "fehler=" in r.headers["location"]
    assert not env.store.exists(f"skunummern/00011000")                    # no number is burned by a refused form
    r = c.post(f"/review/{cid}", data=review_form(lagerposition="  Postbox4711 "), follow_redirects=False)
    d = env.store.read_json(f"eingang/{cid}.json")["entscheidung"]
    assert (d["lagerposition"], d["sku_nummer"]) == ("Postbox4711", 11000)


def test_sku_nummern_laufen_hoch_und_bleiben_beim_erneuten_bestaetigen(env):
    c = env.client
    ids = []
    for _ in range(2):
        cid = str(uuid.uuid4())
        upload_scan(env.s3, cid)
        c.post("/api/scans/claim", headers=H)
        c.post(f"/api/scans/{cid}/recognize", headers=H)
        assert c.post(f"/review/{cid}", data=review_form(), follow_redirects=False).status_code == 303
        ids.append(cid)
    nummern = [env.store.read_json(f"eingang/{i}.json")["entscheidung"]["sku_nummer"] for i in ids]
    assert nummern == [11000, 11001]
    c.post(f"/review/{ids[0]}/zurueckholen")
    c.post(f"/review/{ids[0]}", data=review_form(lagerposition="Regal2/Fach1"), follow_redirects=False)
    d = env.store.read_json(f"eingang/{ids[0]}.json")["entscheidung"]
    assert (d["sku_nummer"], d["lagerposition"]) == (11000, "Regal2/Fach1")   # same number, new position
    assert not env.store.exists("skunummern/00011002")
    assert [c.post(f"/api/scans/{i}/shopify", headers=H).json()["sku"] for i in ids] == ["cmx-11000", "cmx-11000"]  # one variant


def test_altfall_ohne_nummer_behaelt_die_lange_sku(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    c.post(f"/review/{cid}", data=review_form(), follow_redirects=False)
    side = env.store.read_json(f"eingang/{cid}.json")
    side["entscheidung"].pop("sku_nummer"), side["entscheidung"].pop("lagerposition")   # confirmed before the numbers
    env.store.write_json(f"eingang/{cid}.json", side)
    assert c.post(f"/api/scans/{cid}/shopify", headers=H).json()["sku"] == f"asterix-12-z2-{storage.short_id(cid)}"
    assert env.shop.lagerpositionen == {}


def test_lagerposition_wird_auch_bei_vorhandener_variante_geschrieben(env):
    shop = app_module.app.dependency_overrides[app_module.get_shopify]()
    args = dict(copy_short_id="abc", proposal=ASTERIX, zustand=2,
                price=5.99, image_urls=["https://x/1.jpg"], cfg=env.cfg, sku="11000")
    assert shop.add_copy(lagerposition="Regal1/Fach2", **args).created is True
    assert shop.add_copy(lagerposition="Regal3/Fach4", **args).created is False   # retry after a failed sidecar write
    assert list(env.shop.lagerpositionen.values()) == ["Regal1/Fach2; Regal3/Fach4"]   # merged, never overwritten


def test_lagerposition_definition_wird_nur_einmal_angelegt(env):
    shop = app_module.app.dependency_overrides[app_module.get_shopify]()
    assert shop.ensure_lagerposition_definition() is True
    assert shop.ensure_lagerposition_definition() is False
    assert env.shop.definitionen == [{"name": "Lagerposition", "namespace": "comic", "key": "lagerposition",
                                      "type": "single_line_text_field", "ownerType": "PRODUCTVARIANT"}]


def test_review_zeigt_pflichtfeld_und_nummer(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    page = c.get(f"/review/{cid}").text
    assert 'name="lagerposition" id="lagerposition"' in page and "required" in page and "comics-lagerposition" in page
    c.post(f"/review/{cid}", data=review_form(lagerposition="Regal1/Fach2"), follow_redirects=False)
    assert "Nr. <b>11000</b> · Regal1/Fach2" in c.get(f"/review/{cid}").text


def test_review_validation_and_override(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    r = c.post(f"/review/{cid}", data=review_form(basis_z1=""), follow_redirects=False)
    assert r.status_code == 303 and "fehler=" in r.headers["location"]
    r = c.post(f"/review/{cid}", data=review_form(titel="Asterix Mega", preis_override="7,50"), follow_redirects=False)
    assert r.status_code == 303
    d = env.store.read_json(f"eingang/{cid}.json")["entscheidung"]
    assert d["preis"]["final"] == 7.5 and d["preis"]["ueberschrieben"] and d["korrigiert"] is True


def test_a_whole_own_price_becomes_x_99(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    for unsinn in ("nan", "inf"):
        assert "Preis+bitte" in c.post(f"/review/{cid}", data=review_form(preis_override=unsinn), follow_redirects=False).headers["location"]
    c.post(f"/review/{cid}", data=review_form(preis_override="18"))
    assert env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["preis"]["final"] == 17.99


def test_wrong_page_count_goes_to_error_path(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid, pages=1)
    c.post("/api/scans/claim", headers=H)
    r = c.post(f"/api/scans/{cid}/recognize", headers=H)
    assert r.status_code == 422
    r = c.post(f"/api/scans/{cid}/fail", headers=H, json={"fehler": r.json()["detail"]})
    assert r.json()["status"] == "fehler"
    assert env.store.get_tags(f"eingang/{cid}.pdf")["status"] == "fehler"
    assert env.claude.calls == 0
    # failed case still opens in the review UI (no AI proposal, no images) and can be re-queued
    page = c.get(f"/review/{cid}")
    assert page.status_code == 200 and "Erneut erkennen" in page.text
    assert c.post(f"/review/{cid}/neu-erkennen", follow_redirects=False).status_code == 303
    assert c.post("/api/scans/claim", headers=H).json()["ids"] == [cid]


def test_review_delete_moves_to_papierkorb(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    # still owned by n8n (status neu/in-arbeit): not deletable
    assert c.post(f"/review/{cid}/loeschen", follow_redirects=False).status_code == 409
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    page = c.get(f"/review/{cid}").text
    assert 'action="/review/' + cid + '/loeschen"' in page and 'form="loeschen"' in page
    r = c.post(f"/review/{cid}/loeschen", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/review/?geloescht={cid}"
    assert not env.store.exists(f"eingang/{cid}.pdf") and not env.store.exists(f"eingang/{cid}.json")
    assert env.store.get_tags(f"papierkorb/{cid}.pdf")["status"] == "geloescht"
    assert env.store.exists(f"papierkorb/{cid}.json")
    assert cid not in c.get("/review/").text
    assert "gelöscht" in c.get(f"/review/?geloescht={cid}").text
    assert c.post(f"/review/{cid}/loeschen", follow_redirects=False).status_code == 404


def test_review_reopen_confirmed_copy(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    assert c.post(f"/review/{cid}/zurueckholen", follow_redirects=False).status_code == 409  # not confirmed yet
    c.post(f"/review/{cid}", data=review_form(titel="Asterix Mega"),
           follow_redirects=False)
    assert f'href="/review/{cid}"' in c.get("/review/").text  # confirmed card links to the detail view
    page = c.get(f"/review/{cid}").text
    assert "Zurückholen und ändern" in page and "Bestätigen und in den Shop</button>" not in page
    r = c.post(f"/review/{cid}/zurueckholen", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/review/{cid}"
    assert env.store.get_tags(f"eingang/{cid}.pdf")["status"] == "offen"
    page = c.get(f"/review/{cid}").text
    assert 'value="Asterix Mega"' in page and "Bestätigen und in den Shop</button>" in page
    # once in Shopify, a confirmation can no longer be taken back
    c.post(f"/review/{cid}", data=review_form(), follow_redirects=False)
    side = env.store.read_json(f"eingang/{cid}.json")
    side["shopify"] = {"product_id": "gid://shopify/Product/1"}
    env.store.write_json(f"eingang/{cid}.json", side)
    assert c.post(f"/review/{cid}/zurueckholen", follow_redirects=False).status_code == 409
    assert "Schon in Shopify angelegt" in c.get(f"/review/{cid}").text


def test_review_pages_are_never_cached(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    for url in ("/review/", f"/review/{cid}", "/review/hochladen"):
        r = c.get(url)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store", url
    assert "pageshow" in c.get("/review/").text  # bfcache restore triggers a reload


def test_low_confidence_needs_recheck(env):
    env.claude.titel_sicherheit = 0.5
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    assert c.post(f"/api/scans/{cid}/recognize", headers=H).json()["ki_status"] == "nachkontrolle"


def test_refusal_is_error(env):
    env.claude.stop_reason = "refusal"
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    assert c.post(f"/api/scans/{cid}/recognize", headers=H).status_code == 502


def test_daily_report(env):
    c = env.client
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for cid in ids:
        upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    for cid in ids:
        c.post(f"/api/scans/{cid}/recognize", headers=H)
    env.claude.titel_sicherheit = 0.3
    low = str(uuid.uuid4())
    upload_scan(env.s3, low)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{low}/recognize", headers=H)
    # one confirmed and moved to aktiv/
    c.post(f"/review/{ids[0]}", data=review_form(), follow_redirects=False)
    c.post(f"/api/scans/{ids[0]}/shopify", headers=H)
    c.post(f"/api/scans/{ids[0]}/finalize", headers=H)

    r = c.get("/api/report/daily", headers=H).json()
    assert (r["gescannt"], r["offen"], r["sicher"], r["nachkontrolle"]) == (4, 3, 3, 1)
    assert r["gesamt_offen"] == 3 and "Gescannt:            4" in r["text"]
    # nothing in a window that ended before the scans
    old = report.daily(env.store, now=datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert old["gescannt"] == 0


def test_review_list_grouped_by_status(env):
    c = env.client
    offen, neu, fehler = (str(uuid.uuid4()) for _ in range(3))
    upload_scan(env.s3, offen)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{offen}/recognize", headers=H)
    upload_scan(env.s3, fehler)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{fehler}/fail", headers=H, json={"fehler": "kaputt"})
    upload_scan(env.s3, neu)

    page = c.get("/review/").text
    assert "Offene Comics (2)" in page
    # scans still in workflow 01 (neu) on top with live progress, then the work (offen, fehler)
    pos = [page.index(f'id="status-{s}"') for s in ("neu", "offen", "fehler")]
    assert pos == sorted(pos)
    assert pos[0] < page.index(neu) < pos[1] < page.index(offen) < pos[2] < page.index(fehler)
    assert f'href="/review/{neu}"' not in page and 'id="status-bestaetigt"' not in page


def test_lookup_links_use_title_and_subtitle(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    # shown with and without a cover price proposal
    for _ in range(2):
        page = c.get(f"/review/{cid}").text
        assert "comicguide.de/search?search=Asterix+Asterix+bei+den+Olympischen+Spielen" in page
        assert "search?search=Asterix+12" not in page
        side = env.store.read_json(f"eingang/{cid}.json")
        side["preis_vorschlag"] = None
        env.store.write_json(f"eingang/{cid}.json", side)


def test_scan_time_in_local_time():
    from datetime import datetime, timezone

    from comic_helper.app import _local_time
    assert _local_time("2026-07-01T10:05:00Z") == "01.07.2026 12:05"  # CEST
    assert _local_time(datetime(2026, 1, 1, 10, 5, tzinfo=timezone.utc), "%d.%m. %H:%M") == "01.01. 11:05"
    assert _local_time("") == ""


def test_the_price_source_is_found_without_asking(env):
    c = env.client

    def quelle(cid, basis):
        r = c.post(f"/review/{cid}", data=review_form(basis_z1=basis, zustand="1", preis_multiplikator="2"), follow_redirects=False)
        assert "fehler=" not in r.headers["location"]
        p = env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["preis"]
        c.post(f"/review/{cid}/zurueckholen")
        return p["quelle"], p["multiplikator"]

    cid, _ = _recognize_with_catalog(env, fake(e("ASTERIX", 1, 40, z1=8), e("ASTERIX", 12, z1=30, titel="VC")))
    page = c.get(f"/review/{cid}").text
    assert "preisquelle" not in page and ">Quelle<" not in page
    assert [quelle(cid, b) for b in ("8,00", "30", "9")] == [("katalog", 2.0), ("katalog", 2.0), ("manuell", 2.0)]
    side = env.store.read_json(f"eingang/{cid}.json")   # offers are retail prices already: no multiplier
    env.store.write_json(f"eingang/{cid}.json", side | {"preis_vorschlag": {"basis_z1": 11.0, "quelle": "booklooker"}})
    assert [quelle(cid, b) for b in ("11", "8")] == [("booklooker", 1.0), ("manuell", 2.0)]


def test_the_cover_price_suggestion_fills_the_price(env):
    cid, side = _recognize_with_catalog(env, None)
    assert side["preis_vorschlag"]["quelle"] == "coverpreis"
    page = env.client.get(f"/review/{cid}").text
    assert 'value="4.66"' in page.split('id="basis"')[1].split(">")[0] and "Beleg" not in page


def test_an_own_price_is_enough(env):
    c = env.client
    cid, _ = _recognize_with_catalog(env, None)
    r = c.post(f"/review/{cid}", data=review_form(basis_z1="", preis_override=""), follow_redirects=False)
    assert "eigenen Endpreis" in unquote_plus(r.headers["location"])
    r = c.post(f"/review/{cid}", data=review_form(basis_z1="", preis_override="18"), follow_redirects=False)
    assert "fehler=" not in r.headers["location"]
    page = c.get(f"/review/{cid}").text
    assert 'value="17.99"' in page.split('id="override"')[1].split(">")[0] and 'value=""' in page.split('id="basis"')[1].split(">")[0]
    c.post(f"/api/scans/{cid}/shopify", headers=H)
    assert env.shop.products["asterix-12-ehapa-z2"]["variants"][0]["price"] == "17.99"
    meta = app_module.final_metadata(cid, env.store.read_json(f"eingang/{cid}.json"))
    assert (meta["preis-basis-z1"], meta["preis-faktor"], meta["preis-final"], meta["preis-quelle"]) == ("", "", "17.99", "manuell")


def _photo(color: str, size=(3000, 4000), fmt="JPEG") -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


def test_photo_upload_creates_scan_like_the_scanner(env):
    c = env.client
    assert "Comic hochladen" in c.get("/review/hochladen").text
    files = {"cover": ("c.jpg", _photo("red"), "image/jpeg"),
             "rueckseite": ("r.webp", _photo("blue", (800, 600), "WEBP"), "image/webp")}
    r = c.post("/review/hochladen", files=files, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/review/?hochgeladen=")
    cid = r.headers["location"].split("=", 1)[1]
    key = f"eingang/{cid}.pdf"
    assert env.store.get_tags(key) == {"status": "neu"}
    assert env.store.head(key)["ContentType"] == "application/pdf"
    assert pdf.page_count(env.store.get_bytes(key)) == 2
    # from here on it is an ordinary scan
    assert cid in c.post("/api/scans/claim", headers=H).json()["ids"]
    assert c.post(f"/api/scans/{cid}/recognize", headers=H).status_code == 200
    assert "Hochgeladen als" in c.get(f"/review/?hochgeladen={cid}").text


def test_photo_upload_rejects_non_images(env):
    files = {"cover": ("c.txt", b"no image", "text/plain"), "rueckseite": ("r.jpg", _photo("blue"), "image/jpeg")}
    r = env.client.post("/review/hochladen", files=files, follow_redirects=False)
    assert "fehler=" in r.headers["location"] and "Cover" in unquote_plus(r.headers["location"])
    assert not list(env.store.list_scans("eingang"))


def test_review_list_has_upload_dialog(env):
    page = env.client.get("/review/").text
    assert page.count('id="plus"') == 1 and page.count('<dialog class="hochladen"') == 1
    assert 'action="/review/hochladen"' in page and 'name="rueckseite"' in page


def test_booklooker_proposal_prefills_price_and_note(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    side = env.store.read_json(f"eingang/{cid}.json")
    side["preis_vorschlag"] = {"basis_z1": 7.95, "quelle": "booklooker", "hinweis": "Median aus 4 Angeboten",
                               "notiz": "- 7,95 € Booklooker: https://www.booklooker.de/x"}
    env.store.write_json(f"eingang/{cid}.json", side)
    page = c.get(f"/review/{cid}").text
    assert 'value="7.95"' in page and "Booklooker: https://www.booklooker.de/x" in page and "Median aus 4 Angeboten" in page


def test_condition_recommendation_shown_not_preselected(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    side = env.store.read_json(f"eingang/{cid}.json")
    assert (side["vorschlag"]["zustand_ki"], side["vorschlag"]["zustand_ki_begruendung"]) == (1, "Kanten minimal bestoßen, sonst sauber.")
    page = c.get(f"/review/{cid}").text
    assert "KI-Zustandsempfehlung:" in page and "1 – Neuwertig" in page and "KI-Empfehlung</span>" in page
    stufe = re.search(r'<input type="checkbox" name="zustand" value="1"[^>]*>', page).group(0)
    assert "checked" not in stufe  # recommendation is shown, not preselected
    assert 'id="entwurf"' in page and "comics-entwurf:" in page  # draft autosave in browser storage


def test_condition_prompt_uses_scale_from_config():
    from comic_helper.config import load_pricing
    from comic_helper.recognition import system_prompt
    p = system_prompt(load_pricing()["zustaende"])
    assert "zustand_empfehlung" in p and "- 1: Gelesen, aber sehr gepflegt." in p and "Neuwertig" not in p


def test_review_fonts_are_served_locally(env):
    r = env.client.get("/review/static/fonts/Bangers-Regular.ttf")
    assert r.status_code == 200 and len(r.content) > 10_000


def test_upload_triggers_workflow_01(env, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module.httpx2, "post", lambda url, **kw: calls.append((url, kw)))
    files = {"cover": ("c.jpg", _photo("red"), "image/jpeg"), "rueckseite": ("r.jpg", _photo("red"), "image/jpeg")}
    assert env.client.post("/review/hochladen", files=files, follow_redirects=False).status_code == 303
    assert len(calls) == 1 and calls[0][0].endswith("/webhook/scan-neu")
    assert calls[0][1]["headers"]["X-Helper-Token"] == TOKEN


def _upload_lot(env, monkeypatch, anzahl: str) -> str:
    monkeypatch.setattr(app_module.httpx2, "post", lambda url, **kw: None)
    files = {"cover": ("c.jpg", _photo("red"), "image/jpeg"), "rueckseite": ("r.jpg", _photo("red"), "image/jpeg")}
    r = env.client.post("/review/hochladen", files=files, data={"anzahl": anzahl}, follow_redirects=False)
    assert r.status_code == 303, r.headers["location"]
    return r.headers["location"].split("hochgeladen=")[1]


def test_lot_from_upload_to_shopify(env, monkeypatch):
    """ADR-0012: one sample photo, 20 copies, condition range 1-3 -> one variant with quantity 20."""
    c = env.client
    cid = _upload_lot(env, monkeypatch, "20")
    assert env.store.get_tags(f"eingang/{cid}.pdf") == {"status": "neu", "anzahl": "20"}
    c.post("/api/scans/claim", headers=H)
    assert c.post(f"/api/scans/{cid}/recognize", headers=H).status_code == 200
    assert env.store.get_tags(f"eingang/{cid}.pdf")["anzahl"] == "20"   # survives the status change
    assert 'name="anzahl" id="anzahl" min="1" max="999" value="20"' in c.get(f"/review/{cid}").text

    # 1 and 3 chosen: the range is filled in, price factor = mean of 1.0, 0.75, 0.5
    r = c.post(f"/review/{cid}", data=review_form(zustand=["1", "3"], anzahl="20"), follow_redirects=False)
    assert r.status_code == 303 and "fehler" not in r.headers["location"]
    d = env.store.read_json(f"eingang/{cid}.json")["entscheidung"]
    assert (d["zustand"], d["zustaende"], d["anzahl"]) == ("1-3", [1, 2, 3], 20)
    assert d["preis"]["faktor"] == 0.75 and d["preis"]["final"] == 7.5

    sku = c.post(f"/api/scans/{cid}/shopify", headers=H).json()["sku"]
    assert sku == "cmx-11000"
    product = env.shop.products["asterix-12-ehapa-z1-3"]
    variant = product["variants"][0]
    assert variant["qty"] == 20 and variant["price"] == "7.50"
    assert {"name": "Zustand", "value": "Sammelposten · Zustand 1–3"} in variant["selectedOptions"]
    desc = product["input"]["descriptionHtml"]
    assert "Sammelposten:</strong> Von diesem Heft haben wir mehrere Exemplare." in desc
    assert "Zustand 1 bis 3 (Neuwertig bis Gut), nie schlechter" in desc

    meta = c.post(f"/api/scans/{cid}/finalize", headers=H).json()["metadata"]
    assert (meta["zustand"], meta["anzahl"]) == ("1-3", 20)
    assert "20× · Zustand 1–3 · 7,50 €" in c.get("/review/").text


def test_several_conditions_need_a_lot(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    r = c.post(f"/review/{cid}", data=review_form(zustand=["1", "2"], anzahl="1"), follow_redirects=False)
    assert "Mehrere+Zust%C3%A4nde" in r.headers["location"]
    r = c.post(f"/review/{cid}", data=review_form(zustand=[], anzahl="1"), follow_redirects=False)
    assert "Zustand+fehlt" in r.headers["location"]
    assert env.store.get_tags(f"eingang/{cid}.pdf")["status"] == "offen"


def test_upload_rejects_invalid_count(env, monkeypatch):
    monkeypatch.setattr(app_module.httpx2, "post", lambda url, **kw: None)
    files = {"cover": ("c.jpg", _photo("red"), "image/jpeg"), "rueckseite": ("r.jpg", _photo("red"), "image/jpeg")}
    r = env.client.post("/review/hochladen", files=files, data={"anzahl": "0"}, follow_redirects=False)
    assert "Anzahl" in unquote_plus(r.headers["location"])


# --- Inhaltstext (ADR-0010) ------------------------------------------------------------------------
def recognized(env, inhalt_aktiv=True):
    env.cfg["inhalt"]["aktiv"] = inhalt_aktiv
    cid = str(uuid.uuid4())
    upload_scan(env.s3, cid)
    env.client.post("/api/scans/claim", headers=H)
    r = env.client.post(f"/api/scans/{cid}/recognize", headers=H)
    assert r.status_code == 200, r.text
    return cid


def test_recognize_schreibt_inhalt_in_den_vorschlag(env):
    cid = recognized(env)
    side = env.store.read_json(f"eingang/{cid}.json")
    assert side["vorschlag"]["inhalt"]["quelle"] == "rueckseite"
    assert side["vorschlag"]["inhalt"]["text"].startswith("Obelix")
    # written in the recognition call itself: no second Claude call, no separate cost entry
    assert side["laeufe"][-1]["inhalt"] is None and env.claude.inhalt_calls == []
    assert "inhalt_text" in env.claude.recognition_kwargs["system"]
    assert env.store.get_tags(f"eingang/{cid}.pdf").get("schritt") in (None, "")  # cleared when done


def test_recognize_verwirft_unsicheren_inhalt_und_bleibt_offen(env):
    env.claude.inhalt = InhaltErgebnis(text="Irgendwas Erfundenes.", quelle="wissen", sicherheit=0.5)
    cid = recognized(env)
    side = env.store.read_json(f"eingang/{cid}.json")
    assert side["vorschlag"]["inhalt"] is None                      # below inhalt.schwelle
    assert env.store.get_tags(f"eingang/{cid}.pdf")["status"] == "offen"


def test_recognize_ohne_schalter_ruft_inhalt_nicht_auf(env):
    cid = recognized(env, inhalt_aktiv=False)
    side = env.store.read_json(f"eingang/{cid}.json")
    assert "inhalt" not in side["vorschlag"] and side["laeufe"][-1]["inhalt"] is None
    assert env.claude.inhalt_calls == [] and "inhalt_text" not in env.claude.recognition_kwargs["system"]


def test_inhalt_endpunkt_schreibt_neu(env):
    cid = recognized(env)
    assert env.client.post(f"/api/scans/{cid}/inhalt").status_code == 401
    r = env.client.post(f"/api/scans/{cid}/inhalt", headers=H)
    assert r.status_code == 200 and r.json()["text"].startswith("Obelix")
    assert env.claude.inhalt_calls == []  # idempotent: the draft from the recognition exists already
    env.claude.inhalt = InhaltErgebnis(text="Ein ganz neuer Text.", quelle="wissen", sicherheit=0.95)
    r = env.client.post(f"/api/scans/{cid}/inhalt?neu=1", headers=H)
    assert r.json() == {"text": "Ein ganz neuer Text.", "quelle": "wissen", "sicherheit": 0.95}
    side = env.store.read_json(f"eingang/{cid}.json")
    assert side["vorschlag"]["inhalt"]["text"] == "Ein ganz neuer Text."
    assert [e["art"] for e in side["laeufe"]][-1] == "inhalt"
    env.cfg["inhalt"]["aktiv"] = False
    assert env.client.post(f"/api/scans/{cid}/inhalt?neu=1", headers=H).status_code == 409


def test_review_formular_zeigt_inhalt_und_pruefhinweis(env):
    env.claude.inhalt = InhaltErgebnis(text="Ein Text aus dem Wissen.", quelle="wissen", sicherheit=0.9)
    cid = recognized(env)
    page = env.client.get(f"/review/{cid}").text
    assert "Ein Text aus dem Wissen." in page and 'name="inhalt_geprueft"' in page and "Inhalt neu schreiben" in page
    env.cfg["inhalt"]["aktiv"] = False
    assert 'name="inhalt"' not in env.client.get(f"/review/{cid}").text


def test_review_speichert_inhalt_in_entscheidung(env):
    cid = recognized(env)
    text = "Obelix verliert seine Sichel. Eine Reise quer durch Gallien beginnt."
    r = env.client.post(f"/review/{cid}", data=review_form(inhalt=text), follow_redirects=False)
    assert r.status_code == 303 and "fehler" not in r.headers["location"]
    d = env.store.read_json(f"eingang/{cid}.json")["entscheidung"]
    assert d["inhalt"] == {"text": text, "quelle": "rueckseite", "geprueft": False}


def test_review_wissen_ohne_haken_wird_abgelehnt(env):
    env.claude.inhalt = InhaltErgebnis(text="Ein Text aus dem Wissen.", quelle="wissen", sicherheit=0.9)
    cid = recognized(env)
    form = review_form(inhalt="Ein Text aus dem Wissen.")
    r = env.client.post(f"/review/{cid}", data=form, follow_redirects=False)
    assert r.status_code == 303 and "Text+gepr%C3%BCft+best%C3%A4tigen" in r.headers["location"]
    assert "entscheidung" not in env.store.read_json(f"eingang/{cid}.json")
    r = env.client.post(f"/review/{cid}", data=dict(form, inhalt_geprueft="1"), follow_redirects=False)
    assert "fehler" not in r.headers["location"]
    inhalt = env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["inhalt"]
    assert inhalt["quelle"] == "wissen" and inhalt["geprueft"] is True


def test_review_leerer_inhalt_ist_erlaubt(env):
    env.claude.inhalt = InhaltErgebnis(text="Ein Text aus dem Wissen.", quelle="wissen", sicherheit=0.9)
    cid = recognized(env)
    r = env.client.post(f"/review/{cid}", data=review_form(inhalt="  "), follow_redirects=False)
    assert "fehler" not in r.headers["location"]
    assert env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["inhalt"] is None


def test_review_eigener_text_ohne_vorschlag_braucht_keinen_haken(env):
    env.claude.inhalt = InhaltErgebnis(text=None, quelle="keine", sicherheit=0.0)
    cid = recognized(env)
    r = env.client.post(f"/review/{cid}", data=review_form(inhalt="Von Hand geschrieben."), follow_redirects=False)
    assert "fehler" not in r.headers["location"]
    assert env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["inhalt"]["quelle"] == "manuell"


def test_review_inhalt_zu_lang_oder_mit_html_wird_abgelehnt(env):
    cid = recognized(env)
    for bad in ("x" * 601, "Ein <b>Text</b>", "Mehr auf https://example.com"):
        r = env.client.post(f"/review/{cid}", data=review_form(inhalt=bad), follow_redirects=False)
        assert "fehler=Inhalt" in r.headers["location"], bad
    assert "entscheidung" not in env.store.read_json(f"eingang/{cid}.json")


# --- Inhaltstext im Metafeld comic.inhalt (ADR-0012) --------------------------------------------------
def to_shop(env, inhalt=None, **form):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    data = review_form(**form)
    if inhalt is not None:
        data["inhalt"] = inhalt
    assert "fehler" not in c.post(f"/review/{cid}", data=data, follow_redirects=False).headers["location"]
    r = c.post(f"/api/scans/{cid}/shopify", headers=H)
    assert r.status_code == 200, r.text
    return cid, r.json()


def test_neues_produkt_bekommt_inhalts_metafeld(env):
    env.cfg["inhalt"]["aktiv"] = True
    _, res = to_shop(env, inhalt="Obelix verliert seine Sichel.")
    product = env.shop.products["asterix-12-ehapa-z2"]
    assert env.shop.metafields[product["id"]]["value"] == "Obelix verliert seine Sichel."
    assert res["inhalt"] == "gesetzt"


def test_weiteres_exemplar_ueberschreibt_vorhandenen_inhalt_nicht(env):
    to_shop(env, inhalt="Erster Text.")
    _, res = to_shop(env, inhalt="Zweiter Text.")
    product = env.shop.products["asterix-12-ehapa-z2"]
    assert env.shop.metafields[product["id"]]["value"] == "Erster Text."
    assert env.shop.calls.count("metafieldsSet") == 1 and res["inhalt"] == "vorhanden"


def test_vorhandenes_produkt_ohne_inhalt_bekommt_ihn(env):
    to_shop(env)
    _, res = to_shop(env, inhalt="Jetzt mit Text.")
    product = env.shop.products["asterix-12-ehapa-z2"]
    assert env.shop.metafields[product["id"]]["value"] == "Jetzt mit Text." and res["inhalt"] == "gesetzt"


def test_ohne_text_kein_metafieldsSet(env):
    _, res = to_shop(env)
    assert "metafieldsSet" not in env.shop.calls and res["inhalt"] == ""


def test_inhalt_wird_nicht_in_die_beschreibung_geschrieben(env):
    to_shop(env, inhalt="Geheimer Inhaltstext.")
    assert "Geheimer Inhaltstext." not in env.shop.products["asterix-12-ehapa-z2"]["input"]["descriptionHtml"]


def test_fehler_beim_metafeld_bricht_das_anlegen_nicht_ab(env):
    env.shop.metafield_error = "Zugriff verweigert"
    cid, res = to_shop(env, inhalt="Ein Text.")
    assert res["created"] and res["inhalt"].startswith("fehler: ") and "Zugriff verweigert" in res["inhalt"]
    assert len(env.shop.products["asterix-12-ehapa-z2"]["variants"]) == 1
    assert env.store.read_json(f"eingang/{cid}.json")["shopify"]["inhalt"].startswith("fehler: ")


# --- Handle für das Umbenennen des Erfassungsordners (Fußschalter-Erfassung, ADR-0007) --------------------
def test_handle_endpoint_folgt_dem_lebenslauf_des_scans(env):
    from comic_helper.shopify import product_handle
    c, cid = env.client, str(uuid.uuid4())
    assert c.get(f"/api/scans/{cid}/handle").status_code == 401
    assert c.get(f"/api/scans/{cid}/handle", headers=H).status_code == 404
    assert c.get("/api/scans/nicht-gueltig/handle", headers=H).status_code == 400
    upload_scan(env.s3, cid)
    assert c.get(f"/api/scans/{cid}/handle", headers=H).json() == {"id": cid, "status": "neu", "handle": None}
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    r = c.get(f"/api/scans/{cid}/handle", headers=H).json()
    assert r == {"id": cid, "status": "offen", "handle": "asterix-12-ehapa"}
    # a corrected title wins as soon as the reviewer confirmed
    c.post(f"/review/{cid}", data=review_form(titel="Asterix und Obelix"))
    r = c.get(f"/api/scans/{cid}/handle", headers=H).json()
    assert r["status"] == "bestaetigt" and r["handle"] == product_handle("Asterix und Obelix", "12", "Ehapa")


def test_handle_endpoint_meldet_fehler_ohne_handle(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/fail", headers=H, json={"grund": "kaputt"})
    assert c.get(f"/api/scans/{cid}/handle", headers=H).json() == {"id": cid, "status": "fehler", "handle": None}


def test_hochladen_seite_zeigt_das_fussschalter_panel_nur_dort(env):
    page = env.client.get("/review/hochladen").text
    assert 'id="fussschalter"' in page and "127.0.0.1:8099" in page and "/status.json" in page
    assert 'id="taste-neu"' in page and 'id="taste-foto"' in page and 'id="streifen"' in page   # switches + all photos
    assert 'id="lupe"' in page and 'id="raster"' in page                                   # detail view + grid
    assert "Fußschalter" in page and "von Hand" in page and 'name="rueckseite"' in page   # manual upload stays
    assert all(k in page for k in ("Digit1", "Numpad1", "Digit2", "Numpad2"))   # keys 1/2 work without footswitches
    assert 'id="fussschalter"' not in env.client.get("/review/").text                     # not in the list dialog


def test_inhalt_abschnitt_hat_eigene_reiterfarbe_und_kurze_ueberschrift(env):
    env.cfg["inhalt"]["aktiv"] = True
    cid = recognized(env)
    page = env.client.get(f"/review/{cid}").text
    assert ".inhalt  { --reiter:" in page or ".inhalt { --reiter:" in page   # without it the heading is white on white
    assert "<h2>Inhalt</h2>" in page and 'for="inhalt"' in page


# --- Freistellen der Shop-Bilder (ADR-0007) ---------------------------------------------------------------
def shop_image(env, cid, page):
    from PIL import Image
    return Image.open(io.BytesIO(env.store.get_bytes(f"bilder/{cid}-{page}.jpg"))).convert("RGB")


def recognize_pdf(env, data=None):
    cid = str(uuid.uuid4())
    if data is None:
        upload_scan(env.s3, cid)
    else:
        env.s3.put_object(Bucket=BUCKET, Key=f"eingang/{cid}.pdf", Body=data, ContentType="application/pdf",
                          Tagging="status=neu")
    env.client.post("/api/scans/claim", headers=H)
    assert env.client.post(f"/api/scans/{cid}/recognize", headers=H).status_code == 200
    return cid


def test_ohne_unterlage_und_ohne_rahmen_bleiben_die_bilder_ungeschnitten(env):
    cid = recognize_pdf(env)
    assert env.store.read_json(f"eingang/{cid}.json")["bilder_verfahren"] == ["keins", "keins"]


def test_ohne_unterlage_schneidet_der_rahmen_aus_der_erkennung(env):
    plain = shop_image(env, recognize_pdf(env), 1)            # no frame: unchanged
    env.claude.rahmen = ([0.1, 0.1, 0.9, 0.9], [0.2, 0.1, 0.8, 0.9])
    cid = recognize_pdf(env)
    side = env.store.read_json(f"eingang/{cid}.json")
    assert side["bilder_verfahren"] == ["ki", "ki"]
    cut = shop_image(env, cid, 1)
    assert cut.size != plain.size and cut.getpixel((2, 2)) == (255, 255, 255)   # white margin


def test_falsch_herum_gescannte_bilder_werden_gedreht(env):
    plain = shop_image(env, recognize_pdf(env), 1)
    env.claude.drehung = (90, 180)
    cid = recognize_pdf(env)
    assert env.store.read_json(f"eingang/{cid}.json")["bilder_drehung"] == [90, 180]
    turned, upside = shop_image(env, cid, 1), shop_image(env, cid, 2)
    assert turned.size == (plain.height, plain.width) and upside.size == shop_image(env, recognize_pdf(env), 2).size


def test_modell_muss_die_drehung_immer_angeben():
    from comic_helper.recognition import Erkennung
    schema = Erkennung.model_json_schema()
    assert {"cover_drehung", "rueckseite_drehung"} <= set(schema["required"])


def test_review_dreht_ein_foto_von_hand_und_zaehlt_mit(env):
    cid = recognize_pdf(env)
    c = env.client
    before = shop_image(env, cid, 1)
    page = c.get(f"/review/{cid}").text
    assert f'/review/{cid}/drehen' in page and 'data-grad="270"' in page and "?v=" in page
    r = c.post(f"/review/{cid}/drehen", data={"seite": 1, "grad": 90})
    assert r.status_code == 200 and "v" in r.json()
    turned = shop_image(env, cid, 1)
    assert turned.size == (before.height, before.width)
    assert shop_image(env, cid, 2).size == shop_image(env, recognize_pdf(env), 2).size   # the other photo is untouched
    c.post(f"/review/{cid}/drehen", data={"seite": 1, "grad": 270})
    assert shop_image(env, cid, 1).size == before.size
    assert env.store.read_json(f"eingang/{cid}.json")["bilder_manuell"] == [0, 0]   # 90 + 270 = back to start


def test_review_drehen_prueft_eingaben_und_status(env):
    cid = recognize_pdf(env)
    c = env.client
    assert c.post(f"/review/{cid}/drehen", data={"seite": 3, "grad": 90}).status_code == 422
    assert c.post(f"/review/{cid}/drehen", data={"seite": 1, "grad": 45}).status_code == 422
    assert c.post(f"/review/{uuid.uuid4()}/drehen", data={"seite": 1, "grad": 90}).status_code == 404
    env.store.update_tags(f"eingang/{cid}.pdf", status="bestaetigt")
    assert c.post(f"/review/{cid}/drehen", data={"seite": 1, "grad": 90}).status_code == 409
    assert "/drehen" not in c.get(f"/review/{cid}").text    # no buttons once it is confirmed


def test_dunkle_unterlage_wird_ohne_ki_freigestellt(env):
    from PIL import Image, ImageDraw
    pages = []
    for colour in ((200, 40, 40), (40, 160, 60)):
        im = Image.new("RGB", (600, 850), (25, 25, 25))
        ImageDraw.Draw(im).rectangle((120, 150, 479, 699), fill=colour)
        pages.append(im)
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=100)
    env.claude.rahmen = ([0, 0, 1, 1], [0, 0, 1, 1])   # would be wrong; must not be used
    cid = recognize_pdf(env, buf.getvalue())
    assert env.store.read_json(f"eingang/{cid}.json")["bilder_verfahren"] == ["unterlage", "unterlage"]
    img = shop_image(env, cid, 1)                      # 360x550 px at 100 dpi -> 720x1100 at 200 dpi, +4 % margin
    pad = pdf.BACKDROP_PAD                              # backdrop kept around the comic, then the white margin
    r = round(0.04 * (1100 + 2 * pad))
    assert abs(img.width - (720 + 2 * pad + 2 * r)) <= 8 and abs(img.height - (1100 + 2 * pad + 2 * r)) <= 8
    assert "freigestellt" in env.client.get(f"/review/{cid}").text


def test_erfassung_zeigt_wo_die_hefte_der_station_stehen(env):
    c, cid, unbekannt = env.client, str(uuid.uuid4()), str(uuid.uuid4())
    upload_scan(env.s3, cid)
    d = c.get(f"/review/erfassung?ids={cid},{unbekannt}").json()
    assert d[unbekannt]["status"] == "wartet" and d[cid]["status"] == "neu" and d[cid]["titel"] is None
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/recognize", headers=H)
    d = c.get(f"/review/erfassung?ids={cid}").json()[cid]
    assert d["status"] == "offen" and d["titel"] == "Asterix" and d["ausgabe"] == "12"
    assert d["review_url"] == f"/review/{cid}"
    c.post(f"/review/{cid}", data=review_form())
    assert c.get(f"/review/erfassung?ids={cid}").json()[cid]["status"] == "bestaetigt"
    assert c.get("/review/erfassung?ids=../x").status_code == 400


def test_erfassung_meldet_fehler(env):
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    c.post(f"/api/scans/{cid}/fail", headers=H, json={"grund": "kaputt"})
    assert c.get(f"/review/erfassung?ids={cid}").json()[cid]["status"] == "fehler"


def test_review_blaettert_zwischen_den_offenen_comics(env):
    c = env.client
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for i in ids:
        upload_scan(env.s3, i)
    c.post("/api/scans/claim", headers=H)
    for i in ids:
        c.post(f"/api/scans/{i}/recognize", headers=H)

    def page(i):
        return c.get(f"/review/{i}").text

    # first with no previous, then follow "next" through all three, the last has no next
    start = next(i for i in ids if 'rel="prev"' not in page(i))
    seen, cur = [start], start
    while 'rel="next"' in page(cur):
        cur = re.search(r'href="/review/([0-9a-f-]{36})" rel="next"', page(cur)).group(1)
        seen.append(cur)
    assert sorted(seen) == sorted(ids) and len(set(seen)) == 3
    assert f"Comic <b>2</b> von 3" in page(seen[1])
    assert 'rel="prev"' in page(seen[2]) and 'rel="next"' not in page(seen[2])
    # a confirmed comic is out of the sequence: no arrows there, and the others skip it
    c.post(f"/review/{seen[1]}", data=review_form())
    assert 'class="blaettern' not in page(seen[1])
    assert f'href="/review/{seen[1]}"' not in page(seen[0]) and "von 2" in page(seen[0])


def _recognize_with_catalog(env, catalog):
    env.client.app.dependency_overrides[app_module.get_katalog] = lambda: catalog
    c, cid = env.client, str(uuid.uuid4())
    upload_scan(env.s3, cid)
    c.post("/api/scans/claim", headers=H)
    r = c.post(f"/api/scans/{cid}/recognize", headers=H)
    assert r.status_code == 200, r.text
    return cid, env.store.read_json(f"eingang/{cid}.json")


def test_catalog_hit_prefills_price_and_skips_web_search(env):
    env.claude.messages.create = lambda **kw: pytest.fail("web search called")
    cid, side = _recognize_with_catalog(env, fake(e("ASTERIX", 1, 40, z1=8, seite=123)))
    assert side["preis_vorschlag"]["quelle"] == "katalog" and side["preis_vorschlag"]["basis_z1"] == 8.0
    assert side["preis_suche"] is None
    page = env.client.get(f"/review/{cid}").text
    assert 'value="8.00"' in page and "S. 123" in page
    assert "keine passenden Angebote" not in page


def test_all_catalog_hits_are_offered_as_a_choice(env):
    cid, _ = _recognize_with_catalog(env, fake(e("ASTERIX", 1, 40, z1=8, seite=123),
                                               e("ASTERIX", 12, 12, z1=30, seite=124, titel="VC")))
    page = env.client.get(f"/review/{cid}").text
    assert page.count('name="treffer"') == 2
    assert 'data-z1="8.00"' in page and 'data-z1="30.00"' in page and "S. 124" in page


def test_catalog_page_with_the_places_of_the_hits(env):
    cid, side = _recognize_with_catalog(env, fake(e("ASTERIX", 1, 40, z1=8, seite=123),
                                                  e("ASTERIX", 12, 12, z1=30, z2=9, seite=124, titel="VC")))
    assert side["preis_vorschlag"]["alternativen"][0]["fundstelle"] == {
        "ausgabe": 2027, "seite": 124, "serie": "ASTERIX", "nr_text": "12", "titel": "VC", "preise": [30.0, 9.0]}
    url = f"/review/{cid}/katalog/1"
    assert url not in env.client.get(f"/review/{cid}").text   # page picture not stored: no button
    assert env.client.get(url).status_code == 404
    out = io.BytesIO()
    Image.new("RGB", (2140, 3000), "white").save(out, "JPEG")
    env.store.put_bytes("katalog/2027/s124.jpg", out.getvalue(), "image/jpeg")
    env.store.write_json("katalog/2027/s124.json", {"ASTERIX|12|VC|30.00|9.00": [540, 1776, 570]})
    page = env.client.get(f"/review/{cid}").text
    assert f"/review/{cid}/katalog/0" not in page
    assert 'data-seite="124" data-ort="[540, 1776, 570]"' in page.split(url)[1].split(">")[0]
    env.store.write_json("katalog/2027/s124.json", {})   # place not known: the page without a mark
    assert 'data-ort="null"' in env.client.get(f"/review/{cid}").text
    r = env.client.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and "private" in r.headers["cache-control"]
    assert r.content == out.getvalue()   # the whole page
    assert env.client.get(f"/review/{cid}/katalog/7").status_code == 404
    settings = Settings(s3_bucket=BUCKET, helper_token=TOKEN, review_password="geheim")
    env.client.app.dependency_overrides[app_module.get_settings] = lambda: settings
    assert env.client.get(url).status_code == 401   # the catalog is only for the review


def test_ebay_details_and_storage_position_are_part_of_angaben(env):
    page = env.client.get(f"/review/{erkannt(env)}").text
    assert "<h2>eBay</h2>" not in page and "<h2>Lagerposition</h2>" not in page
    angaben = page.split("<h2>Angaben</h2>")[1].split("<h2>")[0]
    for name in ("herkunft", "charaktere", "zeichner_autor", "genres", "superheldenteams", "ursprungsland", "lagerposition"):
        assert f'name="{name}"' in angaben


def test_a_draft_older_than_the_recognition_is_dropped(env):
    cid = erkannt(env)
    assert f'const ERKANNT = Date.parse("{side_of(env, cid)["erkannt_am"]}")' in env.client.get(f"/review/{cid}").text


def test_no_web_search_when_automatic_off_and_no_hit(env):
    env.cfg["marktpreis"]["automatisch"] = False
    env.claude.messages.create = lambda **kw: pytest.fail("web search called")
    cid, side = _recognize_with_catalog(env, fake())
    assert side["preis_vorschlag"] == {"basis_z1": 4.66, "quelle": "coverpreis"} and side["preis_suche"] is None
    page = env.client.get(f"/review/{cid}").text
    assert "keine passenden Angebote" not in page and "neu suchen" not in page
    assert env.client.post(f"/review/{cid}/preis-suchen").status_code in (404, 405)


def test_web_search_runs_without_catalog_hit_when_automatic_is_on(env):
    from .test_marktpreis import BL, ZV  # test_marktpreis imports this module
    env.claude.offers = [(4.0, BL), (6.0, ZV)]
    _, side = _recognize_with_catalog(env, fake())
    assert side["preis_vorschlag"]["quelle"] == "booklooker" and side["preis_suche"]


def test_catalog_error_keeps_recognition(env):            # Review Focus 4
    import psycopg
    cid, side = _recognize_with_catalog(env, fake(error=psycopg.OperationalError("connection refused")))
    assert env.store.get_tags(f"eingang/{cid}.pdf")["status"] == "offen"
    assert side["preis_vorschlag"] is None or side["preis_vorschlag"]["quelle"] != "katalog"


def test_the_catalogs_own_prices_for_conditions_2_and_3_do_not_count(env):
    cid, _ = _recognize_with_catalog(env, fake(e("ASTERIX", 1, 40, z1=18, z2=6, z3=3, seite=123)))
    env.client.post(f"/review/{cid}", data=review_form(basis_z1="18,00", zustand="2"))
    assert env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["preis"]["final"] == 13.5  # 18 x 75 %


ERST_SATZ = "Bei dem Angebot handelt es sich um eine Erstauflage."


def _asterix_with_first_edition(env):
    cid, _ = _recognize_with_catalog(env, fake(e("ASTERIX", 1, 40, z1=8), e("ASTERIX", 12, z1=35, titel="1. Aufl., 3,80 DM")))
    return cid


def test_a_first_edition_is_marked_in_the_form(env):
    page = env.client.get(f"/review/{_asterix_with_first_edition(env)}").text
    assert page.count('class="stufe erst"') == 1 and "erstausgabe" not in page
    assert page.index('data-z1="8.00"') < page.index('class="stufe erst"') < page.index('data-z1="35.00"')
    box = page.split('name="erstauflage"')[1].split("</label>")[0]
    assert ERST_SATZ in box and "checked" not in box.split(">")[0]   # never ticked by itself


@pytest.mark.parametrize("others", [(), (e("ASTERIX", 12, z1=60, titel="VC"),)])
def test_a_first_edition_as_cheapest_hit_leaves_the_price_empty(env, others):
    cid, _ = _recognize_with_catalog(env, fake(e("ASTERIX", 12, z1=35, titel="1. Aufl."), *others))
    page = env.client.get(f"/review/{cid}").text
    assert 'value=""' in page.split('id="basis"')[1].split(">")[0]
    assert "nur anklicken, wenn" in page


def test_the_checkbox_makes_it_a_first_edition_with_its_own_article(env):
    c = env.client
    cid = _asterix_with_first_edition(env)
    c.post(f"/review/{cid}", data=review_form(basis_z1="35.00", erstauflage="1"))
    assert env.store.read_json(f"eingang/{cid}.json")["entscheidung"]["erstauflage"] is True
    assert " checked" in c.get(f"/review/{cid}").text.split('name="erstauflage"')[1].split(">")[0]
    c.post(f"/api/scans/{cid}/shopify", headers=H)
    first = env.shop.products["asterix-12-ehapa-erstauflage-z2"]["input"]
    assert first["title"].endswith(" – Erstauflage") and first["descriptionHtml"].startswith(f"<p>{ERST_SATZ}</p>")

    normal = _asterix_with_first_edition(env)   # the price of a first edition alone changes nothing
    c.post(f"/review/{normal}", data=review_form(basis_z1="35.00", treffer="1"))
    c.post(f"/api/scans/{normal}/shopify", headers=H)
    product = env.shop.products["asterix-12-ehapa-z2"]["input"]
    assert "rstauflage" not in product["title"] + product["descriptionHtml"] and len(env.shop.products) == 2


def test_condition_tiles_show_their_percentage(env):
    page = env.client.get(f"/review/{_asterix_with_first_edition(env)}").text
    assert re.findall(r'class="prozent">([^<]+)<', page) == ["150 %", "100 %", "75 %", "50 %", "1 €"]


# --- eBay details in recognition and review (ADR-0010, ADR-0012) ---------------------------------
def erkannt(env):
    cid = str(uuid.uuid4())
    upload_scan(env.s3, cid)
    env.client.post("/api/scans/claim", headers=H)
    assert env.client.post(f"/api/scans/{cid}/recognize", headers=H).status_code == 200
    return cid


def side_of(env, cid):
    return env.store.read_json(f"eingang/{cid}.json")


UNSICHER = "Nicht sicher erkannt, Vorgabe Deutsch"


def test_ebay_angaben_kommen_in_den_vorschlag_und_ins_formular(env):
    cid = erkannt(env)
    assert side_of(env, cid)["vorschlag"]["ebay"] == {
        "herkunft": "frankobelgisch", "herkunft_unsicher": False, "charaktere": ["Asterix", "Obelix"],
        "zeichner_autor": ["Albert Uderzo", "René Goscinny"], "genres": ["Humor/Satire"],   # "Römer" is no eBay genre
        "superheldenteams": [], "ursprungsland": "Deutschland"}
    page = env.client.get(f"/review/{cid}").text
    assert '<option value="frankobelgisch" selected>' in page and UNSICHER not in page
    assert 'value="Albert Uderzo, René Goscinny"' in page and 'value="Deutschland"' in page


def test_unsichere_herkunft_wird_deutsch_mit_hinweis(env):
    env.claude.ebay["herkunft"] = "unklar"
    cid = erkannt(env)
    e = side_of(env, cid)["vorschlag"]["ebay"]
    assert (e["herkunft"], e["herkunft_unsicher"]) == ("deutsch", True)
    page = env.client.get(f"/review/{cid}").text
    assert '<option value="deutsch" selected>' in page and UNSICHER in page


def test_alter_vorschlag_ohne_ebay_oeffnet_mit_vorgabe(env):
    cid = erkannt(env)
    side = side_of(env, cid)
    del side["vorschlag"]["ebay"]
    env.store.write_json(f"eingang/{cid}.json", side)
    page = env.client.get(f"/review/{cid}").text
    assert '<option value="deutsch" selected>' in page and UNSICHER in page and 'value="Deutschland"' in page


def test_review_speichert_ebay_angaben(env):
    cid = erkannt(env)
    r = env.client.post(f"/review/{cid}", follow_redirects=False, data=review_form(
        herkunft="disney", charaktere="Donald Duck", zeichner_autor="Carl Barks, Don Rosa , ", genres="",
        superheldenteams="", ursprungsland=" Italien "))
    assert r.headers["location"] == "/review/?fertig=1"
    assert side_of(env, cid)["entscheidung"]["ebay"] == {
        "herkunft": "disney", "charaktere": ["Donald Duck"], "zeichner_autor": ["Carl Barks", "Don Rosa"], "genres": [],
        "superheldenteams": [], "ursprungsland": "Italien"}


def test_review_ohne_herkunft_ist_deutsch_und_unbekannte_wird_abgelehnt(env):
    cid = erkannt(env)
    r = env.client.post(f"/review/{cid}", data=review_form(herkunft="marsianisch"), follow_redirects=False)
    assert "Herkunft" in unquote_plus(r.headers["location"]) and "entscheidung" not in side_of(env, cid)
    env.client.post(f"/review/{cid}", data=review_form(herkunft=""), follow_redirects=False)
    assert side_of(env, cid)["entscheidung"]["ebay"]["herkunft"] == "deutsch"


def test_fremdsprachiges_heft_bekommt_kein_ursprungsland(env):
    cid = erkannt(env)
    side = side_of(env, cid)
    side["vorschlag"]["sprache"] = "en"
    del side["vorschlag"]["ebay"]
    env.store.write_json(f"eingang/{cid}.json", side)
    assert 'value="Deutschland"' not in env.client.get(f"/review/{cid}").text


# --- price multiplier (ADR-0011) ----------------------------------------------
KATALOG_FORM = dict(basis_z1="18,00")


@pytest.mark.parametrize("eingabe,final,gespeichert", [
    (None, 13.5, 1.0), ("", 13.5, 1.0), ("1,5", 20.5, 1.5), ("1.5", 20.5, 1.5), ("10", 134.99, 10.0)])
def test_multiplikator_im_review(env, eingabe, final, gespeichert):
    cid = erkannt(env)
    felder = {} if eingabe is None else {"preis_multiplikator": eingabe}
    env.client.post(f"/review/{cid}", data=review_form(**KATALOG_FORM, **felder), follow_redirects=False)
    preis = side_of(env, cid)["entscheidung"]["preis"]
    assert (preis["final"], preis["multiplikator"]) == (final, gespeichert)


@pytest.mark.parametrize("eingabe", ["abc", "0", "-1", "11", "nan"])
def test_unbrauchbarer_multiplikator_wird_abgelehnt(env, eingabe):
    cid = erkannt(env)
    r = env.client.post(f"/review/{cid}", data=review_form(**KATALOG_FORM, preis_multiplikator=eingabe),
                        follow_redirects=False)
    assert "Multiplikator" in unquote_plus(r.headers["location"]) and "entscheidung" not in side_of(env, cid)


def test_ueberschriebener_preis_bleibt_trotz_multiplikator(env):
    cid = erkannt(env)
    env.client.post(f"/review/{cid}", follow_redirects=False,
                    data=review_form(**KATALOG_FORM, preis_multiplikator="2", preis_override="7,77"))
    assert side_of(env, cid)["entscheidung"]["preis"]["final"] == 7.77


def test_multiplikator_bleibt_bei_manuellem_preis_im_formular(env):
    cid = erkannt(env)
    env.client.post(f"/review/{cid}", follow_redirects=False,
                    data=review_form(basis_z1="10", zustand="1", preis_multiplikator="1,5"))
    assert side_of(env, cid)["entscheidung"]["preis"]["final"] == 14.99
    assert 'value="1,5"' in env.client.get(f"/review/{cid}").text.split('id="multiplikator"')[1].split(">")[0]


def test_multiplikator_steht_im_formular_und_in_den_metadaten(env):
    cid = erkannt(env)
    feld_im_formular = lambda: env.client.get(f"/review/{cid}").text.split('id="multiplikator"')[1].split(">")[0]  # noqa: E731
    assert 'value=""' in feld_im_formular()   # filled from browser storage
    env.client.post(f"/review/{cid}", data=review_form(**KATALOG_FORM, preis_multiplikator="1,5"), follow_redirects=False)
    assert 'value="1,5"' in feld_im_formular()   # the value this comic was priced with
    side = side_of(env, cid) | {"shopify": {"sku": "x", "product_id": "p/1", "variant_id": "v/1"}}
    assert app_module.final_metadata(cid, side)["preis-multiplikator"] == 1.5
    del side["entscheidung"]["preis"]["multiplikator"]   # confirmed before there was a multiplier
    assert app_module.final_metadata(cid, side)["preis-multiplikator"] == 1.0

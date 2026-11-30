"""Shopify Admin GraphQL: one product per title/issue/publisher, one variant per condition, quantity = copies.

Option "Zustand" only (e.g. "2 – gut"). Not every copy is scanned (ADR-0012): the scan of one sample, with its
count (Anzahl), is one variant with that quantity. Another scan of the same title, issue and condition counts the
quantity up (inventoryAdjustQuantities, idempotent per copy) and keeps the variant's price, pictures and SKU. The
SKU is the running number of the first scan. Sales are handled in Shopify only (ADR-0025).

A condition range ("Sammelposten · Zustand 1–3") is its own variant; the product description then explains it.
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

import httpx2

from . import pricing

log = logging.getLogger("comic_helper.shopify")


class ShopifyError(Exception):
    pass


# Dev Dashboard apps have no permanent token: client id + secret are exchanged for a 24 h token (ADR-0012).
# The helper builds a client per request, so the token is cached per process.
_TOKENS: dict[tuple[str, str], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()
_TOKEN_MARGIN_S = 300


def slugify(text: str, max_len: int = 60) -> str:
    text = text.replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    text = text.replace("Ä", "Ae").replace("Ö", "Oe").replace("Ü", "Ue")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:max_len].strip("-")


def product_handle(titel: str, ausgabe: str, verlag: str) -> str:
    parts = [titel, ausgabe if ausgabe and ausgabe != "-" else "", verlag]
    return slugify(" ".join(p for p in parts if p), 120)


def product_title(titel: str, ausgabe: str, untertitel: str, verlag: str) -> str:
    t = titel
    if ausgabe and ausgabe != "-":
        t += f" {ausgabe}"
    if untertitel:
        t += f" – {untertitel}"
    if verlag:
        t += f" ({verlag})"
    return t


def make_sku(titel: str, ausgabe: str, zustand: int | str, short: str) -> str:
    """zustand: 2 or '1-3' for a lot (pricing.condition_key)."""
    issue = slugify(ausgabe, 15) if ausgabe and ausgabe != "-" else "x"
    return f"{slugify(titel, 30) or 'comic'}-{issue}-z{zustand}-{short}"


LAGERPOSITION_MAX = 60  # characters, also checked in the review form


def merge_lagerposition(current: str | None, new: str) -> str:
    """Copies of one variant may lie in several places: a new position is appended with "; " unless it is in there."""
    current = (current or "").strip()
    if not current or new in [p.strip() for p in current.split(";")]:
        return current or new
    merged = f"{current}; {new}"
    if len(merged) > LAGERPOSITION_MAX:
        raise ShopifyError(f"Lagerposition „{merged}“ wäre länger als {LAGERPOSITION_MAX} Zeichen. Bitte das Heft "
                           "mit „Zurückholen“ öffnen und eine kürzere Position eintragen.")
    return merged


def description_html(proposal: dict, cfg: dict) -> str:
    rows = [
        ("Verlag", proposal.get("verlag")),
        ("Jahr", proposal.get("jahr")),
        ("Sprache", proposal.get("sprache")),
        ("Format", proposal.get("format")),
        ("EAN/ISBN", proposal.get("ean_isbn")),
    ]
    info = "".join(f"<li><strong>{k}:</strong> {html.escape(str(v))}</li>" for k, v in rows if v)
    zust = "".join(
        f"<li><strong>{html.escape(pricing.condition_label(z, cfg))}:</strong> {html.escape(v['hilfe'])}</li>"
        for z, v in sorted(cfg["zustaende"].items())
    )
    return (
        f"<ul>{info}</ul>"
        "<p>Die Bilder zeigen ein Beispielexemplar; Ihr Heft kann davon leicht abweichen.</p>"
        f"<p><strong>Unsere Zustandsstufen</strong></p><ul>{zust}</ul>"
    )


LOT_MARKER = "Sammelposten:</strong>"


def lot_paragraph(zustaende: Sequence[int], cfg: dict) -> str:
    """Explains lots in the product description (ADR-0012), with this lot as example."""
    label = html.escape(pricing.lot_label(zustaende))
    return (
        f"<p><strong>{LOT_MARKER} Von diesem Heft haben wir mehrere Exemplare. "
        f"Bei der Variante „{label}“ erhalten Sie eines davon in "
        f"{html.escape(pricing.lot_range_words(zustaende, cfg))}, nie schlechter. "
        "Die Bilder dieser Variante zeigen ein Beispielexemplar; Ihr Heft kann davon leicht abweichen.</p>"
    )


@dataclass
class VariantResult:
    product_id: str
    variant_id: str
    sku: str  # of the variant: with zusammengefuehrt the SKU of the first scan, not this copy's number
    created: bool
    zusammengefuehrt: bool = False  # counted into an existing variant
    preis_abweichend: str = ""  # the shop's price when this copy's price differs (the shop's price stays)
    inhalt: str = ""  # "" (no text), "gesetzt", "vorhanden" (kept) or "fehler: ..." (ADR-0012)


FIND_VARIANT = """
query($q: String!) {
  productVariants(first: 5, query: $q) { nodes { id sku price inventoryItem { id }
    lagerposition: metafield(namespace: "comic", key: "lagerposition") { value } product { id }
    selectedOptions { name value } } }
}"""

PRODUCT_BY_HANDLE = """
query($handle: String!) {
  productByIdentifier(identifier: {handle: $handle}) {
    id
    descriptionHtml
    metafield(namespace: "comic", key: "inhalt") { value }
    variants(first: 250) { nodes { id sku price inventoryItem { id }
      lagerposition: metafield(namespace: "comic", key: "lagerposition") { value }
      selectedOptions { name value } } }
  }
}"""

PRODUCT_CREATE = """
mutation($product: ProductCreateInput!) {
  productCreate(product: $product) {
    product { id }
    userErrors { field message }
  }
}"""

VARIANTS_CREATE = """
mutation($productId: ID!, $variants: [ProductVariantsBulkInput!]!, $media: [CreateMediaInput!], $strategy: ProductVariantsBulkCreateStrategy) {
  productVariantsBulkCreate(productId: $productId, variants: $variants, media: $media, strategy: $strategy) {
    productVariants { id sku }
    userErrors { field message code }
  }
}"""

# @idempotent is mandatory since API 2026-04: the same key counts only once, so a retry cannot count a copy twice
INVENTORY_ADD = """
mutation($input: InventoryAdjustQuantitiesInput!, $key: String!) {
  inventoryAdjustQuantities(input: $input) @idempotent(key: $key) {
    userErrors { field message code }
  }
}"""

PRODUCT_UPDATE = """
mutation($product: ProductUpdateInput!) {
  productUpdate(product: $product) {
    product { id }
    userErrors { field message }
  }
}"""

METAFIELDS_SET = """
mutation($metafields: [MetafieldsSetInput!]!) {
  metafieldsSet(metafields: $metafields) {
    metafields { id }
    userErrors { field message }
  }
}"""

LAGERPOSITION_DEFINITION = """
query { metafieldDefinitions(first: 1, ownerType: PRODUCTVARIANT, namespace: "comic", key: "lagerposition") {
  nodes { id } } }"""

LAGERPOSITION_CREATE = """
mutation($definition: MetafieldDefinitionInput!) {
  metafieldDefinitionCreate(definition: $definition) {
    createdDefinition { id }
    userErrors { field message code }
  }
}"""

PUBLISH = """
mutation($id: ID!, $input: [PublicationInput!]!) {
  publishablePublish(id: $id, input: $input) { userErrors { field message } }
}"""


class Shopify:
    def __init__(self, domain: str, token: str, api_version: str, location_id: str,
                 publication_ids: list[str] | None = None, transport: httpx2.BaseTransport | None = None,
                 *, client_id: str = "", client_secret: str = ""):
        if not (domain and location_id and (token or (client_id and client_secret))):
            raise ShopifyError("SHOPIFY_SHOP_DOMAIN, SHOPIFY_LOCATION_ID and either SHOPIFY_ADMIN_TOKEN "
                               "or SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET are required")
        self.domain, self.static_token = domain, token
        self.client_id, self.client_secret = client_id, client_secret
        self.location_id = location_id if location_id.startswith("gid://") else f"gid://shopify/Location/{location_id}"
        self.publication_ids = publication_ids or []
        self.http = httpx2.Client(
            base_url=f"https://{domain}/admin/api/{api_version}",
            headers={"Content-Type": "application/json"},
            timeout=60,
            transport=transport,
        )

    def access_token(self, refresh: bool = False) -> str:
        """Static token if configured, otherwise a cached client-credentials token."""
        if self.static_token:
            return self.static_token
        key = (self.domain, self.client_id)
        with _TOKEN_LOCK:
            cached = _TOKENS.get(key)
            if cached and not refresh and cached[1] - _TOKEN_MARGIN_S > time.time():
                return cached[0]
            resp = self.http.post(f"https://{self.domain}/admin/oauth/access_token", headers={"Content-Type": "application/x-www-form-urlencoded"},
                                  data={"grant_type": "client_credentials", "client_id": self.client_id,
                                        "client_secret": self.client_secret})
            if resp.status_code >= 400:
                raise ShopifyError(f"token request failed: HTTP {resp.status_code}")  # body may echo credentials
            body = resp.json()
            _TOKENS[key] = (body["access_token"], time.time() + int(body.get("expires_in", 86399)))
            return _TOKENS[key][0]

    def gql(self, query: str, variables: dict) -> dict:
        payload = {"query": query, "variables": variables}
        resp = self.http.post("/graphql.json", json=payload, headers={"X-Shopify-Access-Token": self.access_token()})
        if resp.status_code == 401 and not self.static_token:  # token revoked or expired early: fetch a new one once
            resp = self.http.post("/graphql.json", json=payload,
                                  headers={"X-Shopify-Access-Token": self.access_token(refresh=True)})
        if resp.status_code >= 400:
            raise ShopifyError(f"HTTP {resp.status_code}: {resp.text[:500]}")
        body = resp.json()
        if body.get("errors"):
            raise ShopifyError(f"GraphQL errors: {body['errors']}")
        return body["data"]

    @staticmethod
    def _check(payload: dict, what: str) -> dict:
        errors = payload.get("userErrors") or []
        if errors:
            raise ShopifyError(f"{what}: {errors}")
        return payload

    def find_variant_by_sku(self, sku: str) -> dict | None:
        nodes = self.gql(FIND_VARIANT, {"q": f"sku:{sku}"})["productVariants"]["nodes"]
        return next((n for n in nodes if n["sku"] == sku), None)

    def ensure_lagerposition_definition(self) -> bool:
        """Creates the variant metafield definition comic.lagerposition (single line text) if it is missing, so
        the field shows up in the Shopify admin. Returns True when it was created."""
        if self.gql(LAGERPOSITION_DEFINITION, {})["metafieldDefinitions"]["nodes"]:
            return False
        self._check(self.gql(LAGERPOSITION_CREATE, {"definition": {
            "name": "Lagerposition", "namespace": "comic", "key": "lagerposition",
            "type": "single_line_text_field", "ownerType": "PRODUCTVARIANT"}})["metafieldDefinitionCreate"],
            "metafieldDefinitionCreate")
        return True

    def set_lagerposition(self, variant_id: str, lagerposition: str) -> None:
        """Mandatory field: a failure raises, so the caller (and n8n) tries again; writing it twice is harmless."""
        self._check(self.gql(METAFIELDS_SET, {"metafields": [{
            "ownerId": variant_id, "namespace": "comic", "key": "lagerposition",
            "type": "single_line_text_field", "value": lagerposition}]})["metafieldsSet"], "metafieldsSet")

    def _add_lagerposition(self, variant: dict, new: str) -> None:
        current = (variant.get("lagerposition") or {}).get("value")
        merged = merge_lagerposition(current, new)
        if merged != current:
            self.set_lagerposition(variant["id"], merged)

    def add_copy(self, *, copy_short_id: str, proposal: dict, zustand: int | Sequence[int], price: float,
                 image_urls: list[str], cfg: dict, anzahl: int = 1, inhalt: str | None = None,
                 sku: str | None = None, lagerposition: str = "", idempotency_key: str | None = None) -> VariantResult:
        """Puts a confirmed scan into the shop: its own variant, or counted into the variant of the same product and
        condition (ADR-0012). Safe to repeat: a variant with this copy's SKU is returned as it is, and a count is
        sent with `idempotency_key` (default: the short id), which Shopify applies only once.
        sku is the shop's running number; without it (copies confirmed before the numbers) the long form with the
        copy's short id is used.
        lagerposition is added to the variant's metafield comic.lagerposition (a different one is appended).
        anzahl is the quantity; a condition range makes a lot variant ("Sammelposten · Zustand 1–3").
        inhalt is written to the product metafield comic.inhalt, only if the product has none yet; a failure
        there never aborts the variant (VariantResult.inhalt tells)."""
        titel, ausgabe, verlag = proposal["titel"], proposal.get("ausgabe", ""), proposal.get("verlag", "")
        zustaende = pricing.condition_range([zustand] if isinstance(zustand, int) else zustand, cfg)
        lot = len(zustaende) > 1  # one condition is a plain variant, however many copies
        zustand_label = pricing.lot_label(zustaende) if lot else pricing.condition_label(zustaende[0], cfg)
        sku = sku or make_sku(titel, ausgabe, pricing.condition_key(zustaende), copy_short_id)
        existing = self.find_variant_by_sku(sku)
        if existing:  # a repeat after this copy created its variant: its quantity is there already
            if lagerposition:
                self._add_lagerposition(existing, lagerposition)
            return VariantResult(existing["product"]["id"], existing["id"], sku, created=False)

        handle = product_handle(titel, ausgabe, verlag)
        product = self.gql(PRODUCT_BY_HANDLE, {"handle": handle})["productByIdentifier"]
        strategy = "DEFAULT"
        has_inhalt = False
        if product is None:
            shop_cfg = cfg.get("shopify", {})
            tags = ["comic", f"comic-key:{handle}"]
            tags += [t for t in (verlag, proposal.get("sprache"), proposal.get("format")) if t]
            created = self._check(self.gql(PRODUCT_CREATE, {"product": {
                "title": product_title(titel, ausgabe, proposal.get("untertitel", ""), verlag),
                "handle": handle,
                "descriptionHtml": description_html(proposal, cfg) + (lot_paragraph(zustaende, cfg) if lot else ""),
                "vendor": verlag if shop_cfg.get("hersteller_aus_verlag", True) else None,
                "productType": shop_cfg.get("produkt_typ", "Comic"),
                "status": shop_cfg.get("produkt_status", "ACTIVE"),
                "tags": tags,
                "productOptions": [{"name": "Zustand", "values": [{"name": zustand_label}]}],
            }})["productCreate"], "productCreate")
            product_id = created["product"]["id"]
            # productCreate adds a placeholder variant with these option values; replace it
            strategy = "REMOVE_STANDALONE_VARIANT"
            if self.publication_ids:
                self._check(self.gql(PUBLISH, {"id": product_id, "input": [
                    {"publicationId": p} for p in self.publication_ids]})["publishablePublish"], "publish")
        else:
            product_id = product["id"]
            variants = product["variants"]["nodes"]
            if any(o["name"] == "Exemplar" for v in variants for o in v["selectedOptions"]):
                raise ShopifyError(f"Das Produkt {handle} hat noch die alte Option „Exemplar“ (ADR-0012): "
                                   "bitte in Shopify löschen, dann neu anlegen")
            has_inhalt = bool(((product.get("metafield") or {}).get("value") or "").strip())
            same = next((v for v in variants if {"name": "Zustand", "value": zustand_label} in v["selectedOptions"]), None)
            if same:
                return self._count_into(product_id, same, anzahl=anzahl, price=price, lagerposition=lagerposition,
                                        key=idempotency_key or copy_short_id, inhalt=inhalt, has_inhalt=has_inhalt)
            desc = product.get("descriptionHtml") or ""
            if lot and LOT_MARKER not in desc:  # first lot of this title: explain lots, keep manual edits
                self._check(self.gql(PRODUCT_UPDATE, {"product": {
                    "id": product_id, "descriptionHtml": desc + lot_paragraph(zustaende, cfg)}})["productUpdate"],
                    "productUpdate")

        alt = f"{titel} {ausgabe} – Beispielexemplar, {zustand_label}"
        media = [{"originalSource": u, "mediaContentType": "IMAGE", "alt": alt} for u in image_urls]
        result = self._check(self.gql(VARIANTS_CREATE, {
            "productId": product_id,
            "strategy": strategy,
            "media": media,
            "variants": [{
                "optionValues": [{"optionName": "Zustand", "name": zustand_label}],
                "price": f"{price:.2f}",
                "inventoryPolicy": "DENY",
                "inventoryItem": {"sku": sku, "tracked": True},
                "inventoryQuantities": [{"locationId": self.location_id, "availableQuantity": anzahl}],
                "mediaSrc": image_urls[:1],
            }],
        })["productVariantsBulkCreate"], "productVariantsBulkCreate")
        variant = result["productVariants"][0]
        if lagerposition:
            self.set_lagerposition(variant["id"], lagerposition)
        return VariantResult(product_id, variant["id"], sku, created=True,
                             inhalt=self.set_inhalt(product_id, inhalt, has_inhalt))

    def _count_into(self, product_id: str, variant: dict, *, anzahl: int, price: float, lagerposition: str, key: str,
                    inhalt: str | None, has_inhalt: bool) -> VariantResult:
        """Counts the copies into an existing variant; its price, pictures and SKU stay."""
        current = (variant.get("lagerposition") or {}).get("value")
        merged = merge_lagerposition(current, lagerposition) if lagerposition else current
        self._check(self.gql(INVENTORY_ADD, {"key": key, "input": {
            "reason": "received", "name": "available", "referenceDocumentUri": f"comic-helper://scan/{key}",
            "changes": [{"delta": anzahl, "inventoryItemId": variant["inventoryItem"]["id"],
                         "locationId": self.location_id, "changeFromQuantity": None}]}})["inventoryAdjustQuantities"],
            "inventoryAdjustQuantities")
        if merged != current:
            self.set_lagerposition(variant["id"], merged)
        shop_price = f"{float(variant['price']):.2f}"
        different = "" if shop_price == f"{price:.2f}" else shop_price
        if different:
            log.info("variant %s keeps its price %s (this copy: %.2f)", variant["sku"], shop_price, price)
        return VariantResult(product_id, variant["id"], variant["sku"], created=False, zusammengefuehrt=True,
                             preis_abweichend=different, inhalt=self.set_inhalt(product_id, inhalt, has_inhalt))

    def set_inhalt(self, product_id: str, text: str | None, has_inhalt: bool) -> str:
        """Writes the content text unless the product has one (hand-written texts stay). Never raises."""
        text = (text or "").strip()
        if not text:
            return ""
        if has_inhalt:
            return "vorhanden"
        try:
            self._check(self.gql(METAFIELDS_SET, {"metafields": [{
                "ownerId": product_id, "namespace": "comic", "key": "inhalt",
                "type": "multi_line_text_field", "value": text}]})["metafieldsSet"], "metafieldsSet")
        except (ShopifyError, httpx2.HTTPError) as e:
            log.warning("content text for %s not saved: %s", product_id, e)
            return f"fehler: {e}"[:300]
        return "gesetzt"

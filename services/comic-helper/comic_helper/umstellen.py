"""One-off helper: bring products made before 2026-12-23 to the model of ADR-0012: draft with the eBay tag and the
ebay.* metafields, the condition in the handle, eBay's condition names. Variant, SKU, price and stock stay.

Run inside the comic-helper container (credentials are there). The details come as YAML on stdin, one entry per SKU in
the form of the review's decision. Without --schreiben nothing is changed. A second run continues after an abort.
With --schreiben the state before is printed as a line "SICHERUNG {json}": keep the output, it is the way back.

  kubectl -n comics exec -i deploy/comic-helper -- python -m comic_helper.umstellen < angaben.yaml
  kubectl -n comics exec -i deploy/comic-helper -- python -m comic_helper.umstellen --nur SKU --schreiben < angaben.yaml
"""

from __future__ import annotations

import argparse
import json
import re
import sys

import yaml

from . import pricing
from .config import load_pricing
from .shopify import Shopify, ShopifyError, artikel_felder, artikel_handle, product_handle

PRODUCT = """
query($q: String!) {
  productVariants(first: 5, query: $q) { nodes { sku product {
    id title handle status tags descriptionHtml
    options { id name optionValues { id name } }
    metafields(first: 50) { nodes { namespace key type value } }
    variants(first: 2) { nodes { id sku price inventoryQuantity } } } } }
}"""

PRODUCT_UPDATE = """
mutation($product: ProductUpdateInput!) {
  productUpdate(product: $product) { product { id } userErrors { field message } }
}"""

OPTION_UPDATE = """
mutation($productId: ID!, $option: OptionUpdateInput!, $values: [OptionValueUpdateInput!]) {
  productOptionUpdate(productId: $productId, option: $option, optionValuesToUpdate: $values, variantStrategy: LEAVE_AS_IS) {
    product { id } userErrors { field message code }
  }
}"""


def _lesen(shop: Shopify, sku: str) -> dict:
    nodes = shop.gql(PRODUCT, {"q": f"sku:{sku}"})["productVariants"]["nodes"]
    product = next((n["product"] for n in nodes if n["sku"] == sku), None)
    if product is None:
        raise ShopifyError(f"{sku}: kein Artikel mit dieser SKU")
    return product


def _wert(m: dict):
    return json.loads(m["value"]) if m["type"] == "json" else m["value"]


def schritt(shop: Shopify, sku: str, d: dict, cfg: dict) -> dict:
    """{"produkt": state in the shop, "soll": target, "aenderungen": {field: (old, new)}}; refuses other products."""
    p, tag = _lesen(shop, sku), cfg["ebay"]["tag_neu"]
    if not tag:
        raise ShopifyError("Das Tag für neue Artikel ist leer (EBAY_TAG_NEU)")
    option = p["options"][0]
    value = option["optionValues"][0]
    stufe = re.match(r"([0-4]) – ", value["name"])
    if not (sku.startswith("cmx-") and len(p["variants"]["nodes"]) == len(p["options"]) == len(option["optionValues"]) == 1
            and option["name"] == "Zustand" and stufe):
        raise ShopifyError(f"{sku}: kein einfacher Artikel des Comic Helpers ({p['handle']}), wird nicht angefasst")
    key = f"comic-key:{product_handle(d['titel'], d.get('ausgabe', ''), d.get('verlag', ''))}"
    if key not in p["tags"]:
        raise ShopifyError(f"{sku}: die Angaben gehören zu einem anderen Heft ({key} fehlt bei {p['handle']})")
    z = int(stufe[1])
    felder = artikel_felder(d, [z], cfg)
    soll = {
        "title": felder["title"],
        "handle": artikel_handle(d, [z]),
        "status": "DRAFT",
        "tags": p["tags"] + ([] if tag in p["tags"] else [tag]),
        # only the names of the scale; everything else in the description stays as it is
        "descriptionHtml": re.sub(r"(<strong>\s*)([0-4]) – [^<:]+(?=:)",
                                  lambda m: m[1] + pricing.condition_label(int(m[2]), cfg), p["descriptionHtml"]),
    }
    alt = {(m["namespace"], m["key"]): _wert(m) for m in p["metafields"]["nodes"]}
    aenderungen = {k: (p[k], v) for k, v in soll.items() if p[k] != v}
    for m in felder["metafields"]:
        if alt.get(("ebay", m["key"])) != _wert(m):
            aenderungen[f"ebay.{m['key']}"] = (alt.get(("ebay", m["key"])), _wert(m))
    if value["name"] != pricing.condition_label(z, cfg):
        aenderungen["Zustand"] = (value["name"], pricing.condition_label(z, cfg))
    return {"sku": sku, "produkt": p, "soll": dict(soll, metafields=felder["metafields"]), "aenderungen": aenderungen}


def schreiben(shop: Shopify, s: dict, d: dict, cfg: dict) -> None:
    """Applies a step and reads it back; raises if anything is missing or the variant changed."""
    p, geaendert = s["produkt"], s["aenderungen"]
    if set(geaendert) - {"Zustand"}:
        shop._check(shop.gql(PRODUCT_UPDATE, {"product": {"id": p["id"], **s["soll"], "redirectNewHandle": True}})
                    ["productUpdate"], "productUpdate")
    if "Zustand" in geaendert:
        option = p["options"][0]
        shop._check(shop.gql(OPTION_UPDATE, {
            "productId": p["id"], "option": {"id": option["id"]},
            "values": [{"id": option["optionValues"][0]["id"], "name": geaendert["Zustand"][1]}]})
            ["productOptionUpdate"], "productOptionUpdate")
    nachher = schritt(shop, s["sku"], d, cfg)
    if nachher["aenderungen"]:
        raise ShopifyError(f"{s['sku']}: nach dem Schreiben weichen noch ab: {nachher['aenderungen']}")
    if nachher["produkt"]["variants"] != p["variants"]:
        raise ShopifyError(f"{s['sku']}: Variante hat sich verändert: {p['variants']} -> {nachher['produkt']['variants']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--nur", metavar="SKU", action="append", help="nur dieser Artikel (mehrfach möglich)")
    ap.add_argument("--schreiben", action="store_true", help="wirklich nach Shopify schreiben (sonst Vorschau)")
    args = ap.parse_args(argv)
    from .app import get_shopify
    shop, cfg = get_shopify(), load_pricing()
    daten = yaml.safe_load(sys.stdin.read())
    if unbekannt := set(args.nur or []) - set(daten):
        ap.error(f"keine Angaben für {', '.join(sorted(unbekannt))}")
    schritte = [schritt(shop, sku, d, cfg) for sku, d in daten.items() if not args.nur or sku in args.nur]
    for s in schritte:
        print(f"\n== {s['sku']} {s['produkt']['title']}" + ("" if s["aenderungen"] else ": schon fertig"))
        for feld, (alt, neu) in s["aenderungen"].items():
            print(f"  {feld}: " + ("Zustandsnamen in der Liste" if feld == "descriptionHtml" else f"{alt} -> {neu}"))
        if args.schreiben and s["aenderungen"]:
            print("SICHERUNG " + json.dumps(s["produkt"], ensure_ascii=False), flush=True)
            schreiben(shop, s, daten[s["sku"]], cfg)
            print("  geschrieben und zurückgelesen", flush=True)
    if not args.schreiben:
        print("\nVorschau: nichts geändert. Mit --schreiben wirklich ändern.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

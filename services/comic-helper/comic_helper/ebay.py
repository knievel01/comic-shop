"""eBay data of a confirmed comic as Shopify product metafields ebay.* (ADR-0012).

All mappings (condition, category, item specifics, lengths) are business values in config/pricing.yaml. The format
is the one of the products already imported from eBay: item_specifics is JSON {name: [values]}. Unknown details are
left out, never guessed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

CATEGORY_US = "259104"  # the only category with Epoche and Superheldenteam; it says Titel instead of Albumtitel


def kuerzen(text: str, max_zeichen: int) -> str:
    """At most max_zeichen characters, cut between words if possible."""
    text = " ".join(text.split())
    if len(text) <= max_zeichen:
        return text
    head = text[:max_zeichen + 1]
    return (head.rsplit(" ", 1)[0] if " " in head else text[:max_zeichen]).rstrip(" –-,;(")


def _herkunft(d: dict, cfg: dict) -> dict:
    key = (d.get("ebay") or {}).get("herkunft")
    if key not in cfg["ebay"]["herkunft"]:
        raise ValueError(f"eBay-Herkunft fehlt oder ist unbekannt ({key!r})")
    return cfg["ebay"]["herkunft"][key]


def vorschlag(angaben: dict, sprache: str, cfg: dict) -> dict:
    """Form values from what the recognition says ({} for older proposals). An unclear origin becomes the default."""
    c, herkunft = cfg["ebay"], angaben.get("herkunft")
    sicher = herkunft in c["herkunft"]
    return {
        "herkunft": herkunft if sicher else c["herkunft_standard"],
        "herkunft_unsicher": not sicher,
        "charaktere": angaben.get("charaktere") or [],
        "zeichner_autor": angaben.get("zeichner_autor") or [],
        "genres": [g for g in angaben.get("genres") or [] if g in c["genres"]],
        "superheldenteams": angaben.get("superheldenteams") or [],
        "ursprungsland": "Deutschland" if sprache == "de" else "",
    }


def merkmale(d: dict, cfg: dict) -> dict[str, list[str]]:
    """Item specifics from the reviewer's decision; empty ones are left out."""
    c, e, herkunft = cfg["ebay"], d["ebay"], _herkunft(d, cfg)
    us = herkunft["kategorie"] == CATEGORY_US
    jahr = d.get("jahr")
    values = {
        "Produktart": "Comic",
        "Serie": d.get("titel"),
        "Titel" if us else "Albumtitel": d.get("untertitel"),
        "Verlag": d.get("verlag"),
        "Zeichner/Autor": e.get("zeichner_autor"),
        "Charakter": e.get("charaktere"),
        "Superheldenteam": e.get("superheldenteams") if us else None,
        "Genre": e.get("genres"),
        "Erscheinungsjahr": str(jahr) if jahr else None,
        "Epoche": next(x["name"] for x in c["epochen"] if int(jahr) <= x["bis"]) if us and jahr else None,
        "Format": c["formate"].get((d.get("format") or "").lower()),
        "Sprache": c["sprachen"].get((d.get("sprache") or "").lower()),
        "Ursprungsland": e.get("ursprungsland"),
        "Verkaufseinheit": "Einzelne Einheit",
        **herkunft["merkmale"],
    }
    lists = {name: [v] if isinstance(v, str) else v or [] for name, v in values.items()}
    out = {name: [kuerzen(v, c["max_zeichen"]["merkmal"]) for v in vs if v.strip()] for name, vs in lists.items()}
    return {name: vs for name, vs in out.items() if vs}


def metafelder(d: dict, zustaende: Sequence[int], cfg: dict) -> list[dict]:
    """The ebay.* metafields for productCreate/productUpdate. A condition range counts as its worst condition.
    Raises ValueError without a valid origin: it decides the category."""
    c, kategorie = cfg["ebay"], _herkunft(d, cfg)["kategorie"]
    stufe = cfg["zustaende"][max(zustaende)]
    text = "single_line_text_field"
    fields = [
        ("category_id", text, kategorie),
        ("category_name", text, c["kategorien"][kategorie]),
        ("item_specifics", "json", json.dumps(merkmale(d, cfg), ensure_ascii=False)),
        ("condition_id", "number_integer", str(stufe["ebay"]["id"])),
        ("condition_name", text, stufe["ebay"]["name"]),
        ("condition_description", "multi_line_text_field", kuerzen(stufe["hilfe"], c["max_zeichen"]["zustandstext"])),
    ]
    return [{"namespace": "ebay", "key": k, "type": t, "value": v} for k, t, v in fields]

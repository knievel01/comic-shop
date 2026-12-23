"""Passage of the printed price catalog as a picture for the review popup (ADR-0011).

Private bucket, only served by the review behind its login: per printed page the scan `katalog/<ausgabe>/s<seite>.jpg`
and `....json` with the place of every entry on it, both from scripts/katalog/seiten_hochladen.py.
"""

from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageDraw

COLUMN = 640     # pixels a catalog column reaches to the left of its last price (scans have 300 dpi)
MARKER = (255, 236, 110)


def schluessel(ausgabe: int, seite: int) -> str:
    return f"katalog/{int(ausgabe)}/s{int(seite):03d}.jpg"


def kennung(serie: str, nr_text: str | None, titel: str | None, preise: list[float]) -> str:
    """Names an entry on its page; the database has no line numbers."""
    return "|".join([serie, nr_text or "", titel or "", *(f"{p:.2f}" for p in preise)])


def passage(seite: bytes, orte: dict[str, list[int]], stelle: dict) -> bytes:
    """JPEG of the catalog column around the entry, its line marked; the whole page if its place is not known."""
    ort = orte.get(kennung(stelle["serie"], stelle["nr_text"], stelle["titel"], stelle["preise"]))
    if ort is None:
        return seite
    y0, x1, y1 = ort   # top, right edge and bottom of its prices
    with Image.open(io.BytesIO(seite)) as im:
        crop = (max(x1 - COLUMN - 40, 0), max(y0 - 420, 0), min(x1 + 40, im.width), min(y1 + 260, im.height))
        part = im.convert("RGB").crop(crop)
    marker = Image.new("RGB", part.size, "white")
    ImageDraw.Draw(marker).rectangle((part.width - COLUMN + 40, y0 - 8 - crop[1], part.width - 20, y1 + 8 - crop[1]),
                                     fill=MARKER)
    out = io.BytesIO()
    ImageChops.multiply(part, marker).save(out, "JPEG", quality=85)
    return out.getvalue()

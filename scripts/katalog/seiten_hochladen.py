#!/usr/bin/env python3
"""Store the catalog pages for the picture popup of the review (ADR-0011, comic_helper/katalogbild.py).

Puts the six crops of extrahieren.py back together to one page and uploads it to the private scan bucket as
katalog/<ausgabe>/s124.jpg, with the place of every entry on it as s124.json. Can be repeated at will.

    python scripts/katalog/seiten_hochladen.py --arbeit ".../auswertung-2027" --bucket comics-sandbox-...
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "comic-helper"))

from comic_helper.katalogbild import kennung, schluessel  # noqa: E402

PRICE = re.compile(r"\d[\d.]*,\d{2}")
NUR_PREISE = re.compile(rf"[\s.]*{PRICE.pattern}(?:\s+{PRICE.pattern})*\s*")
SAME_LINE = 14  # the price columns of one printed line differ by a few pixels (skewed scans)


def _spalten(boxen: list[tuple[int, int]]) -> list[int]:
    """Right edges of all price columns but the last: the text of the next column leaves a wide gap without prices.
    Two prices must agree on a place, a single one may stand anywhere in the text."""
    belegt = Counter(x for x0, x1 in boxen for x in range(x0, x1))
    xs = sorted(x for x, n in belegt.items() if n > 1)
    luecken = sorted(((b - a, a) for a, b in zip(xs, xs[1:]) if b - a > 150), reverse=True)[:2]
    return sorted(a for _, a in luecken)


def _preiszeilen(ocr: str) -> list[tuple[list[str], list[int]]]:
    """Printed price lines in reading order: their prices and [top, right edge, bottom]."""
    funde, reine = [], []
    for line in ocr.splitlines():
        if "\t" not in line:
            continue
        box, text = line.split("\t", 1)
        x0, y0, x1, y1 = map(int, box.split())
        if preise := [p.replace(".", "") for p in PRICE.findall(text)]:
            funde.append((y0, x0, x1, y1, preise))
            if NUR_PREISE.fullmatch(text):
                reine.append((x0, x1))
    spalten = _spalten(reine)
    zeilen: list[tuple[int, int, list]] = []
    for spalte, y0, *rest in sorted((sum(f[2] > s + 20 for s in spalten), *f) for f in funde):
        if not zeilen or zeilen[-1][0] != spalte or y0 - zeilen[-1][1] > SAME_LINE:
            zeilen.append((spalte, y0, []))
        zeilen[-1][2].append(rest)
    return [([p for t in sorted(teile) for p in t[3]], [y0, max(t[1] for t in teile), max(t[2] for t in teile)])
            for _, y0, teile in zeilen]


def orte(eintraege: list[dict], ocr: str) -> dict[str, list[int]]:
    """Place of each entry (rows of eintraege.csv, in printed order). The same prices repeat on a page, so entries and
    price lines are aligned in order (longest common sequence, weighted by the number of equal prices)."""
    zeilen = _preiszeilen(ocr)
    preise = [[float(e[z]) for z in ("z1", "z2", "z3") if e[z]] for e in eintraege]
    gleich = [[sum(f"{p:.2f}".replace(".", ",") in z for p in ps) for z, _ in zeilen] for ps in preise]
    n, m = len(eintraege), len(zeilen)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    for i in reversed(range(n)):
        for j in reversed(range(m)):
            # squared: one full match beats several lines that share a single price
            best[i][j] = max(best[i + 1][j], best[i][j + 1], gleich[i][j] ** 2 and gleich[i][j] ** 2 + best[i + 1][j + 1])
    out, i, j = {}, 0, 0
    while i < n and j < m:
        if gleich[i][j] and best[i][j] == gleich[i][j] ** 2 + best[i + 1][j + 1]:
            e = eintraege[i]
            out.setdefault(kennung(e["serie"], e["nr_text"], e["titel"], preise[i]), zeilen[j][1])
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return out


def seite(ordner: Path) -> bytes:
    """Crops 1-6 are column 1 top, column 1 bottom, column 2 top, ... (extrahieren.column_boxes)."""
    teile = [Image.open(ordner / f"{i}.jpg") for i in range(1, 7)]
    bild = Image.new("RGB", (sum(t.width for t in teile[::2]), teile[0].height + teile[1].height), "white")
    x = 0
    for oben, unten in zip(teile[::2], teile[1::2]):
        bild.paste(oben, (x, 0))
        bild.paste(unten, (x, oben.height))
        x += oben.width
    out = io.BytesIO()
    bild.save(out, "JPEG", quality=60)
    return out.getvalue()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--arbeit", type=Path, required=True)
    p.add_argument("--bucket", required=True)
    p.add_argument("--ausgabe", type=int, default=2027)
    a = p.parse_args()
    s3 = boto3.client("s3")
    eintraege = defaultdict(list)
    with open(a.arbeit / "eintraege.csv", encoding="utf-8") as f:
        for e in csv.DictReader(f):
            if e["z1"]:
                eintraege[int(e["seite"])].append(e)
    ordner = sorted(d.parent for d in a.arbeit.glob("s[0-9][0-9][0-9]/6.jpg"))

    def hoch(d: Path) -> int:
        nr = int(d.name[1:])
        key, bild = schluessel(a.ausgabe, nr), seite(d)
        platz = orte(eintraege[nr], (d / "ocr.txt").read_text(encoding="utf-8"))
        # the places first: the review offers the picture as soon as the .jpg exists
        s3.put_object(Bucket=a.bucket, Key=key.replace(".jpg", ".json"), Body=json.dumps(platz, ensure_ascii=False).encode(),
                      ContentType="application/json")
        s3.put_object(Bucket=a.bucket, Key=key, Body=bild, ContentType="image/jpeg")
        return len(bild)

    with ThreadPoolExecutor(8) as pool:
        groessen = list(pool.map(hoch, ordner))
    print(f"{len(groessen)} Seiten, {sum(groessen) / 1e6:.0f} MB nach s3://{a.bucket}/katalog/{a.ausgabe}/")


if __name__ == "__main__":
    main()

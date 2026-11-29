#!/usr/bin/env python3
"""One-off extraction of the printed comic price catalog 2027 (plan docs/plaene/2026-11-29-preiskatalog-lokal.md).

Runs on the Mac (Apple Vision needs macOS). All data stays in scripts/katalog/arbeit/ (git-ignored, never commit).

    python scripts/katalog/extrahieren.py bilder --pdf-dir "/Users/roman/Documents/Comic Katalog" --seiten 86,90
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ARBEIT = HERE / "arbeit"
PRICE = re.compile(r"\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2}")


def catalog_page(pdf_name: str, pdf_page: int) -> int:
    """Printed page number of a scanned PDF page ("Seite 99-150.pdf", 1) -> 99."""
    start = int(re.search(r"(\d+)-\d+", pdf_name).group(1))
    if start == 1 and pdf_page >= 2:
        return pdf_page + 2  # catalog pages 2-3 were not scanned
    return start + pdf_page - 1


def price_tokens(text: str) -> Counter:
    return Counter(t.replace(".", "") for t in PRICE.findall(text))


Box = tuple[int, int, int, int]


def _gutter_splits(lines: list[Box], width: int) -> list[int]:
    """Gutters are the two widest x ranges no text line covers (full-width lines like footers ignored)."""
    covered = [False] * width
    for x0, _, x1, _ in lines:
        if x1 - x0 <= 0.4 * width:
            for x in range(max(0, x0), min(width, x1)):
                covered[x] = True
    runs, start = [], None
    lo, hi = int(width * 0.2), int(width * 0.8)
    for x in range(lo, hi + 1):
        free = x < hi and not covered[x]
        if free and start is None:
            start = x
        elif not free and start is not None:
            runs.append((x - start, start, x))
            start = None
    best = sorted(runs, reverse=True)[:2]
    if len(best) < 2:
        return [width // 3, 2 * width // 3]  # fallback: thirds
    return sorted((a + b) // 2 for _, a, b in best)


def _row_split(lines: list[Box], height: int) -> int:
    """y of the gap between two text lines that is closest to the middle of the column."""
    gaps, bottom = [], None
    for _, y0, _, y1 in sorted(lines, key=lambda b: b[1]):
        if bottom is not None and y0 > bottom:
            gaps.append((bottom + y0) // 2)
        bottom = y1 if bottom is None else max(bottom, y1)
    return min(gaps, key=lambda y: abs(y - height / 2)) if gaps else height // 2


def column_boxes(lines: list[Box], width: int, height: int) -> list[Box]:
    """Six crops in reading order (column 1 top, column 1 bottom, column 2 top, ...) from Vision line boxes.

    Pixel projections fail on these scans (slight skew, white bands between the price columns), text lines don't.
    """
    edges = [0, *_gutter_splits(lines, width), width]
    boxes = []
    for x0, x1 in zip(edges, edges[1:]):
        split = _row_split([b for b in lines if x0 <= (b[0] + b[2]) / 2 < x1 and b[2] - b[0] <= 0.4 * width], height)
        boxes += [(x0, 0, x1, split), (x0, split, x1, height)]
    return boxes


def parse_ocr(text: str) -> list[Box]:
    """Line boxes from the output of ocr.swift ("x0 y0 x1 y1<TAB>text")."""
    return [tuple(int(v) for v in line.split("\t", 1)[0].split()) for line in text.splitlines() if "\t" in line]


def page_dir(page: int) -> Path:
    return ARBEIT / f"s{page:03d}"


def _pdf_pages(pdf: Path) -> int:
    info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, check=True).stdout
    return int(re.search(r"^Pages:\s+(\d+)", info, re.M).group(1))


def ocr_binary() -> Path:
    binary = ARBEIT / "ocr"
    if not binary.exists():
        ARBEIT.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", str(HERE / "ocr.swift"), "-o", str(binary)], check=True)
    return binary


def cmd_bilder(args) -> None:
    wanted = set(int(s) for s in args.seiten.split(",")) if args.seiten else set(range(args.von, args.bis + 1))
    ocr = ocr_binary()
    for pdf in sorted(Path(args.pdf_dir).glob("Seite *.pdf")):
        for n in range(1, _pdf_pages(pdf) + 1):
            page = catalog_page(pdf.name, n)
            out = page_dir(page)
            if page not in wanted or (out / "6.jpg").exists():
                continue
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run(["pdftoppm", "-r", "300", "-f", str(n), "-l", str(n), "-png", "-singlefile",
                                str(pdf), f"{tmp}/p"], check=True)
                img = Image.open(f"{tmp}/p.png").rotate(-90, expand=True).convert("RGB")  # scans lie on their side
                img.save(f"{tmp}/r.png")
                text = subprocess.run([str(ocr), f"{tmp}/r.png"], capture_output=True, text=True, check=True).stdout
            out.mkdir(parents=True, exist_ok=True)
            (out / "ocr.txt").write_text(text, encoding="utf-8")
            if not price_tokens(text):
                (out / "ohne_preise").touch()
            for i, box in enumerate(column_boxes(parse_ocr(text), *img.size), 1):
                img.crop(box).save(out / f"{i}.jpg", "JPEG", quality=85)
            print(f"S. {page}: {sum(price_tokens(text).values())} Preise")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bilder", help="render, rotate, Apple Vision text, cut pages into 6 JPEGs")
    b.add_argument("--pdf-dir", required=True)
    b.add_argument("--von", type=int, default=86)
    b.add_argument("--bis", type=int, default=768)
    b.add_argument("--seiten", help="comma-separated printed page numbers, overrides --von/--bis")
    b.set_defaults(func=cmd_bilder)
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())

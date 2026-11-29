#!/usr/bin/env python3
"""One-off extraction of the printed comic price catalog 2027 (plan docs/plaene/2026-11-29-preiskatalog-lokal.md).

Runs on the Mac (Apple Vision needs macOS). All data stays in scripts/katalog/arbeit/ (git-ignored, never commit).

    python scripts/katalog/extrahieren.py bilder --pdf-dir "/Users/roman/Documents/Comic Katalog" --seiten 86,90
    ANTHROPIC_API_KEY=... python scripts/katalog/extrahieren.py senden
    ANTHROPIC_API_KEY=... python scripts/katalog/extrahieren.py holen --warten
    python scripts/katalog/extrahieren.py pruefen     # -> arbeit/eintraege.csv, arbeit/pruefliste.csv
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import re
import subprocess
import sys
import tempfile
import time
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


MODEL = "claude-opus-5-5"
BATCH_PAGES = 100           # requests per batch
BATCH_BYTES = 200_000_000   # stay below the 256 MB batch limit
TEXT, INT, NUM = {"type": ["string", "null"]}, {"type": ["integer", "null"]}, {"type": ["number", "null"]}
ROW_FIELDS = {"serie": TEXT, "verlag": TEXT, "format": TEXT, "erschienen": TEXT, "jahrgang": INT,
              "nr_von": INT, "nr_bis": INT, "nr_text": {"type": "string"}, "titel": TEXT,
              "z1": NUM, "z2": NUM, "z3": NUM, "zuschlag": TEXT, "hinweis": TEXT}
SCHEMA = {
    "type": "object",
    "properties": {
        "seite": INT,
        "zeilen": {"type": "array", "items": {"type": "object", "properties": ROW_FIELDS,
                                               "required": ["nr_text"],  # unknown fields are left out: fewer tokens
                                               "additionalProperties": False}},
    },
    "required": ["seite", "zeilen"],
    "additionalProperties": False,
}
PROMPT = """Du liest eine Seite eines gedruckten Comic-Preiskatalogs als 6 Bildausschnitte in dieser Reihenfolge:
Spalte 1 oben, Spalte 1 unten, Spalte 2 oben, Spalte 2 unten, Spalte 3 oben, Spalte 3 unten.
Lies sie in genau dieser Reihenfolge und gib jede Zeile mit einem Preis als Eintrag zurück.

Aufbau:
- Der Haupttitel einer Serie steht in blauer Schrift (neue Titel in brauner Schrift). Darunter folgen die
  Erscheinungszeit (rechts daneben oft der Zeichner) und fett der Verlag mit Ort und Formatkürzel
  (z. B. B, Br, BQ, BrQ, Gb, GbÜ, Kb, P, HC, SC).
- Dann kommen Preiszeilen: Nummer oder Bandtitel, Punktlinie, Preise. Drei Preise sind die Zustände 1, 2, 3;
  steht nur ein Preis da, ist es Zustand 1.
- Steht ein Preis direkt in der Verlagszeile, ist das ein Eintrag ohne Nummer.
- Kästen mit dem Wort "Hinweis" sind Anmerkungen. Verweise mit Pfeil auf andere Serien ohne Preis sind keine Einträge.

Felder je Eintrag:
- serie: Haupttitel wie gedruckt; gilt für alle folgenden Zeilen bis zum nächsten Haupttitel. Zeilen vor dem ersten
  Haupttitel dieser Seite gehören zu einer Serie von der vorigen Seite: dort serie = null, ebenso verlag, format und
  erschienen, sofern sie nicht auf dieser Seite stehen.
- verlag: Verlag mit Ort, ohne Formatkürzel. format: das Formatkürzel. erschienen: Erscheinungszeit wie gedruckt.
- titel: Band- oder Zusatztitel der Zeile, falls vorhanden, sonst null.
- nr_text: Nummer oder Bereich genau wie gedruckt (z. B. "1-12", "(3)", "42/1-42/2", "Sonderheft 2"), sonst "".
- nr_von, nr_bis: nur wenn eindeutig ganze Zahlen: "1-12" ergibt 1 und 12, "(3)" und "3" ergeben 3 und 3. Sonst null.
- jahrgang: bei nach Jahren gegliederten Listen (z. B. "1958: 1-52") das Jahr, sonst null.
- z1, z2, z3: Preise in Euro als Zahl (160,00 wird 160.0). Fehlende Preise null.
- Felder ohne Wert lässt du weg (nur nr_text ist immer da).
- zuschlag: Aufpreise wie "+10,00" mit ihrer Bezeichnung (z. B. "Beilage +10,00"). Eine reine Aufpreiszeile ist ein
  eigener Eintrag mit z1 = null.
- hinweis: der Text eines Hinweis-Kastens beim Eintrag davor, sonst null.
- seite (oben): die gedruckte Seitenzahl im Kreis am Seitenrand, sonst null.

Regeln: Nichts erfinden, nichts schätzen, jede Zahl genau wie gedruckt übernehmen. Ist eine Zeile unleserlich, gib sie
mit hinweis "unleserlich" aus, statt zu raten. Keine Zeile auslassen, keine doppelt ausgeben."""


def build_request(page: int, images: list[bytes]) -> dict:
    """One batch request: the six crops of a page, then the instructions; answer as JSON per SCHEMA."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.standard_b64encode(img).decode()}} for img in images]
    content.append({"type": "text", "text": PROMPT})
    return Request(custom_id=f"s{page:03d}", params=MessageCreateParamsNonStreaming(
        model=MODEL, max_tokens=64000, messages=[{"role": "user", "content": content}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}}))


def _batches() -> list[dict]:
    f = ARBEIT / "batches.json"
    return json.loads(f.read_text()) if f.exists() else []


def _save_batches(batches: list[dict]) -> None:
    (ARBEIT / "batches.json").write_text(json.dumps(batches, indent=1))


def cmd_senden(args) -> None:
    import anthropic

    batches = _batches()
    pending = {p for b in batches if not b.get("geholt") for p in b["seiten"]}
    pages = [int(d.name[1:]) for d in sorted(ARBEIT.glob("s[0-9][0-9][0-9]"))
             if (d / "6.jpg").exists() and not (d / "ohne_preise").exists() and not (d / "claude.json").exists()
             and int(d.name[1:]) not in pending]
    client = anthropic.Anthropic()
    while pages:
        chunk, requests, size = [], [], 0
        while pages and len(chunk) < BATCH_PAGES:
            images = [(page_dir(pages[0]) / f"{i}.jpg").read_bytes() for i in range(1, 7)]
            if chunk and size + sum(map(len, images)) * 4 // 3 > BATCH_BYTES:
                break
            size += sum(map(len, images)) * 4 // 3
            chunk.append(pages.pop(0))
            requests.append(build_request(chunk[-1], images))
        batch = client.messages.batches.create(requests=requests)
        batches.append({"id": batch.id, "seiten": chunk, "geholt": False})
        _save_batches(batches)
        print(f"Batch {batch.id}: {len(chunk)} Seiten ({chunk[0]}-{chunk[-1]}), ca. {size // 1_000_000} MB")


def cmd_holen(args) -> None:
    import anthropic

    client = anthropic.Anthropic()
    batches = _batches()
    for b in batches:
        if b.get("geholt"):
            continue
        while (status := client.messages.batches.retrieve(b["id"]).processing_status) != "ended":
            if not args.warten:
                print(f"Batch {b['id']}: {status}")
                break
            time.sleep(60)
        else:
            failed = []
            for r in client.messages.batches.results(b["id"]):
                if b.get("schiri"):  # third readings of single lines, custom_id sNNN-k
                    try:
                        msg = r.result.message
                        _store_schiri(r.custom_id, json.loads(next(c.text for c in msg.content if c.type == "text")))
                    except (AttributeError, StopIteration, json.JSONDecodeError):
                        failed.append(f"{r.custom_id} ({r.result.type})")
                    continue
                page = int(r.custom_id[1:])
                if r.result.type != "succeeded":
                    failed.append(f"{page} ({r.result.type})")
                    continue
                msg = r.result.message
                text = next((c.text for c in msg.content if c.type == "text"), "")
                try:
                    json.loads(text)
                except json.JSONDecodeError:
                    failed.append(f"{page} (stop_reason {msg.stop_reason}, kein gültiges JSON)")
                    continue
                (page_dir(page) / "claude.json").write_text(text, encoding="utf-8")
                (page_dir(page) / "usage.json").write_text(json.dumps(
                    {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}))
            b["geholt"] = True
            fresh = _batches()  # re-read: batches sent while we waited must not be dropped
            for f in fresh:
                f["geholt"] = f["geholt"] or f["id"] == b["id"]
            _save_batches(fresh)
            print(f"Batch {b['id']}: fertig" + (f", fehlgeschlagen: {', '.join(failed)} (neu: senden)" if failed else ""))


SCHIRI_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["lesbar", "nr_text", "titel", "z1", "z2", "z3", "zuschlag", "serie"],
    "properties": {
        "lesbar": {"type": "boolean"}, "nr_text": {"type": "string"}, "titel": {"type": ["string", "null"]},
        "z1": {"type": ["number", "null"]}, "z2": {"type": ["number", "null"]}, "z3": {"type": ["number", "null"]},
        "zuschlag": {"type": ["string", "null"]}, "serie": {"type": ["string", "null"]},
    },
}
SCHIRI_PROMPT = """Das Bild ist ein Ausschnitt aus dem Allgemeinen Deutschen Comic-Preiskatalog. Lies nur die rot umrahmte Zeile.

- nr_text: die Heftnummer(n) links der Punktlinie genau wie gedruckt (z. B. "1-12", "SC: 1-2", "3: Captain America" -> "3"), sonst "".
- titel: übriger Text links der Punktlinie (z. B. "Captain America", "VC", "Luxus (250 Ex.)"), sonst null.
- z1, z2, z3: die Preise rechts in Euro für Zustand 1, 2 und 3, von links nach rechts. Fehlende Spalten null.
- zuschlag: ein Zuschlag in dieser Zeile wie "+10,00 Beilage", sonst null.
- serie: der nächste farbige Serientitel über der Zeile, wenn er im Bild zu sehen ist, sonst null.
- Beginnt der Eintrag schon in der Zeile darüber (Text umbrochen, Preise erst in der umrahmten Zeile), gehören
  Nummer und Titel aus der Zeile darüber dazu.
- lesbar: false, wenn die Zeile abgeschnitten ist oder die Preise nicht sicher zu lesen sind. Nicht raten."""


def _schiri_prompt(find: dict, rows: list[dict]) -> str:
    if find["art"] != "ohne_ocr":
        return SCHIRI_PROMPT
    r = rows[find["zeile"]]
    line = " ".join(filter(None, [r.get("nr_text"), r.get("titel")])) or "ohne Nummer"
    return SCHIRI_PROMPT.replace("Lies nur die rot umrahmte Zeile.",
                                 f"Im rot umrahmten Bereich steht die Zeile „{line}“. Lies nur diese Zeile.")


def column_edge(x1: int, ocr_text: str) -> int:
    """Right edge of the column a price ending at x1 is in: prices are right-aligned there (Vision may miss the last)."""
    edges = [b[2] for line in _ocr_token_lines(ocr_text) for _, b in line]
    return max((e for e in edges if x1 - 30 <= e <= x1 + 320), default=x1)


def schiri_crop(box: tuple[int, int, int, int], size: tuple[int, int]):
    """Crop around a price run (its column, some lines above for the heading) and the frame of its line in the crop."""
    x0, y0, x1, y1 = box
    crop = (max(x1 - 640, 0), max(y0 - 280, 0), min(x1 + 30, size[0]), min(y1 + 150, size[1]))
    mark = (x1 - 615 - crop[0], y0 - 8 - crop[1], x1 + 12 - crop[0], y1 + 8 - crop[1])
    return crop, mark


def _render(pdf: Path, n: int) -> Image.Image:
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["pdftoppm", "-r", "300", "-f", str(n), "-l", str(n), "-png", "-singlefile", str(pdf), f"{tmp}/p"],
                       check=True)
        return Image.open(f"{tmp}/p.png").rotate(-90, expand=True).convert("RGB")  # scans lie on their side


def cmd_schiri_senden(args) -> None:
    import anthropic
    from PIL import ImageDraw

    where = {catalog_page(pdf.name, n): (pdf, n) for pdf in sorted(Path(args.pdf_dir).glob("Seite *.pdf"))
             for n in range(1, _pdf_pages(pdf) + 1)}
    requests, size, again = [], 0, {}
    if args.nochmal_offen:
        with open(ARBEIT / "schiri-ergebnis.csv", encoding="utf-8") as f:
            for x in csv.DictReader(f):
                if x["ergebnis"] == "offen" and x["art"] in args.nochmal_offen.split(","):
                    again.setdefault(int(x["seite"]), set()).add(int(x["nr"]))
    for d in sorted(ARBEIT.glob("s[0-9][0-9][0-9]")):
        page = int(d.name[1:])
        if not (d / "claude.json").exists() or (args.seiten and page not in args.seiten):
            continue
        old = json.loads((d / "schiri.json").read_text()) if (d / "schiri.json").exists() else []
        rows = json.loads((d / "claude.json").read_text(encoding="utf-8"))["zeilen"]
        ocr = (d / "ocr.txt").read_text(encoding="utf-8")
        if args.nochmal_offen:  # read the open lines again (same numbers, the new answer replaces the old one)
            finds, todo = old, again.get(page, set())
        else:
            if any(f["art"] == "ohne_ocr" for f in old):
                continue  # this page is done
            fresh = [f for f in discrepancies(rows, ocr) if f["box"]]
            # earlier runs kept their numbering (answers refer to it), new kinds of finds are appended
            finds = old + [f for f in fresh if f["art"] == "ohne_ocr"] if old else fresh
            todo = set(range(len(old), len(finds)))
        if not todo:
            continue
        img = _render(*where[page])
        (d / "schiri").mkdir(exist_ok=True)
        for k, f in enumerate(finds):
            if k not in todo:
                continue
            x0, y0, x1, y1 = f["box"]
            crop, mark = schiri_crop((x0, y0, column_edge(x1, ocr), y1), img.size)
            part = img.crop(crop)
            ImageDraw.Draw(part).rectangle(mark, outline=(230, 0, 0), width=4)
            part.save(d / "schiri" / f"{k}.jpg", "JPEG", quality=85)
            data = (d / "schiri" / f"{k}.jpg").read_bytes()
            size += len(data) * 4 // 3
            requests.append({"custom_id": f"s{page:03d}-{k}", "params": dict(
                model=MODEL, max_tokens=4000,
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(data).decode()}},
                    {"type": "text", "text": _schiri_prompt(f, rows)}]}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHIRI_SCHEMA}})})
        (d / "schiri.json").write_text(json.dumps(finds), encoding="utf-8")
        print(f"S. {page}: {len(todo)} Stellen")
    client, sent = anthropic.Anthropic(), []
    while requests:
        chunk, total = [], 0
        while requests and (not chunk or total + len(requests[0]["params"]["messages"][0]["content"][0]["source"]["data"]) < BATCH_BYTES):
            total += len(requests[0]["params"]["messages"][0]["content"][0]["source"]["data"])
            chunk.append(requests.pop(0))
        batch = client.messages.batches.create(requests=chunk)
        sent.append({"id": batch.id, "seiten": [], "geholt": False, "schiri": True})
        print(f"Batch {batch.id}: {len(chunk)} Stellen")
    _save_batches(_batches() + sent)


SUCHE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["zeilen"],
    "properties": {"zeilen": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["k", "gefunden", "nr_text", "titel", "z1", "z2", "z3"],
        "properties": {"k": {"type": "integer"}, "gefunden": {"type": "boolean"}, "nr_text": {"type": "string"},
                       "titel": {"type": ["string", "null"]}, "z1": {"type": ["number", "null"]},
                       "z2": {"type": ["number", "null"]}, "z3": {"type": ["number", "null"]}}}}},
}
SUCHE_PROMPT = """Die Bilder zeigen eine Seite des Allgemeinen Deutschen Comic-Preiskatalogs in sechs Ausschnitten
(Spalte 1 oben, Spalte 1 unten, Spalte 2 oben, Spalte 2 unten, Spalte 3 oben, Spalte 3 unten).
Suche die folgenden Katalogzeilen und lies ihre Preise ab:

{zeilen}

Gib für jede Zeile k zurück: gefunden, nr_text und titel wie gedruckt, z1, z2, z3 (Preise in Euro für Zustand 1, 2, 3
von links nach rechts, fehlende Spalten null). Ist die Zeile nicht zu finden oder nicht sicher zu lesen: gefunden=false.
Nicht raten."""


def merge_search(finds: list[dict], answers: dict, search: dict, ocr_text: str) -> tuple[list[dict], dict]:
    """Use the page-wide search for rows only Claude saw: its reading replaces the area reading, and every price of
    the page's Vision text may back a change (the area was a guess)."""
    tokens = [t for line in _ocr_token_lines(ocr_text) for t, _ in line]
    finds, answers = list(finds), dict(answers)
    for item in search.get("zeilen", []):
        k = item["k"]
        if 0 <= k < len(finds) and finds[k]["art"] == "ohne_ocr":
            answers[k] = {"lesbar": item["gefunden"], "nr_text": item["nr_text"], "titel": item["titel"],
                          "z1": item["z1"], "z2": item["z2"], "z3": item["z3"], "zuschlag": None, "serie": None}
            finds[k] = {**finds[k], "ocr": tokens}
    return finds, answers


def cmd_schiri_suche(args) -> None:
    """Rows only Claude saw that their area reading did not settle: search them on the whole page."""
    import anthropic

    todo = {}
    with open(ARBEIT / "schiri-ergebnis.csv", encoding="utf-8") as f:
        for x in csv.DictReader(f):
            if x["ergebnis"] == "offen" and x["art"] == "ohne_ocr":
                todo.setdefault(int(x["seite"]), []).append(int(x["nr"]))
    requests = []
    for page, ks in sorted(todo.items()):
        d = page_dir(page)
        finds = json.loads((d / "schiri.json").read_text())
        rows = json.loads((d / "claude.json").read_text(encoding="utf-8"))["zeilen"]
        lines = "\n".join(
            f"k={k}: Serie „{rows[finds[k]['zeile']].get('serie') or '?'}“, Nummer „{rows[finds[k]['zeile']].get('nr_text') or ''}“"
            + (f", Titel „{rows[finds[k]['zeile']]['titel']}“" if rows[finds[k]['zeile']].get("titel") else "") for k in ks)
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(
            (d / f"{i}.jpg").read_bytes()).decode()}} for i in range(1, 7)]
        content.append({"type": "text", "text": SUCHE_PROMPT.format(zeilen=lines)})
        requests.append({"custom_id": f"s{page:03d}-suche", "params": dict(
            model=MODEL, max_tokens=16000, messages=[{"role": "user", "content": content}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SUCHE_SCHEMA}})})
    client, sent = anthropic.Anthropic(), []
    for i in range(0, len(requests), BATCH_PAGES):
        batch = client.messages.batches.create(requests=requests[i:i + BATCH_PAGES])
        sent.append({"id": batch.id, "seiten": [], "geholt": False, "schiri": True})
        print(f"Batch {batch.id}: {len(requests[i:i + BATCH_PAGES])} Seiten")
    _save_batches(_batches() + sent)


def _store_schiri(custom_id: str, answer: dict) -> None:
    page, k = custom_id[1:].split("-")
    if k == "suche":
        (page_dir(int(page)) / "suche-antwort.json").write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
        return
    f = page_dir(int(page)) / "schiri-antwort.json"
    answers = json.loads(f.read_text()) if f.exists() else {}
    answers[k] = answer
    f.write_text(json.dumps(answers, ensure_ascii=False), encoding="utf-8")


AUSGABE = 2027
SECTIONS = [(97, "vorkrieg"), (626, "nachkrieg"), (731, "manga"), (745, "werbecomics"),
            (759, "sekundaerliteratur"), (10_000, "sammelmappen")]
CARRY = ("verlag", "format", "erschienen")
CSV_COLUMNS = ["ausgabe", "seite", "abschnitt", "serie", "reihe", "verlag", "format", "erschienen", "jahrgang",
               "nr_von", "nr_bis", "nr_text", "titel", "z1", "z2", "z3", "zuschlag", "hinweis", "pruefung"]
BATCH_USD_PER_MTOK = (2.0, 10.0)  # Opus 5.5 batch price (input, output)


def section(page: int) -> str:
    return next(name for last, name in SECTIONS if page <= last)


def _capitals(title: str) -> bool:
    """Main titles are printed in capitals; a note in brackets may not be ("SPIDER-MAN (Panini)", "ZACK (ab 1999)")."""
    bare = re.sub(r"\([^)]*\)", "", title)
    return bare.upper() == bare and any(c.isalpha() for c in bare)


def assemble(pages: list[tuple[int, dict]]) -> list[dict]:
    """Rows of all pages in order; rows without a series continue the series (and its publisher) before them.

    Mixed-case headings ("Revelation" under "MASTERS OF THE UNIVERSE") become `reihe` of the main title.
    """
    rows, last, main, previous = [], {}, None, None
    for page, answer in pages:
        if previous is not None and page != previous + 1:
            last, main = {}, None  # a page is missing: rows without a title stay without series, not a wrong one
        previous, titled = page, False
        for z in answer["zeilen"]:
            r = {c: z.get(c) for c in CSV_COLUMNS}
            r["pruefung"] = ""
            titled = titled or bool(r["serie"])
            if not r["serie"]:
                if not titled and last.get("serie"):
                    r["pruefung"] = "serie_geerbt"  # series started on the previous page
                r["serie"], r["reihe"] = last.get("serie"), last.get("reihe")
                for c in CARRY:
                    r[c] = r[c] or last.get(c)
            elif not _capitals(r["serie"]):
                # main titles are printed in capitals, headings in mixed case are sub-series of the last main title
                if main:
                    r["serie"], r["reihe"] = main, r["serie"]
                else:
                    r["pruefung"] = "hauptserie_unbekannt"  # its main title is on a page we do not have
            else:
                main = r["serie"]
            if r["serie"] == last.get("serie") and r["reihe"] == last.get("reihe"):
                for c in CARRY:  # the same series goes on (e.g. repeated on a new page): its publisher too
                    r[c] = r[c] or last.get(c)
            r.update(ausgabe=AUSGABE, seite=page, abschnitt=section(page))
            rows.append(r)
            last = r
    return rows


def _fmt(x: float) -> str:
    return f"{x:.2f}".replace(".", ",")


COVER = re.compile(rf"(?:DM|€|Pf\.?)\s*(?:{PRICE.pattern})|(?:{PRICE.pattern})\s*(?:DM|€)")  # old cover prices in text


def _ocr_price_lines(ocr_text: str) -> list[list[str]]:
    """Prices per printed line: Vision boxes on the same height are one line (it sometimes splits "45,00 18,00" | "9,00")."""
    return [[t for t, _ in line] for line in _ocr_token_lines(ocr_text)]


def _ocr_token_lines(ocr_text: str) -> list[list[tuple[str, tuple[int, int, int, int]]]]:
    """Like _ocr_price_lines, with the Vision box (x0, y0, x1, y1) of every price."""
    boxes = []
    for line in ocr_text.splitlines():
        if "\t" in line:
            box, text = line.split("\t", 1)
            x0, y0, x1, y1 = map(int, box.split())
            boxes.append(((y0 + y1) / 2, max(y1 - y0, 1), x0, text, (x0, y0, x1, y1)))
    lines, current = [], []
    for box in sorted(boxes):
        if current and abs(box[0] - current[0][0]) > current[0][1] / 2:
            lines.append(current)
            current = []
        current.append(box)
    if current:
        lines.append(current)
    return [[(t.replace(".", ""), b[4]) for b in sorted(line, key=lambda b: b[2]) for t in PRICE.findall(COVER.sub(" ", b[3]))]
            for line in lines]


def _match(rows: list[dict], ocr_text: str):
    """Match each row's price sequence (e.g. "60,00 30,00 15,00") to a line of the Vision text.

    Whole lines are matched first, then parts of lines, longer sequences before shorter ones, so a single "65,00"
    does not use up the 65,00 of the line "320,00 130,00 65,00". Returns the unmatched rows, the lines as
    (price, box) pairs, which prices of them are used, and the box each matched row was found at.
    """
    lines = _ocr_token_lines(ocr_text)
    used = [[False] * len(line) for line in lines]
    where = {}
    seqs = {i: [_fmt(r[k]) for k in ("z1", "z2", "z3") if r.get(k) is not None] for i, r in enumerate(rows)}
    open_rows = sorted((i for i in seqs if seqs[i]), key=lambda i: -len(seqs[i]))
    for whole in (True, False):
        for i in list(open_rows):
            seq = seqs[i]
            for line, taken in zip(lines, used):
                values = [t for t, _ in line]
                starts = [0] if whole and len(line) == len(seq) else [] if whole else range(len(line) - len(seq) + 1)
                at = next((j for j in starts if values[j:j + len(seq)] == seq and not any(taken[j:j + len(seq)])), None)
                if at is not None:
                    taken[at:at + len(seq)] = [True] * len(seq)
                    where[i] = line[at][1]
                    open_rows.remove(i)
                    break
    return open_rows, lines, used, where


def _use_singles(values: list[str], lines, used) -> None:
    for value in values:
        for line, taken in zip(lines, used):
            j = next((j for j, (t, _) in enumerate(line) if t == value and not taken[j]), None)
            if j is not None:
                taken[j] = True
                break


def _text_prices(rows: list[dict]) -> list[str]:
    # prices written in a row's text: surcharges, issue lists read as prices ("1-9,11-12"), "10 Streifen á 6,00"
    return [t.replace(".", "") for r in rows for k in ("zuschlag", "nr_text", "titel", "hinweis")
            for t in set(PRICE.findall(r.get(k) or "")) | set(PRICE.findall((r.get(k) or "").replace(" ", "")))]


def _runs(lines, used) -> list[list[tuple[str, tuple]]]:
    """Unused prices as runs per printed line; a run ends at a used price or a jump to another column."""
    runs = []
    for line, taken in zip(lines, used):
        run = []
        for (t, box), u in zip(line, taken):
            if run and (u or box[0] - run[-1][1][2] > COLUMN_JUMP):
                runs.append(run)
                run = []
            if not u:
                run.append((t, box))
        if run:
            runs.append(run)
    return runs


COLUMN_JUMP = 300  # px at 300 dpi between two price boxes of the same printed line; columns are ~600 px apart


def unconfirmed_rows(rows: list[dict], ocr_text: str) -> set[int]:
    """Indexes of rows whose price sequence is in no line of the Vision text."""
    return set(_match(rows, ocr_text)[0])


def missed_prices(rows: list[dict], ocr_text: str) -> list[list[str]]:
    """Prices of the Vision text that no row accounts for, as runs per printed line: catalog lines Claude skipped.

    After the sequence match, prices of unconfirmed rows (misread lines) and prices in a row's text use up single
    prices anywhere, so a misread line leaves only its differing price and is not reported as a whole missing line.
    """
    open_rows, lines, used, _ = _match(rows, ocr_text)
    _use_singles([_fmt(rows[i][k]) for i in open_rows for k in ("z1", "z2", "z3") if rows[i].get(k) is not None]
                 + _text_prices(rows), lines, used)
    return [[t for t, _ in run] for run in _runs(lines, used)]


def discrepancies(rows: list[dict], ocr_text: str) -> list[dict]:
    """Every place where Claude and the Vision text disagree, located on the page for a third reading.

    art "preis": row `zeile` has prices that are in no Vision line; `ocr` is the leftover Vision run sharing the most
    prices with it (its likely line). art "luecke": a Vision run no row accounts for; `oben` is the matched row
    right above it in the same column. art "ohne_ocr": an unconfirmed row with no candidate line. `box` spans the run.
    """
    open_rows, lines, used, where = _match(rows, ocr_text)
    _use_singles(_text_prices(rows), lines, used)
    runs = _runs(lines, used)
    found, free = [], list(range(len(runs)))
    for i in sorted(open_rows):
        seq = Counter(_fmt(rows[i][k]) for k in ("z1", "z2", "z3") if rows[i].get(k) is not None)
        score = {r: sum((seq & Counter(t for t, _ in runs[r])).values()) for r in free}
        best = max(score, key=lambda r: (score[r], -abs(len(runs[r]) - sum(seq.values()))), default=None)
        if best is None or score[best] == 0:
            box = _between(i, where)
            inside = [t for line in lines for t, b in line if box and box[1] <= (b[1] + b[3]) / 2 <= box[3]
                      and abs(b[2] - box[2]) < COLUMN_JUMP / 2]
            found.append({"art": "ohne_ocr", "zeile": i, "ocr": inside, "box": box, "oben": None})
            continue
        free.remove(best)
        found.append({"art": "preis", "zeile": i, "ocr": [t for t, _ in runs[best]], "box": _span(runs[best]),
                      "oben": None})
    gaps = []
    for r in free:
        box = _span(runs[r])
        above = [i for i, b in where.items() if abs(b[2] - box[2]) < COLUMN_JUMP / 2 and b[1] < box[1]]
        gaps.append({"art": "luecke", "zeile": None, "ocr": [t for t, _ in runs[r]], "box": box,
                     "oben": max(above, key=lambda i: where[i][1], default=None)})
    preis = [f for f in found if f["art"] == "preis"]
    return preis + gaps + [f for f in found if f["art"] == "ohne_ocr"]


def _between(i: int, where: dict) -> tuple[int, int, int, int] | None:
    """Where to look for row i: between the nearest confirmed rows before and after it (reading order) if they are in
    one column, else below the row before it, or above the row after it when the row before ends its column."""
    before, after = [j for j in where if j < i], [j for j in where if j > i]
    a = where[max(before)] if before else None
    b = where[min(after)] if after else None
    if a and b and abs(a[2] - b[2]) < COLUMN_JUMP / 2 and 0 < b[3] - a[1] <= MAX_BETWEEN:
        return min(a[0], b[0]), a[1], max(a[2], b[2]), b[3]
    if a and (a[3] < COLUMN_END or not b):
        return a[0], a[1], a[2], a[3] + SEARCH
    if b:
        return b[0], max(b[1] - SEARCH, 0), b[2], b[3]
    return None


MAX_BETWEEN = 1200  # px: a taller area is too vague to find the line in
SEARCH = 350        # px, about ten catalog lines
COLUMN_END = 2400   # px: a row below this is at the end of its column (pages are about 2700 px high)


def _span(run) -> tuple[int, int, int, int]:
    boxes = [b for _, b in run]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def checks(row: dict, unconfirmed: bool) -> str:
    """Check status of a row for the database: "ok" or the comma-separated reasons to look at it."""
    flags = [f for f in (row.get("pruefung") or "").split(",") if f]
    if unconfirmed:
        flags.append("preis_unbestaetigt")  # its price line is not in the Vision text of the page
    z = [row.get(k) for k in ("z1", "z2", "z3")]
    if any(a is not None and b is not None and a < b for a, b in zip(z, z[1:])):
        flags.append("reihenfolge")
    if "unleserlich" in (row.get("hinweis") or "").lower():
        flags.append("unleserlich")
    return ",".join(flags) or "ok"


NEAR = 8  # rows between a gap's neighbour and Claude's copy of the line
CONTEXT = ("serie", "reihe", "verlag", "format", "erschienen", "ausgabe", "seite", "abschnitt")


def _prices(d: dict) -> list[float]:
    return [d[k] for k in ("z1", "z2", "z3") if d.get(k) is not None]


def _plain(text) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower().replace("–", "-")


def _same_line(answer: dict, row: dict) -> bool:
    """Does the third reading name the same catalog line (number or title) as this row?"""
    a, r = _plain(answer.get("nr_text")), _plain(row.get("nr_text"))
    return a == r or bool(r and r in a + _plain(answer.get("titel"))) or bool(a and a in r + _plain(row.get("titel")))


def apply_verdicts(rows: list[dict], finds: list[dict], answers: dict, unconfirmed: set[int]):
    """Settle each disagreement with a third reading of the marked line (two of three readings win).

    Returns the page rows with final check status (skipped lines inserted below their neighbour, flag
    "nachgetragen"; prices corrected to the agreeing readings, flag "korrigiert") and the finds left for a person.
    """
    from difflib import SequenceMatcher

    rows = [dict(r) for r in rows]
    confirmed, corrected, inserts, open_ = set(), set(), [], []
    for k, f in enumerate(finds):
        a = answers.get(k)
        if f["art"] == "ohne_ocr" and f["zeile"] in confirmed:  # settled by a gap reading (Vision misread its price)
            f["ergebnis"] = "bestaetigt"
            continue
        third = _prices(a) if a and a.get("lesbar") else []
        surcharge = set(PRICE.findall((a or {}).get("zuschlag") or "")) if a and a.get("lesbar") else set()
        if f["art"] == "luecke" and not third and surcharge and any(
                surcharge <= set(PRICE.findall(r.get("zuschlag") or "")) for r in rows):
            f["ergebnis"] = "bestaetigt"  # a surcharge line Claude has (Vision saw its amount as a price line)
            continue
        if not third:
            f["ergebnis"] = "offen"
            open_.append({**f, "antwort": a})
            continue
        if f["art"] == "ohne_ocr":  # only Claude and the third reading saw this line: Vision must back a change
            r = rows[f["zeile"]]
            changed = [_fmt(x) for x, y in zip(third + [None] * 3, _prices(r) + [None] * 3) if x is not None and x != y]
            if third == _prices(r):
                confirmed.add(f["zeile"])
                f["ergebnis"] = "bestaetigt"
            elif _same_line(a, r) and changed and all(c in f["ocr"] for c in changed):
                r.update({c: a.get(c) for c in ("z1", "z2", "z3")})
                confirmed.add(f["zeile"])
                corrected.add(f["zeile"])
                f["ergebnis"] = "korrigiert"
            else:
                f["ergebnis"] = "offen"
                open_.append({**f, "antwort": a})
            continue
        if f["art"] == "preis":
            r = rows[f["zeile"]]
            if third == _prices(r):
                confirmed.add(f["zeile"])
                f["ergebnis"] = "bestaetigt"
            elif third == [float(t.replace(",", ".")) for t in f["ocr"]] and _same_line(a, r):
                r.update({c: a.get(c) for c in ("z1", "z2", "z3")})
                confirmed.add(f["zeile"])
                corrected.add(f["zeile"])
                f["ergebnis"] = "korrigiert"
            else:
                f["ergebnis"] = "offen"
                open_.append({**f, "antwort": a})
            continue
        same_series = lambda r: not a.get("serie") or max(  # noqa: E731  the heading above may be the sub-series
            SequenceMatcher(None, _plain(a["serie"]), _plain(r.get(c))).ratio() for c in ("serie", "reihe")) >= 0.8
        twins = [j for j, r in enumerate(rows) if _prices(r) == third and _same_line(a, r)]
        # Claude has the line if a twin sits next to the neighbour row; the heading seen above is a weak hint only
        # (the reading often reports a publisher line or a volume note as "serie")
        hit = next((j for j in twins if f["oben"] is not None and abs(j - f["oben"]) <= NEAR), None)
        hit = hit if hit is not None else next((j for j in twins if j in unconfirmed or same_series(rows[j])), None)
        if hit is not None:  # Claude has the line, Vision misread it
            if hit not in unconfirmed:  # its Vision price went to a twin row with the same prices: confirm that one
                hit = next((j for j in sorted(unconfirmed - confirmed) if _prices(rows[j]) == third), hit)
            confirmed.add(hit)
            f["ergebnis"] = "bestaetigt"
        elif f["oben"] is not None:
            base = rows[f["oben"]]
            new = {**{c: base.get(c) for c in CONTEXT}, "nr_text": a.get("nr_text") or "", "titel": a.get("titel"),
                   "zuschlag": a.get("zuschlag"), **{c: a.get(c) for c in ("z1", "z2", "z3")},
                   "pruefung": "nachgetragen" if same_series(base) else "nachgetragen,serie_pruefen"}
            inserts.append((f["oben"], new))
            f["ergebnis"] = "nachgetragen"
        else:  # no neighbour to take the series from
            f["ergebnis"] = "offen"
            open_.append({**f, "antwort": a})
    for i, r in enumerate(rows):
        if i in corrected:
            r["pruefung"] = ",".join(filter(None, [r.get("pruefung"), "korrigiert"]))
        r["pruefung"] = checks(r, i in unconfirmed and i not in confirmed)
    out = []
    for i, r in enumerate(rows):
        out.append(r)
        for at, new in inserts:  # in the printed order below their neighbour
            if at == i:
                new["pruefung"] = checks(new, False)
                out.append(new)
    return out, open_


def cross_check(page: int, rows: list[dict], ocr_text: str, printed: int | None) -> list[dict]:
    """Findings where Claude's numbers and the Vision text of the same page disagree."""
    claude = Counter()
    found = []
    for r in rows:
        claude.update(_fmt(r[k]) for k in ("z1", "z2", "z3") if r.get(k) is not None)
        claude.update(price_tokens(r.get("zuschlag") or ""))
        z = [r.get(k) for k in ("z1", "z2", "z3")]
        if any(a is not None and b is not None and a < b for a, b in zip(z, z[1:])):
            found.append({"seite": page, "art": "reihenfolge", "wert": " / ".join(_fmt(x) for x in z if x is not None)})
    ocr = price_tokens(ocr_text)
    found += [{"seite": page, "art": "nur_claude", "wert": v} for v in sorted((claude - ocr).elements())]
    found += [{"seite": page, "art": "nur_ocr", "wert": v} for v in sorted((ocr - claude).elements())]
    found += [{"seite": page, "art": "fehlt_in_claude", "wert": " ".join(run)} for run in missed_prices(rows, ocr_text)]
    if printed is not None and printed != page:
        found.append({"seite": page, "art": "seitenzahl", "wert": str(printed)})
    return found


def cmd_pruefen(args) -> None:
    pages, findings, tokens = [], [], [0, 0]
    for d in sorted(ARBEIT.glob("s[0-9][0-9][0-9]")):
        if not (d / "claude.json").exists():
            continue
        page, answer = int(d.name[1:]), json.loads((d / "claude.json").read_text(encoding="utf-8"))
        pages.append((page, answer))
        findings += cross_check(page, answer["zeilen"], (d / "ocr.txt").read_text(encoding="utf-8"), answer.get("seite"))
        usage = json.loads((d / "usage.json").read_text())
        tokens[0] += usage["input_tokens"]
        tokens[1] += usage["output_tokens"]
    assembled, rows, settled = assemble(pages), [], []
    for page, _ in pages:
        d = page_dir(page)
        on_page = [r for r in assembled if r["seite"] == page]
        finds, answers = [], {}
        if (d / "schiri.json").exists():  # third readings (schiri-senden) settle the disagreements of this page
            finds = json.loads((d / "schiri.json").read_text(encoding="utf-8"))
            if (d / "schiri-antwort.json").exists():
                answers = {int(k): v for k, v in json.loads((d / "schiri-antwort.json").read_text()).items()}
            if (d / "suche-antwort.json").exists():
                finds, answers = merge_search(finds, answers, json.loads((d / "suche-antwort.json").read_text()),
                                              (d / "ocr.txt").read_text(encoding="utf-8"))
            findings = [f for f in findings if not (f["seite"] == page and f["art"] == "fehlt_in_claude")]
        missing = unconfirmed_rows(on_page, (d / "ocr.txt").read_text(encoding="utf-8"))
        before = on_page
        on_page, still_open = apply_verdicts(on_page, finds, answers, missing)
        for k, f in enumerate(finds):  # how every disagreement was settled, for the review page
            r, a = before[f["zeile"]] if f["zeile"] is not None else {}, answers.get(k) or {}
            settled.append({"seite": page, "nr": k, "art": f["art"], "ergebnis": f.get("ergebnis", "offen"),
                            "serie": r.get("serie") or "", "claude": " ".join(filter(None, [r.get("nr_text"), r.get("titel")]))
                            + " " + " ".join(_fmt(x) for x in _prices(r)) if r else "", "ocr": " ".join(f["ocr"]),
                            "lesung": " ".join(filter(None, [a.get("nr_text"), a.get("titel")])) + " "
                            + " ".join(_fmt(x) for x in _prices(a)) if a.get("lesbar") else "unlesbar" if a else ""})
        findings += [{"seite": page, "art": f"offen_{f['art']}", "wert": " ".join(f["ocr"]) + (
            " / 3. Lesung: " + " ".join(_fmt(x) for x in _prices(f["antwort"])) if f.get("antwort") else "")}
            for f in still_open]
        rows += on_page
    if pages:  # pages in the range with neither an answer nor the "no prices" mark (failed batch, not sent yet)
        done = {p for p, _ in pages} | {int(d.name[1:]) for d in ARBEIT.glob("s[0-9][0-9][0-9]") if (d / "ohne_preise").exists()}
        findings += [{"seite": p, "art": "fehlt", "wert": ""} for p in range(pages[0][0], pages[-1][0] + 1) if p not in done
                     and page_dir(p).exists()]
    with open(ARBEIT / "eintraege.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    with open(ARBEIT / "schiri-ergebnis.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["seite", "nr", "art", "ergebnis", "serie", "claude", "ocr", "lesung"])
        w.writeheader()
        w.writerows(settled)
    with open(ARBEIT / "pruefliste.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["seite", "art", "wert"])
        w.writeheader()
        w.writerows(findings)
    usd = sum(t * p / 1e6 for t, p in zip(tokens, BATCH_USD_PER_MTOK))
    by_kind = Counter(f["art"] for f in findings)
    print(f"{len(pages)} Seiten, {len(rows)} Zeilen ({sum(r['pruefung'] == 'ok' for r in rows)} ok), "
          f"Befunde: {dict(by_kind) or 'keine'}")
    print(f"Tokens {tokens[0]} ein / {tokens[1]} aus, Kosten {usd:.2f} USD ({usd / max(len(pages), 1):.3f} USD je Seite)")
    print(f"-> {ARBEIT / 'eintraege.csv'}, {ARBEIT / 'pruefliste.csv'}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bilder", help="render, rotate, Apple Vision text, cut pages into 6 JPEGs")
    b.add_argument("--pdf-dir", required=True)
    b.add_argument("--von", type=int, default=86)
    b.add_argument("--bis", type=int, default=768)
    b.add_argument("--seiten", help="comma-separated printed page numbers, overrides --von/--bis")
    b.set_defaults(func=cmd_bilder)
    sub.add_parser("senden", help="send pages without an answer as Claude batches").set_defaults(func=cmd_senden)
    h = sub.add_parser("holen", help="fetch finished batch results")
    h.add_argument("--warten", action="store_true", help="poll every 60 s until all batches have ended")
    h.set_defaults(func=cmd_holen)
    sc = sub.add_parser("schiri-senden", help="third reading of every disagreeing line as a Claude batch")
    sc.add_argument("--pdf-dir", required=True)
    sc.add_argument("--nochmal-offen", metavar="ARTEN", help="read open finds of these kinds again, e.g. preis,luecke")
    sc.add_argument("--seiten", type=lambda v: {int(x) for x in v.split(",")}, help="only these printed pages")
    sc.set_defaults(func=cmd_schiri_senden)
    sub.add_parser("schiri-suche", help="search unsettled rows only Claude saw on the whole page").set_defaults(
        func=cmd_schiri_suche)
    sub.add_parser("pruefen", help="assemble rows, cross-check with the Vision text, write CSV").set_defaults(
        func=cmd_pruefen)
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""How often would the price catalog have found the comics already in the shop? Read only.

Reads the sidecars in aktiv/ (entscheidung: title, issue, publisher, year, chosen base price Z1) and asks the
catalog database for each, like the recognition does (plan docs/plaene/2026-11-29-preiskatalog-lokal.md, Aufgabe 9):

    AWS_PROFILE=... python scripts/katalog/trefferquote.py --bucket sepp-comics-scans \\
        --dsn "host=localhost port=5433 dbname=katalog user=n8n password=..." [--max 300]
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "comic-helper"))

from comic_helper.config import load_pricing  # noqa: E402
from comic_helper.katalog import Catalog, suggest  # noqa: E402
from comic_helper.storage import Store  # noqa: E402


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--bucket", required=True)
    p.add_argument("--dsn", required=True)
    p.add_argument("--max", type=int, default=300, help="newest N copies")
    args = p.parse_args(argv)

    store = Store(boto3.client("s3", region_name="eu-central-1"), args.bucket)
    sidecars = sorted((o for o in store.list_scans("aktiv") if o.key.endswith(".json")),
                      key=lambda o: o.last_modified, reverse=True)[:args.max]
    cfg, catalog = load_pricing(), Catalog(args.dsn)
    hits, misses, deviation = 0, [], defaultdict(list)
    for o in sidecars:
        d = store.read_json(o.key).get("entscheidung") or {}
        if not d.get("titel"):
            continue
        hint = suggest(d, cfg, catalog)
        if hint is None:
            misses.append(f"{d['titel']} {d.get('ausgabe') or ''} ({d.get('verlag') or '-'}, {d.get('jahr') or '-'})")
            continue
        hits += 1
        price = d.get("preis") or {}
        if price.get("basis_z1"):
            deviation[price.get("quelle") or "?"].append(hint["basis_z1"] / float(price["basis_z1"]) - 1)
    total = hits + len(misses)
    print(f"{total} Comics, {hits} Katalogtreffer ({hits / max(total, 1):.0%})")
    for quelle, values in sorted(deviation.items()):
        print(f"  Quelle {quelle}: Katalog-Z1 weicht im Median um {statistics.median(values):+.0%} ab ({len(values)} Comics)")
    print("Ohne Treffer (Auswahl):", *misses[:20], sep="\n  ")


if __name__ == "__main__":
    main()

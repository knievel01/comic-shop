"""Page of the printed price catalog for the review popup (ADR-0011).

Private bucket, only served by the review behind its login: per printed page the scan `katalog/<ausgabe>/s<seite>.jpg`
and `....json` with the place of every entry on it, both from scripts/katalog/seiten_hochladen.py.
"""

from __future__ import annotations


def schluessel(ausgabe: int, seite: int) -> str:
    return f"katalog/{int(ausgabe)}/s{int(seite):03d}.jpg"


def kennung(serie: str, nr_text: str | None, titel: str | None, preise: list[float]) -> str:
    """Names an entry on its page; the database has no line numbers."""
    return "|".join([serie, nr_text or "", titel or "", *(f"{p:.2f}" for p in preise)])


def ort(orte: dict[str, list[int]], stelle: dict) -> list[int] | None:
    """[top, right edge, bottom] of the entry's prices in pixels of the page picture; None if not known."""
    return orte.get(kennung(stelle["serie"], stelle["nr_text"], stelle["titel"], stelle["preise"]))

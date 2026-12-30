"""Price calculation following Sepp's practice (docs/PREISFINDUNG.md).

    base (condition 1) = Comicguide price Z1, Booklooker offer (PoC, ADR-0011),
                         or cover price x 2/3 for titles still in print
    price              = base x condition factor, rounded to shop price endings; condition 4 has a fixed price
    multiplier         = set by the reviewer, raises prices of the sources in config multiplikator.quellen, before rounding

Lots (ADR-0012): several identical copies sold as one variant with a condition range, e.g. 1-3. The
price is combined from the prices of all conditions in the range (config sammelposten.preisregel).

The review UI repeats this formula in JavaScript for the live preview; this module is
authoritative and recalculates on submit. Keep both in sync (tests/test_pricing.py).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class PriceResult:
    basis_z1: float
    quelle: str
    zustand: int | list[int]   # list for a lot with a condition range (ADR-0012)
    faktor: float
    roh: float
    final: float
    multiplikator: float = 1.0

    def as_dict(self) -> dict:
        return asdict(self)


def _money(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def round_shop_price(value: float, cfg: dict) -> float:
    """Round to the nearest (or next higher) price with an allowed ending, e.g. x.50 / x.99."""
    r = cfg["rundung"]
    endings = sorted(float(e) for e in r["endungen"])
    minimum = float(r.get("mindestpreis", 0))
    value = max(value, minimum)
    whole = math.floor(value)
    candidates = [whole - 1 + e for e in endings] + [whole + e for e in endings] + [whole + 1 + e for e in endings]
    candidates = [c for c in candidates if c >= minimum - 1e-9]
    if r.get("modus", "naechste") == "aufrunden":
        best = min(c for c in candidates if c >= value - 1e-9)
    else:
        # nearest; ties go up (in Sepp's favour). Rounded distance: 8.745 is a tie, though float says 8.50 is nearer
        best = min(candidates, key=lambda c: (round(abs(c - value), 9), -c))
    return _money(best)


def own_price(value: float, cfg: dict) -> float:
    """The reviewer's own price; a whole amount loses a cent (18 -> 17.99), anything else stays as typed."""
    whole = value % 1 == 0 and value >= float(cfg["rundung"]["mindestpreis"])
    return _money(value - 0.01 if whole else value)


def base_from_cover_price(cover_price: float, cfg: dict) -> float:
    return _money(cover_price * float(cfg["coverpreis"]["faktor"]))


def cover_rule_applies(currency: str | None, year: int | None, cfg: dict, today: date | None = None) -> bool:
    """Cover-price rule only for current Euro titles (old DM prices must never be used)."""
    rule = cfg["coverpreis"]
    if not currency or currency.upper() != rule["waehrung"].upper() or not year:
        return False
    today = today or date.today()
    return today.year - int(year) <= int(rule["max_alter_jahre"])


def condition_range(zustaende: Sequence[int], cfg: dict) -> list[int]:
    """Sorted, gap-free range: a lot with conditions 1 and 3 also contains 2 (ADR-0012)."""
    if not zustaende:
        raise ValueError("no condition selected")
    for z in zustaende:
        if z not in cfg["zustaende"]:
            raise ValueError(f"unknown condition {z!r}")
    return list(range(min(zustaende), max(zustaende) + 1))


def _combine(values: list[float], cfg: dict) -> float:
    """One value for a lot from the values of its conditions (config sammelposten.preisregel)."""
    rule = (cfg.get("sammelposten") or {}).get("preisregel", "mittelwert")
    if rule == "mittelwert":
        return round(sum(values) / len(values), 4)
    if rule == "schlechtester":
        return min(values)
    if rule == "bester":
        return max(values)
    raise ValueError(f"unknown sammelposten.preisregel {rule!r}")


def calculate(basis_z1: float, zustand: int | Sequence[int], quelle: str, cfg: dict, multiplikator: float = 1.0) -> PriceResult:
    """multiplikator: only for the sources in multiplikator.quellen, otherwise ignored and returned as 1.0."""
    if quelle not in cfg["preisquellen"]:
        raise ValueError(f"unknown price source {quelle!r}")
    zustaende = condition_range([zustand] if isinstance(zustand, int) else zustand, cfg)
    if basis_z1 <= 0:
        raise ValueError("base price must be positive")
    if quelle not in cfg["multiplikator"]["quellen"]:
        multiplikator = 1.0
    stufen = [cfg["zustaende"][z] for z in zustaende]
    basis = basis_z1 * multiplikator
    roh = _combine([float(s["festpreis"]) if "festpreis" in s else basis * float(s["faktor"]) for s in stufen], cfg)
    return PriceResult(
        basis_z1=_money(basis_z1),
        quelle=quelle,
        zustand=zustaende[0] if len(zustaende) == 1 else zustaende,
        faktor=round(roh / basis, 4),
        roh=_money(roh),
        final=_money(roh) if all("festpreis" in s for s in stufen) else round_shop_price(roh, cfg),
        multiplikator=multiplikator,
    )


def condition_label(zustand: int, cfg: dict) -> str:
    """Shop option value, e.g. '1 – Neuwertig'."""
    return f"{zustand} – {cfg['zustaende'][zustand]['bezeichnung']}"


def condition_text(zustaende: Sequence[int]) -> str:
    """'2' or '1–3' for UI and shop texts."""
    lo, hi = min(zustaende), max(zustaende)
    return str(lo) if lo == hi else f"{lo}–{hi}"


def condition_key(zustaende: Sequence[int]) -> str:
    """ASCII form for SKUs and S3 metadata: '2' or '1-3'."""
    return condition_text(zustaende).replace("–", "-")


def lot_label(zustaende: Sequence[int]) -> str:
    """Shop option value of a lot (ADR-0012), e.g. 'Sammelposten · Zustand 1–3'."""
    return f"Sammelposten · Zustand {condition_text(zustaende)}"


def lot_range_words(zustaende: Sequence[int], cfg: dict) -> str:
    """'Zustand 1 bis 3 (Neuwertig bis Gut)' or 'Zustand 2 (Sehr gut)' for the shop description."""
    lo, hi = min(zustaende), max(zustaende)
    name = lambda z: cfg["zustaende"][z]["bezeichnung"]  # noqa: E731
    if lo == hi:
        return f"Zustand {lo} ({name(lo)})"
    return f"Zustand {lo} bis {hi} ({name(lo)} bis {name(hi)})"

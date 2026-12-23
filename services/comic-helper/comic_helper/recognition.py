"""Comic recognition with Claude (vision + structured output).

Reads title, issue, publisher, year, language, EAN/ISBN and printed cover price from the
cover and back scans. Unreadable fields stay empty - nothing is guessed.
"""

from __future__ import annotations

import base64
import re
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from . import ebay

# Models that accept server-side refusal fallbacks (fallbacks="default")
FALLBACK_MODELS = {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = """\
Du erfasst Comics für den Ankauf/Verkauf in einem deutschen Comic-Antiquariat.
Du bekommst zwei Scans desselben Exemplars: Seite 1 ist das Cover, Seite 2 die Rückseite.
Die Sammlung enthält deutsche Hefte und Alben (z. B. Ehapa, Carlsen, Bastei, Condor, Panini),
US-Comics und Manga aus allen Jahrzehnten seit 1945.

Regeln:
- Erfasse nur, was auf den Scans steht oder sich eindeutig aus Gedrucktem ergibt
  (z. B. Verlagslogo). Nichts raten und kein Wissen ergänzen, das nicht belegt ist.
- Nicht lesbare oder nicht vorhandene Angaben: wert = null, sicherheit = 0.
- sicherheit ist deine Einschätzung von 0.0 bis 1.0, dass der Wert exakt stimmt.
- titel: Serien- bzw. Reihentitel, wie gedruckt (z. B. "Asterix", "Micky Maus", "Fix und Foxi").
- untertitel: Titel des einzelnen Bandes/der Geschichte, falls vorhanden.
- ausgabe: Heft- bzw. Bandnummer nur als arabische Zahl, ohne Wörter (z. B. "12"; bei Jahrgang
  und Heft "1987/23"). Römische oder ausgeschriebene Zahlen übersetzen ("II" und "Zwei" werden "2").
  Zusätze wie "Band", "Nr.", "Sonderheft", "Großer Sonderband" gehören nicht in ausgabe, sondern
  in auffaelligkeiten. Hat das Exemplar sichtbar keine Nummer, wert = "-" mit entsprechender Sicherheit.
- jahr: Erscheinungsjahr (vierstellig), nur wenn gedruckt oder eindeutig ableitbar.
- sprache: ISO-639-1-Code der Sprache des Comics (de, en, fr, ja, ...).
- ean_isbn: nur Ziffern (und ggf. X), ohne Bindestriche; vom Barcode oder ISBN-Aufdruck.
- coverpreis: der aufgedruckte Preis als Dezimalzahl mit Punkt (z. B. "6.99").
  waehrung: ISO-Code (EUR, DEM, ATS, CHF, USD, ...). "DM" ist DEM, "öS" ist ATS.
  Gibt es mehrere Preise (z. B. D/A/CH), nimm den deutschen.
- format: <<formate>> (Einband). Softcover ist der Normalfall (Heft, Broschur, Taschenbuch, weicher Einband). Nimm Hardcover
  nur, wenn der feste Einband erkennbar ist (steifer Deckel mit überstehenden Kanten, Buchrücken mit Falz, Schutzumschlag).
- auffaelligkeiten: kurze sachliche Notiz zu sichtbaren Schäden, Stempeln, fehlenden Teilen
  oder Besonderheiten (Erstauflage, Beilage). Leer, wenn nichts auffällt.
- zustand_empfehlung: Empfehlung für die Zustandsstufe nach der Skala unten (nur ganze Stufen),
  allein nach dem, was auf den Bildern sichtbar ist. Fehlt eine echte Rückseite oder ist der Zustand
  nicht beurteilbar, null. Die Fachkraft entscheidet am Exemplar; die Empfehlung ist nur ein Hinweis.
- zustand_begruendung: ein Satz mit den sichtbaren Merkmalen, auf die sich die Empfehlung stützt.
- cover_rahmen und rueckseite_rahmen: Rahmen des Hefts auf Seite 1 bzw. Seite 2 als [links, oben, rechts, unten],
  jeweils als Anteil von 0.0 bis 1.0 der Bildbreite bzw. -höhe (links oben = 0, 0). Nur das Heft selbst, ohne Hände,
  Unterlage oder Hintergrund. null, wenn das Heft nicht ganz zu sehen ist. Der Rahmen gilt für das Bild so, wie du es
  siehst (ungedreht) und sitzt eng an der Kante des Hefts, nicht an der Unterlage.
- cover_drehung und rueckseite_drehung: Zu jeder Seite gibt es eine Drehübersicht mit vier Kacheln: dasselbe Foto um
  0°, 90°, 180° und 270° im Uhrzeigersinn gedreht, jede Kachel mit ihrer Gradzahl beschriftet. Nenne die Gradzahl der
  Kachel, in der das Heft aufrecht steht: Schriftzug und Fließtext lesbar und oben, Figuren auf den Füßen. Es ist genau
  eine Kachel, prüfe alle vier. Beantworte das immer, auch bei Unsicherheit mit der wahrscheinlichsten Kachel.
"""

CONDITION_SCALE_HEADER = "\nZustandsskala (Comicguide-Stufen):\n"


Drehung = Literal[0, 90, 180, 270]
# the keys of ebay.herkunft in config/pricing.yaml (a test keeps both in step) plus "unklar"
Herkunft = Literal["amerikanisch", "britisch", "disney", "manga", "frankobelgisch", "deutsch", "italienisch",
                   "niederlaendisch", "spanisch", "unklar"]


class Feld(BaseModel):
    wert: str | None = Field(description="Wert wie gelesen, oder null")
    sicherheit: float = Field(description="0.0 bis 1.0")


class Erkennung(BaseModel):
    titel: Feld
    untertitel: Feld
    ausgabe: Feld
    verlag: Feld
    jahr: Feld
    sprache: Feld
    ean_isbn: Feld
    coverpreis: Feld
    waehrung: Feld
    format: Feld
    auffaelligkeiten: str | None
    zustand_empfehlung: int | None = Field(description="0 bis 4 oder null")
    zustand_begruendung: str | None
    # content text for the shop (only asked for when inhalt.aktiv; the only fields that may use knowledge)
    inhalt_text: str | None = None
    inhalt_quelle: Literal["rueckseite", "wissen", "keine"] = "keine"
    inhalt_sicherheit: float = 0.0
    # where the comic is on each image, used to cut it out when no plain backdrop is visible (ADR-0007)
    cover_rahmen: list[float] | None = Field(default=None, description="[links, oben, rechts, unten] 0.0 bis 1.0")
    rueckseite_rahmen: list[float] | None = Field(default=None, description="[links, oben, rechts, unten] 0.0 bis 1.0")
    # clockwise degrees that make the comic upright; always answered (no null), so the model has to look.
    # The shop image is turned by that after the cut
    cover_drehung: Drehung = Field(description="Grad im Uhrzeigersinn, damit das Heft aufrecht steht")
    rueckseite_drehung: Drehung = Field(description="Grad im Uhrzeigersinn, damit das Heft aufrecht steht")
    # details for the eBay item specifics (ADR-0010); always answered, "unklar" or an empty list when not sure
    herkunft: Herkunft = Field(description="Comic-Tradition, im Zweifel unklar")
    charaktere: list[str] = Field(description="höchstens 3 Hauptfiguren, im Zweifel leer")
    zeichner_autor: list[str] = Field(description="Zeichner und Autoren dieses Bandes, im Zweifel leer")
    genres: list[str] = Field(description="höchstens 2 aus der Liste, im Zweifel leer")
    superheldenteams: list[str] = Field(description="z. B. X-Men, sonst leer")


class RecognitionError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def _image_block(jpeg: bytes) -> dict:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg).decode()},
    }


INHALT_HEADER = """
Inhaltstext für den Shop (Felder inhalt_text, inhalt_quelle, inhalt_sicherheit):
Nur für diese drei Felder gilt eine Ausnahme von "kein Wissen ergänzen": hier darfst du sicheres Wissen über genau
diesen Band nutzen. Alle anderen Felder liest du weiterhin nur von den Scans ab; der Inhaltstext ändert sie nicht.
"""


EBAY_REGELN = """
Angaben für eBay (Felder herkunft, charaktere, zeichner_autor, genres, superheldenteams):
Auch für diese Felder darfst du sicheres Wissen über genau diesen Band nutzen. Bist du nicht sicher, lass sie leer.
- herkunft: aus welcher Comic-Tradition die Serie ursprünglich stammt, nicht in welchem Land diese Ausgabe erschien.
  Eine deutsche Ausgabe allein macht die Herkunft nicht "deutsch" (Asterix ist frankobelgisch, Batman amerikanisch).
  Disney-Comics (auch LTB, Lustiges Taschenbuch, Micky Maus) sind immer "disney", Manga immer "manga".
  Im Zweifel "unklar".
- charaktere: höchstens 3 Hauptfiguren, Namen wie in der deutschen Ausgabe.
- zeichner_autor: Zeichner und Autoren dieses Bandes, je Person ein Eintrag.
- genres: höchstens 2, nur aus dieser Liste und genau so geschrieben: <<genres>>.
- superheldenteams: Name des Teams, wenn das Heft von einem handelt (z. B. X-Men), sonst leer.
"""


def system_prompt(zustaende: dict | None = None, cfg: dict | None = None) -> str:
    """Rules plus the condition scale from config/pricing.yaml (single source, ADR-0011), plus the content-text
    section when inhalt.aktiv (ADR-0010)."""
    formate = (cfg or {}).get("formate") or ["Hardcover", "Softcover"]
    prompt = SYSTEM_PROMPT.replace("<<formate>>", " oder ".join(formate))
    if zustaende:  # without the eBay names: „2 Sehr gut“ would pull the grade away from the description
        prompt += CONDITION_SCALE_HEADER + "".join(
            f"- {z}: {d['hilfe']}\n" for z, d in sorted(zustaende.items()))
    if cfg and (cfg.get("inhalt") or {}).get("aktiv"):
        from . import inhalt  # local import: inhalt imports from this module
        prompt += INHALT_HEADER + inhalt.regeln(cfg, "inhalt_text", "inhalt_quelle", "inhalt_sicherheit")
    if cfg and cfg.get("ebay"):
        prompt += EBAY_REGELN.replace("<<genres>>", ", ".join(cfg["ebay"]["genres"]))
    return prompt


def _sheet_blocks(sheets, page: int) -> list[dict]:
    if not sheets:
        return []
    return [{"type": "text", "text": f"Drehübersicht zu Seite {page + 1}:"}, _image_block(sheets[page])]


def recognize(client: anthropic.Anthropic, cover_jpeg: bytes, back_jpeg: bytes, model: str, effort: str = "low",
              zustaende: dict | None = None, cfg: dict | None = None,
              sheets: tuple[bytes, bytes] | None = None) -> tuple[Erkennung, dict]:
    """Returns (parsed result, usage/model info). Raises RecognitionError."""
    extra = {}
    if model in FALLBACK_MODELS:
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    try:
        response = client.beta.messages.parse(
            model=model,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            system=system_prompt(zustaende, cfg),
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": "Seite 1 – Cover:"},
                    _image_block(cover_jpeg),
                    *_sheet_blocks(sheets, 0),
                    {"type": "text", "text": "Seite 2 – Rückseite:"},
                    _image_block(back_jpeg),
                    *_sheet_blocks(sheets, 1),
                    {"type": "text", "text": "Erfasse die Angaben zu diesem Comic."},
                ],
            }],
            output_format=Erkennung,
            **extra,
        )
    except anthropic.RateLimitError as e:
        raise RecognitionError(f"rate limited: {e}", retryable=True) from e
    except anthropic.InternalServerError as e:
        raise RecognitionError(f"Claude API error {e.status_code}", retryable=True) from e
    except anthropic.APIStatusError as e:
        raise RecognitionError(f"Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise RecognitionError(f"Claude API not reachable: {e}", retryable=True) from e

    if response.stop_reason == "refusal":
        raise RecognitionError("Claude declined the request (refusal)")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise RecognitionError(f"no structured result (stop_reason={response.stop_reason})", retryable=True)

    info = {
        "model": response.model,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }
    return response.parsed_output, info


def overall_confidence(e: Erkennung) -> float:
    """Copy is 'sicher' only if title, issue and publisher are all confidently read."""
    return round(min(e.titel.sicherheit, e.ausgabe.sicherheit, e.verlag.sicherheit), 3)


def classify(confidence: float, threshold: float) -> Literal["sicher", "nachkontrolle"]:
    return "sicher" if confidence >= threshold else "nachkontrolle"


_ROMAN = re.compile(r"M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})")
_ROMAN_VALUES = {"M": 1000, "D": 500, "C": 100, "L": 50, "X": 10, "V": 5, "I": 1}
_ISSUE_TOKEN = re.compile(r"\d+(?:/\d+)?|\b[IVXLCDM]+\b")


def _roman_to_int(numeral: str) -> int:
    total = 0
    for ch, nxt in zip(numeral, numeral[1:] + " "):
        value = _ROMAN_VALUES[ch]
        total += -value if nxt != " " and _ROMAN_VALUES[nxt] > value else value
    return total


def normalize_issue(value: str) -> str:
    """Reduce an issue to a plain number ("Grosser Sonderband II" -> "2", "Nr. 012" -> "12").

    Keeps year/issue ("1987/23") and "-" (no number). Ambiguous values (several or no
    numbers) are returned unchanged for the reviewer.
    """
    value = value.strip()
    tokens = [t for t in _ISSUE_TOKEN.findall(value) if t[0].isdigit() or _ROMAN.fullmatch(t)]
    if value in ("", "-") or len(tokens) != 1:
        return value
    token = tokens[0]
    if token[0].isdigit():
        return "/".join(str(int(part)) for part in token.split("/"))
    return str(_roman_to_int(token))


def to_proposal(e: Erkennung, cfg: dict) -> dict:
    """Flat dict for the review form."""
    def v(f: Feld) -> str:
        return (f.wert or "").strip()

    price = None
    try:
        price = float(v(e.coverpreis).replace(",", ".")) if v(e.coverpreis) else None
    except ValueError:
        price = None
    year = None
    if v(e.jahr)[:4].isdigit():
        year = int(v(e.jahr)[:4])
    return {
        "titel": v(e.titel),
        "untertitel": v(e.untertitel),
        "ausgabe": normalize_issue(v(e.ausgabe)),
        "verlag": v(e.verlag),
        "jahr": year,
        "sprache": v(e.sprache).lower(),
        "ean_isbn": "".join(ch for ch in v(e.ean_isbn) if ch.isdigit() or ch in "xX"),
        "coverpreis": price,
        "waehrung": v(e.waehrung).upper(),
        "format": v(e.format),
        "auffaelligkeiten": (e.auffaelligkeiten or "").strip(),
        "zustand_ki": e.zustand_empfehlung if e.zustand_empfehlung in (0, 1, 2, 3, 4) else None,
        "zustand_ki_begruendung": (e.zustand_begruendung or "").strip() if e.zustand_empfehlung in (0, 1, 2, 3, 4) else "",
        "ebay": ebay.vorschlag(e.model_dump(), v(e.sprache).lower(), cfg),
    }

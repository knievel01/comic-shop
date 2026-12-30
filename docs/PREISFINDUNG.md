# Preisfindung

Konfiguration: `config/pricing.yaml`. Code: `services/comic-helper/comic_helper/pricing.py`.

## Formel

```
Basis (Zustand 1) = Comicguide-Preis Z1
                    oder bei noch lieferbaren Titeln: Coverpreis × 0,6667
Preis             = Basis × Zustandsfaktor × Multiplikator (Vorgabe 1,0, nicht bei booklooker)
                    gerundet auf den nächstgelegenen Preis mit ,50 oder ,99 (mindestens 2,00 €)
Zustand 4         = immer 1,00 €
```

| Zustand | Bezeichnung | Faktor |
| --- | --- | --- |
| 0 | Neu | 1,5 |
| 1 | Neuwertig | 1,0 |
| 2 | Sehr gut | 0,75 |
| 3 | Gut | 0,5 |
| 4 | Akzeptabel | fest 1,00 € (ohne Multiplikator, Rundung und Mindestpreis) |

Die Werte gelten seit dem 30.12.2026 (Roman) bei jeder Quelle, auch beim Preiskatalog. Sie stehen klein auf den
Zustandskacheln. Beispiel: Z1 = 25,00 €, Zustand 2 → 25 × 0,75 = 18,75 € → **18,99 €**. Einen Aufschlag
je Quelle gibt es seit dem 23.12.2026 nicht mehr (vorher × 1,5 bei Comicguide, Coverpreis und `manuell`).

Nur ganze Stufen. Unvollständige Hefte („Zustand 5“) gehen nicht über den Shop.

**Sammelposten** (ADR-0012, mehrere gleiche Hefte mit Zustandsbereich): Der Preis je Heft ist der Mittelwert der
Preise aller Zustände im Bereich (`sammelposten.preisregel`, alternativ `schlechtester` oder `bester`).
Beispiel: Z1 = 10,00 €, Zustand 1–3 → (10 + 7,50 + 5) / 3 = 7,50 € → **7,50 €** je Heft.

**KI-Zustandsempfehlung:** Claude schlägt anhand der Bilder eine Stufe 0–4 mit kurzer Begründung vor
(Skala aus `pricing.yaml`). Das Formular zeigt sie an und markiert die Stufe, wählt sie aber nicht vor:
den Zustand legt die Fachkraft am Exemplar fest. Gespeichert als S3-Metadatum `ki-zustand`, damit sich
die Trefferquote später auswerten lässt.

## Ablauf im Formular

> **Preisquelle (ADR-0011):** Ein Auswahlfeld gibt es seit dem 30.12.2026 nicht mehr (Roman). Der Dienst erkennt die Quelle: Ist
> der Preis für Zustand 1 der eines Vorschlags, gilt dessen Quelle (`katalog`, `booklooker` = automatische Suche, `coverpreis`),
> sonst `manuell`. Ohne passenden Vorschlag schlägt die Fachkraft über die Links nach und trägt den Preis für Zustand 1 oder
> nur einen eigenen Endpreis ein. Kein automatischer Abruf: Booklooker sperrt Programme per `robots.txt`.
>
> **Preiskatalog (ADR-0011, ADR-0004):** Zuerst sucht der Dienst im gedruckten Comic-Preiskatalog 2027 (Aurora DSQL,
> Laden mit `scripts/katalog/laden.py`, siehe `docs/BETRIEB.md`). Ein Treffer füllt Z1 vor (Quelle `katalog`, Seite im Hinweis und in
> der Notiz); alle Treffer stehen zur Auswahl in der Preisbox, „Ansehen“ zeigt die ganze gedruckte Seite, der Eintrag
> gelb, weitere Treffer darauf hellblau markiert (`comic_helper/katalogbild.py`, Seiten hochladen: `scripts/katalog/seiten_hochladen.py`, siehe `docs/BETRIEB.md`). Erst ohne Treffer läuft die Websuche, und auch nur bei
> `marktpreis.automatisch: true`; seit dem 30.11.2026 steht er auf `false`: die Websuche läuft nur noch per Knopf.
> Der Katalog läuft in Produktion und in der Sandbox.
>
> **Abgleich mit dem Katalog** (`comic_helper/katalog.py`):
> - Der Serientitel wird unscharf verglichen, auch ohne Klammerzusatz („Batman“ findet „BATMAN (Panini)“).
> - Den Ausschlag geben dann: Unterreihe gegen den Untertitel, Jahrgang (aus „1987/23“ oder dem Jahr), Verlag (auch aus dem Klammerzusatz, „SIGURD (Hethke)“).
> - Sekundärliteratur und Sammelmappen kommen erst nach den Comics.
> - Hat eine Nummer mehrere Einträge (Auflagen, VC, Luxus), wird der günstigste vorgeschlagen. Der Hinweis nennt dann die Spanne („13 Einträge für Nr. 5: 8–400 €, bitte Auflage/Variante prüfen“), die Alternativen stehen darunter zur Auswahl.
> - **1. Auflage** (Roman, 30.12.2026): Nennt der Katalog einen Eintrag „1. Aufl.“ oder „Erstauflage“ (in der Zeile oder in der Überschrift darüber, Spalte `format`), ist er im Review blau mit dem Schild „1. Auflage“. Er wird nie vorausgewählt: Ist er der günstigste, bleibt der Preis leer. Der Klick darauf übernimmt nur den Preis. Titel und Beschreibung ändert allein die Checkbox „Als 1. Auflage kennzeichnen“ (nie automatisch angehakt, bei jeder Quelle möglich, ADR-0012).
> - „Bitte im Katalog prüfen“ erscheint nur bei echten Zweifeln aus der Einlesung: unbestätigter Preis, unlesbar, Nummer unlesbar, Serie prüfen.
>
> **Vom Katalog zählt nur Zustand 1** (Roman, 30.12.2026): Zustand 2 und 3 kommen wie bei jeder Quelle aus dem Prozentwert,
> nicht aus den eigenen Katalogspalten. Diese liegen meist tiefer (im Mittel 38 % und 19 % von Zustand 1).
>
> **Preis-Multiplikator** (Roman, 23./24.12.2026): Ein Teil der Preise ist zu niedrig. Im Review steht deshalb ein
> Faktor, den Sepp einstellt (Vorgabe 1,0; Grenzen und Quellen in `multiplikator`). Er bleibt im Browser gespeichert und gilt
> für die Quellen `katalog`, `coverpreis` und `manuell` (jeder von Hand eingetragene Preis), nicht für `booklooker`: Preis × Multiplikator, danach die Rundung. Beispiel: 6 € × 1,5 = 9 €, im Shop
> 8,99 €. Zustand 4 berührt er nicht. Artikel im Shop ändern ihren Preis nicht.
>
> **Eigener Endpreis** (Roman, 30.12.2026): Ein glatter Betrag ab 2 € wird um einen Cent gesenkt (18 → 17,99 €), alles andere
> bleibt wie eingegeben (18,50 €, 1 €). Er genügt allein, der Preis für Zustand 1 darf dann leer bleiben.
>
> **Automatischer Vorschlag (ADR-0011):** Bei der Erkennung sucht die Anthropic-Websuche gebrauchte
> Angebote bei Booklooker und ZVAB (der Dienst ruft die Seiten nicht selbst ab). Der **Median** der
> gefundenen Preise (ohne Versand, mindestens 2 Angebote) füllt Preis und Notiz vor.
> Die Notiz nennt Datum, alle Preise, Vorgehen und Links. Ändern geht jederzeit. Einen Knopf
> für die Suche gibt es seit dem 30.12.2026 nicht mehr (Roman). Schalter und Grenzen: `marktpreis` in `pricing.yaml`.
>
> **Suchprompt (`marktpreis.py`):** Er ist so gebaut, dass auch kleinere Modelle brauchbar liefern. Gemessen
> an acht Comics mit je einem Lauf: Mediane von Sonnet 5.5 weichen im Schnitt etwa 7 %, die von Haiku
> 5.5 etwa 10 % von Opus 5.5 ab (vorher 26 % und 29 %), bei 6 bis 8 statt 2 bis 3 Angeboten. Kern:
> erst den Bandtitel überlegen (Händler führen Bände nach Titel, nicht nach Nummer), kurze Suchanfragen
> ohne Operatoren, Trefferlisten ganz lesen, Verlag und Einzelband als feste Kriterien, nicht nach
> Preis auswählen, keine Zwischenschritte in der Antwort. Die Antwort wird auch dann gelesen, wenn
> ein Modell Text oder Codeblöcke um das JSON legt. Vergleichen: `scripts/preissuche-vergleich.py`.

- **Noch lieferbar:** Claude liest Coverpreis, Währung und Jahr. Ist der Preis in Euro und das Heft
  höchstens 3 Jahre alt (`coverpreis.max_alter_jahre`), ist Z1 mit Coverpreis × 2/3 vorausgefüllt,
  Quelle `coverpreis`. Alte DM-Preise werden nie verwendet.
- **Immer:** Direktlinks zu Comicguide, ZVAB, Booklooker und GCD mit Titel und Untertitel,
  auch bei Coverpreis-Vorschlag zur Kontrolle.
- **Alle anderen:** Die Fachkraft trägt den Preis für Zustand 1 oder nur einen eigenen Endpreis ein.
- ZVAB und Booklooker dienen nur der Plausibilitätsprüfung (Angebots-, keine Verkaufspreise).
- Der Endpreis wird live angezeigt und kann überschrieben werden (wird als `preis-ueberschrieben=ja` gespeichert).

Gespeichert werden als S3-Metadaten: `preis-basis-z1`, `preis-quelle`, `preis-faktor`,
`preis-multiplikator`, `preis-final`, dazu `zustand`.

## Nachjustieren

Nach den ersten 100 Verkäufen mit Sepp prüfen (Plan Phase 12). Daten:

Verkäufe stehen nur in Shopify (ADR-0025): Shopify-Admin → Bestellungen → Exportieren (CSV, Spalte
`Lineitem sku`). Die Preisdaten je Exemplar liegen in S3 und werden über die SKU zugeordnet (laufende Nummer, S3-Metadatum
`sku`; ältere Hefte tragen noch die lange SKU):

```bash
# alle Exemplare in aktiv/ mit SKU und Preisdaten (tab-getrennt), per SKU mit dem Bestellexport verbinden
aws s3api list-objects-v2 --bucket "$S3_BUCKET" --prefix aktiv/ --query 'Contents[?ends_with(Key, `.pdf`)].Key' --output text \
 | tr '\t' '\n' | while read k; do
     aws s3api head-object --bucket "$S3_BUCKET" --key "$k" \
       --query 'Metadata.[sku,titel,ausgabe,zustand,"preis-quelle","preis-basis-z1","preis-final"]' --output text
   done
```

Werte in `config/pricing.yaml` ändern, committen, `sudo comics-update --tags apps`.
Die Tests in `tests/test_pricing.py` beschreiben das Beispiel oben und müssen dann angepasst werden.

## Quellen und Rechtliches

| Quelle | Automatisch? | Nutzung |
| --- | --- | --- |
| Comicguide (Star Media) | Nein. Data Mining laut Impressum untersagt (§ 44b UrhG) | Direktlink. **Datenlizenz bei info@comicguide.de anfragen.** Mit Lizenz entfällt die manuelle Z1-Eingabe |
| ZVAB / AbeBooks | Unklar | Direktlink. Bei AbeBooks nach Such-API fragen |
| Booklooker | API nur für Verkäufer | Direktlink. Optional später zweiter Verkaufskanal |
| Ximilar | API, aber Preise aus eBay/Mercari/Rakuten | nicht für Preise verwenden |
| Comic-Preiskatalog 2027 (SR Verlag), gedruckt | Ja, einmal eingelesen (Nutzung geklärt am 29.11.2026) | Datenbank `katalog`, Vorschlag vor der Websuche |

Keine Comicguide-Texte oder -Bilder im Shop. Die Zustandsbeschreibungen in `pricing.yaml` sind
eigene Formulierungen, die Bilder eigene Scans.

## Erkennung: Vergleichstest (Phase 6.1)

1. 50 repräsentative Comics scannen (deutsch/US, alt/neu, Hefte/Alben).
2. `testdaten/vergleich.csv` anlegen (Format im Kopf von `scripts/vergleichstest.py`), Ximilar-Spalte
   über die Ximilar-Demo ausfüllen.
3. `python3 scripts/vergleichstest.py testdaten/vergleich.csv --model claude-opus-5-5`
   Lohnt sich auch mit `--model claude-sonnet-5-5` und `--model claude-haiku-5-5` für den Kostenvergleich.
4. Entscheidung (nur Claude / Hybrid) und Modell in `docs/PLAN.md` festhalten, `CLAUDE_MODEL` setzen,
   ggf. `konfidenz_schwelle` anpassen, sodass „sicher“ eingestufte Treffer praktisch immer stimmen.

Grobe Kosten je Scan (2 Bilder ≈ 5.500 Input-, ≈ 700 Output-Tokens, Listenpreise Okt. 2026):
Opus 5.5 ≈ 3,6 US-Cent (≈ 72 $/Monat bei 2.000 Scans), Sonnet 5.5 ≈ 1,8 Cent (≈ 36 $), Haiku 5.5 ≈ 0,1 Cent (≈ 2 $).
Die tatsächlichen Werte gibt der Vergleichstest aus.

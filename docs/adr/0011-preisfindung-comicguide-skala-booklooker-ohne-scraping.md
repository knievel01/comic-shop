# ADR-0011: Preisfindung: Comicguide-Skala, Booklooker-Marktpreis, kein Scraping

- **Status:** Akzeptiert
- **Datum:** 2026-10-27, konsolidiert 2026-11-13 (enthält frühere ADR-0017, ADR-0022, ADR-0028)

## Kontext
Der Inhaber nutzt Comicguide als Hauptquelle und schlägt ca. 50 % auf. Comicguide untersagt Data Mining
(§ 44b UrhG), eine Datenlizenz (Star Media) liegt nicht vor. Booklooker und ZVAB bieten keine Preis-API, ihre
`robots.txt` sperrt Programme. Ohne automatische Quelle bliebe pro Comic Handarbeit.

## Entscheidung
- **Skala:** Comicguide-Zustand 0–4 (ganze Stufen), 150 % / 100 % / 75 % / 50 % vom Preis für Zustand 1, Zustand 4
  immer 1 € (Roman, 30.12.2026; vorher 40 / 20 / 10 % und eigene Katalogpreise je Zustand). Das gilt für jede Quelle.
  Die Namen der Stufen sind die von eBay (Neu, Neuwertig, Sehr gut, Gut, Akzeptabel; Roman, 23.12.2026), damit Shop und
  eBay gleich heißen. Die KI benotet nur nach Ziffer und Beschreibung, ohne diese Namen.
  Preis = Basis Z1 × Zustandsfaktor, gerundet auf ,50/,99, Mindestpreis. Alle Werte nur in
  `config/pricing.yaml`, nirgends hart codiert. Gespeichert werden Quelle, Basis, Faktor, Endpreis, „überschrieben“.
- **Kein Aufschlag** (Roman, 23.12.2026): Der frühere Aufschlag je Quelle (1,5 für Comicguide, Coverpreis und `manuell`) ist
  entfallen, an seine Stelle tritt der Multiplikator. Metadatum `preis-aufschlag` gibt es nur bei älteren Heften.
- **Quelle ohne Auswahlfeld** (Roman, 30.12.2026): Der Dienst erkennt sie am Preis für Zustand 1. Entspricht er einem Vorschlag, gilt
  dessen Quelle (`katalog`, `booklooker` = automatische Suche, `coverpreis` = Coverpreis × 2/3, nur aktuelle Euro-Titel, nie DM),
  sonst `manuell`. Zum Nachschlagen genügen die Direktlinks, ein Beleg-Link ist nicht nötig. Ein eigener Endpreis genügt allein.
  Wird eine Comicguide-Lizenz oder offizielle API verfügbar, wird dieses ADR angepasst.
- **Preiskatalog zuerst:** Vor der Websuche sucht der comic-helper im gedruckten Comic-Preiskatalog (Ausgabe 2027,
  SR Verlag; Nutzung am 29.11.2026 geklärt), der als Referenzdaten in einer Datenbank liegt (ADR-0004). Ein Treffer
  füllt Z1 vor, Quelle `katalog`, Seitenangabe im Hinweis und in der Notiz; bis zu vier weitere
  Treffer sind im Formular anklickbar. Zum Nachsehen zeigt das Review die ganze gescannte Katalogseite mit markierten
  Treffern (Roman, 30.12.2026; vorher nur einen Ausschnitt): Die Seiten liegen nur im privaten S3-Bucket (`katalog/<jahr>/`), sichtbar nur im Review hinter der
  Anmeldung, nie im Shop, nie im Repo. Der Abgleich läuft unscharf über den Titel, dann Nummer, Unterreihe, Jahrgang,
  Verlag (`comic_helper/katalog.py`, Schwelle `katalog.mindest_aehnlichkeit`). Ohne `KATALOG_DSN` ist die Katalogsuche aus; in Produktion
  und Sandbox zeigt sie seit dem 30.11.2026 auf Aurora DSQL (ADR-0004).
- **1. Auflage** (Roman, 30.12.2026): Einträge, die der Katalog als 1. Auflage nennt, sind im Review blau markiert und nie
  vorausgewählt, weil ihr Preis ein Vielfaches betragen kann. Zur Erstauflage (eigener Artikel, ADR-0012) wird das Heft nur
  über eine Checkbox, unabhängig vom gewählten Preis: Die Angaben im Katalog sind dafür nicht vollständig genug, und die KI
  rät die Auflage nicht.
- **Multiplikator:** Preise aus Katalog, Comicguide, Coverpreis und `manuell` liegen teils zu niedrig. Die Fachkraft kann sie
  im Review mit einem Faktor anheben (Vorgabe 1,0). Ausnahme von „alle Werte nur in `pricing.yaml`“: Dort stehen Vorgabe
  und Grenzen (`multiplikator`), der aktuelle Wert liegt im Browser. Gespeichert wird er mit jedem Preis
  (`preis-multiplikator`), damit die Rechnung nachvollziehbar bleibt. Booklooker berührt er
  nicht, das sind schon Endkundenpreise (Roman, 24.12.2026).
- **Websuche nur ohne Katalogtreffer:** `marktpreis.automatisch` in `pricing.yaml`: `true` = automatisch, wenn der
  Katalog nichts liefert; `false` = keine Websuche (der Knopf dafür ist seit dem 30.12.2026 weg, Roman). Seit dem 30.11.2026 `false`, weil der
  Katalog in Produktion läuft.
- **Automatischer Vorschlag:** Die Anthropic-Websuche (auf `booklooker.de` und `zvab.com` beschränkt) liefert
  Fundstellen; der Dienst bildet den **Median** (mind. 2 Angebote) und schreibt alle Fundstellen mit Link in die Notiz. Claude
  rechnet nichts und schätzt nichts. Schlägt die Suche fehl, bleibt die Erkennung gültig. Die Fachkraft bestätigt
  oder überschreibt immer.
- **Kein Scraping:** Weder Comicguide noch Booklooker/ZVAB werden vom comic-helper oder n8n selbst abgerufen. Keine
  Comicguide-Texte oder -Bilder im Shop; Zustandstexte in eigenen Worten. Ebenso werden Klappentexte und Verlagstexte nicht übernommen (Inhaltstext, ADR-0010).
- Modell der Preissuche: Opus (`CLAUDE_MODEL`), siehe ADR-0010.

## Konsequenzen
- Preise beruhen auf Angeboten, nicht auf Verkaufspreisen; sie können über dem erzielbaren Preis liegen. Nachjustieren
  nach den ersten 100 Verkäufen über `pricing.yaml` und einen Shopify-Bestellexport (ADR-0025).
- Laufende KI-Kosten: etwa 0,29 $ je Comic mit Opus (Messung vom 04.11.2026, rund 580 $/Monat bei 2.000 Scans).
  Nach 4 Wochen Statistik prüfen; Sonnet (0,21 $, Ø 6 % Abweichung) ist die günstigere Alternative.
- Die Websuche muss in der Anthropic-Organisation aktiviert sein.

## Verworfene Alternativen
- Scraping oder eigener Abruf (rechtlich bzw. per `robots.txt` ausgeschlossen); eBay Browse API (eigenes Konto).
- Comicguide ohne Lizenz als Standard (Handarbeit je Exemplar); eigene Güteskala 1–5.
- Mittelwert statt Median (Fantasiepreise verzerren ihn); Sonnet/Haiku für die Suche (günstiger, ungenauer).

## Bezug
`config/pricing.yaml`, `comic_helper/pricing.py`, `marktpreis.py`, `docs/PREISFINDUNG.md`

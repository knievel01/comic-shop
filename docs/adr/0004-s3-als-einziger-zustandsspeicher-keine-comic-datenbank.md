# ADR-0004: S3 als einziger Zustandsspeicher, keine Comic-Datenbank

- **Status:** Akzeptiert
- **Datum:** 2026-10-27, konsolidiert 2026-11-13 (enthält frühere ADR-0014, ADR-0019, ADR-0024)

## Kontext
Alle Metadaten liegen am Bild in S3, es gibt keine eigene Comic-Datenbank. S3-Metadaten sind nachträglich nur
per `CopyObject` mit `MetadataDirective=REPLACE` änderbar und auf 2 KB begrenzt. Offene Review-Fälle dürfen
bei Neustarts nicht verloren gehen.

## Entscheidung
- Präfixe: `eingang/`, `aktiv/`, `bilder/`, `papierkorb/`, `skunummern/` (vergebene SKU-Nummern, ADR-0012), `katalog/` (Referenzdaten und Seitenbilder des Preiskatalogs, ADR-0011), `backup/`. Der Ort einer PDF ist ihr Lebenszyklus.
  `aktiv/` enthält auch bereits verkaufte Exemplare (ADR-0025).
- Arbeitsstatus in `eingang/` als **Objekt-Tag** `status` (`neu`, `in-arbeit`, `offen`, `fehler`, `bestaetigt`)
  und `ki` (`sicher`, `nachkontrolle`). Während der Erkennung zeigen die Tags `schritt` und `lauf` (n8n-Nummer) den
  Fortschritt; die Review-Oberfläche fragt sie ab.
- Veränderlicher Arbeitsstand (KI-Rohantwort, Entscheidung, Shopify-IDs, Läufe mit Token und Dauer) als Sidecar
  `<id>.json` neben der PDF; wandert beim Verschieben mit.
- Finale **Metadaten werden genau einmal** geschrieben: beim Verschieben nach `aktiv/` (REPLACE). Davor legt
  n8n die Shopify-Variante an, `finalize` verweigert ohne Shopify-IDs. Fehler bleiben auf `bestaetigt` und
  werden vom 15-Minuten-Lauf wiederholt.
- **Löschen verschiebt nach `papierkorb/`** (Tag `status=geloescht`), nie endgültig; nur für `offen` und `fehler`.
- Versioning an, alte Versionen nach 30 Tagen weg. Die n8n-Postgres-DB enthält keine Comic-Daten.
- **Ausnahme Referenzdaten (Preiskatalog, ADR-0011):** Die Preise des gedruckten Comic-Preiskatalogs liegen in einer
  Postgres-kompatiblen Datenbank `katalog`, abgeleitet aus `katalog/<jahr>/eintraege.csv` und jederzeit neu ladbar
  (`scripts/katalog/laden.py`). Sie enthält keine Exemplardaten. Seit dem 30.11.2026 liegt sie in Aurora DSQL
  (eu-central-1, `infra/aws-katalog`, Plan `docs/plaene/2026-11-30-katalog-dsql.md`) und wird von Produktion und Sandbox nur
  gelesen: kein Passwort, der comic-helper übernimmt die IAM-Rolle `comics-katalog-leser` und meldet sich mit einem
  Token als Datenbankrolle `katalog_leser` an. Der lokale Sandbox-Katalog bleibt als Rückfall. Das SQL bleibt
  Postgres-kompatibel (keine Erweiterungen, Blöcke zu 500 Zeilen, Index per `CREATE INDEX ASYNC`).
  Tabelle `eintrag`: eine Zeile je Heft (`nr`, aus der gedruckten Nummer beim Laden zerlegt, z. B. „1, 5-7“ → 4 Zeilen,
  „1930: 14, 16“ → Jahrgang 1930), dazu `nr_text` wie gedruckt und `pruefung` (ok oder Gründe wie
  `preis_unbestaetigt`, `nummer_unlesbar`, `serie_geerbt`). Die CSV bleibt eine Zeile je gedruckter Katalogzeile.

## Konsequenzen
- Kein Datenbankbetrieb für Comics; Zählungen und Statistik über Listings, Tags und Sidecars (bei ~40.000
  Objekten ok, bei deutlich mehr wäre ein Zwischenspeicher nötig).
- Abfragen über Metadaten sind teuer (HEAD je Objekt); Suche nach Exemplar über Schlüsselpräfix (ADR-0012, SKU).
- Ein Exemplar kann kurz in Shopify existieren, während die PDF noch in `eingang/` liegt (unkritisch).
- Je Erkennung einige zusätzliche Tag-Schreibvorgänge; bei den Mengen vernachlässigbar.
- `papierkorb/` wächst; eine Lifecycle-Regel ist ein späterer Schritt.

## Verworfene Alternativen
- Katalogpreise in S3-Metadaten oder als Datei im comic-helper (keine Abfragen über 40.000+ Zeilen, kein SQL zum Nachsehen).
- Eigene Datenbank (widerspricht dem Zielbild); Status nur in n8n-Wait-Ausführungen (unsichtbar, an n8n gebunden).
- Metadaten vor Shopify schreiben und die Variant-ID nachtragen (doppelte Schreibvorgänge).
- Fortschritt über die n8n-REST-API oder WebSockets (weiterer Schlüssel, kennt die Dienst-Schritte nicht).

## Bezug
`services/comic-helper/comic_helper/storage.py`, `docs/ARCHITEKTUR.md` (Zustandstabelle)

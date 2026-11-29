# ADR-0012: Shopify-Anbindung: Variante je Exemplar, Sammelposten, Dev-Dashboard-App

- **Status:** Akzeptiert; offen: Zustand als Produktoption oder als eigenes Produkt (E4 in `docs/GO-LIVE.md`)
- **Datum:** 2026-10-27, konsolidiert 2026-11-13 (enthält frühere ADR-0013, ADR-0021, ADR-0026)

## Kontext
Shopify ist Quelle der Wahrheit für den Bestand; jedes physische Exemplar wird einzeln verkauft. Viele Hefte liegen
aber 20- oder 100-mal vor, jedes einzeln zu scannen kostet zu viel Zeit. Shopify erlaubt seit 1.1.2026 keine neuen
benutzerdefinierten Apps im Shop-Admin mehr; neue Apps entstehen im Dev Dashboard und haben keinen festen Token.

## Entscheidung
- **Modell:** Ein Produkt je Titel + Ausgabe + Verlag (Handle aus diesen Teilen). Optionen `Zustand` und `Exemplar`
  (a, b, c …); jede Variante Menge 1 und eigene SKU. Anlegen idempotent: erst SKU-Suche, dann Handle, sonst neu.
  Verkaufte Varianten bleiben mit Bestand 0 stehen. Bilder sind die eigenen Scans.
- **SKU** = `cmx-` + laufende Nummer ab 11000, z. B. `cmx-11000` (`config/pricing.yaml`, `sku.praefix`/`sku.nummer_start`; das Präfix trennt
  Comics von anderen Artikeln des Shops), eindeutig, vergeben beim Bestätigen im
  Review. Die Nummer wird in S3 als Objekt `skunummern/<8-stellig>` belegt (Inhalt: Exemplar-ID, angelegt mit
  If-None-Match): atomar ohne Datenbank, und zugleich die Rückwärtssuche Nummer → Exemplar. Erneutes Bestätigen nach
  „Zurückholen“ behält die Nummer; Lücken (Absturz, bevor die Nummer gespeichert ist) sind möglich. Die Kurz-ID
  (12 Hex-Stellen der UUID) steht weiter in den S3-Metadaten (`kurz-id`) und erlaubt, die PDF per Präfix zu finden. Vor
  der Nummer bestätigte Exemplare behalten ihre lange SKU `<titel>-<ausgabe>-z<zustand>-<kurz-id>`.
- **Lagerposition:** Pflichtfeld im Review (Freitext, höchstens 60 Zeichen, z. B. `Regal1/Fach2`), je Variante im
  Metafeld `comic.lagerposition` (Typ Einzeiliger Text, Definition einmalig mit `python -m comic_helper.shopify_setup`).
  Der Browser merkt sich den zuletzt eingegebenen Wert, bis ihn jemand ändert. Bei Sammelposten gilt eine Position.
- **Sammelposten:** Anzahl > 1, fotografiert wird ein Beispielheft. Gewählt wird ein lückenloser Zustandsbereich
  (1 und 3 → 1–3). Ein Preis je Heft aus dem **Mittelwert** der Zustandsfaktoren (`sammelposten.preisregel`,
  überschreibbar). In Shopify eine Variante mit Bestand = Anzahl und Optionswert „Sammelposten · Zustand 1–3“;
  die Produktbeschreibung erklärt das einmal („nie schlechter als …, Bilder zeigen ein Beispielexemplar“).
  SKU mit Bereich: `asterix-12-z1-3-…`. S3: ein Scan, ein Objekt in `aktiv/`, Metadatum `anzahl`.
- **Anbindung:** App `comic-helper` im Dev Dashboard (`write_products`, `write_inventory`, `read_orders`,
  `read_locations`, `read_publications`). Der Dienst holt sich den 24-Stunden-Token selbst per `client_credentials`
  (Client-ID und -Schlüssel, nur in `comics.env`, ADR-0003), cacht ihn und holt ihn bei 401 neu.
  `SHOPIFY_ADMIN_TOKEN` bleibt für eine ältere App möglich.
- **Inhaltstext:** ein kurzer Text je Produkt im Metafeld `comic.inhalt` (mehrzeiliger Text, Definition mit
  Storefront-Zugriff „lesen“). Er wird nur gesetzt, wenn das Produkt noch keinen hat (Handtexte bleiben); die
  Beschreibung bleibt unberührt, weil eBay sie liest. Ein Fehler beim Metafeld bricht das Anlegen nicht ab.
- **Freigabe:** Produkte werden in der ersten Woche nach dem Go-Live als Entwurf angelegt (`shopify.produkt_status:
  DRAFT`) und von Hand freigeschaltet, danach `ACTIVE` (Änderung zuerst in der Sandbox, ADR-0027).

## Konsequenzen
- Shopify-Limit von 2.048 Varianten und 3 Optionen je Produkt reicht. Eine Umstellung von Option auf Produkt je
  Zustand betrifft nur `comic_helper/shopify.py`.
- Client-Credentials funktionieren nur, wenn App und Shop zur selben Shopify-Organisation gehören (hier erfüllt).
  `read_orders` gibt der App Zugriff auf Kundendaten; ohne Verkaufs-Workflow könnte der Bereich entfallen (ADR-0025).
- Bei Sammelposten passen Bild und Heft nicht eins zu eins zusammen. Der Mittelwert-Preis macht ein Z3-Heft aus dem
  Posten teurer als einzeln, ein Z1-Heft billiger. Weitere Hefte desselben Titels ergeben einen neuen Posten; ein
  bestehender Bestand wird nicht automatisch erhöht. Tagesmail und Statistik zählen Scans, nicht Hefte.
- Die SKU sagt nichts mehr über Titel und Zustand; die Zuordnung läuft über `skunummern/` und die S3-Metadaten.

## Verworfene Alternativen
- Ein Produkt je Zustand; Mengen statt Einzelvarianten (Bild ↔ Exemplar nicht mehr zuordenbar).
- Je Zustand eine Variante mit eigener Menge im Sammelposten (jedes Heft müsste begutachtet werden); Preis nach dem
  schlechtesten Zustand (kundenfreundlich, nicht gewählt).
- SKU mit Mapping-Tabelle (bräuchte Datenbank); Token von Hand kopieren (läuft nach 24 Stunden ab);
  Entwicklungsshop über ein Partner-Konto (für den PoC abgewählt).

## Bezug
`comic_helper/shopify.py`, `config.py`, `pricing.py`, `config/pricing.yaml`, `docs/SHOPIFY-EINRICHTUNG.md`,
`docs/SCANNEN-UND-BESTAETIGEN.md`

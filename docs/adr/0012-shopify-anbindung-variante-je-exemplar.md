# ADR-0012: Shopify-Anbindung: Variante je Titel und Zustand mit Menge, Sammelposten, Dev-Dashboard-App

- **Status:** Akzeptiert; offen: Zustand als Produktoption oder als eigenes Produkt (E4 in `docs/GO-LIVE.md`)
- **Datum:** 2026-10-27, konsolidiert 2026-11-13 (enthält frühere ADR-0013, ADR-0021, ADR-0026); Modell geändert
  2026-11-30: Menge statt „Variante je Exemplar“ (Roman). Der Dateiname behält „je-exemplar“, damit die Verweise stimmen.

## Kontext
Shopify ist Quelle der Wahrheit für den Bestand. Viele Hefte liegen 20- oder 200-mal vor, jedes einzeln zu scannen
kostet zu viel Zeit. **Es wird deshalb nicht jedes Heft einzeln gescannt:** Ein Beispielheft wird erfasst und seine
Anzahl hochgezählt. (Bis 30.11.2026 stand hier „jedes physische Exemplar wird einzeln verkauft“, mit einer Variante und
einer Option „Exemplar“ a, b, c je Heft. Das entsprach nicht dem Vorgehen im Laden.) Shopify erlaubt seit 1.1.2026 keine neuen
benutzerdefinierten Apps im Shop-Admin mehr; neue Apps entstehen im Dev Dashboard und haben keinen festen Token.

## Entscheidung
- **Modell:** Ein Produkt je Titel + Ausgabe + Verlag (Handle aus diesen Teilen), **eine** Option `Zustand`
  („2 – gut“, oder bei mehreren Zuständen „Sammelposten · Zustand 1–3“). Eine Variante je Zustandswert, **Menge = Anzahl**:
  200 Micky Maus derselben Ausgabe im Zustand 2 sind eine Variante mit Menge 200, die Option `Exemplar` gibt es nicht
  mehr. Wird dasselbe Heft im selben Zustand erneut erfasst, zählt der Dienst die Menge hoch
  (`inventoryAdjustQuantities`, `@idempotent` mit der Exemplar-ID als Schlüssel, seit API 2026-04 Pflicht): eine
  Wiederholung zählt so nicht doppelt. Preis, Bilder und SKU der Variante bleiben; ein abweichender neuer Preis steht
  nur im Sidecar (`shopify.preis_abweichend`) und im Log, Preise ändert man danach in Shopify. Anlegen idempotent: erst
  SKU-Suche (Wiederholung nach dem Anlegen), dann Handle und Zustand, sonst neu. Alle Shopify-Aufrufe laufen nacheinander
  (Lock im Dienst), sonst legen zwei gleichzeitig bestätigte Hefte eines neuen Titels zwei Produkte an. Verkaufte
  Varianten bleiben mit Bestand 0 stehen. Bilder sind die des ersten Scans und zeigen ein Beispielexemplar (so steht es
  in der Beschreibung). Produkte mit der alten Option `Exemplar` bedient der Dienst nicht mehr, sie werden in Shopify
  gelöscht.
- **SKU** = `cmx-` + laufende Nummer ab 11000, z. B. `cmx-11000` (`config/pricing.yaml`, `sku.praefix`/`sku.nummer_start`; das Präfix trennt
  Comics von anderen Artikeln des Shops), eindeutig, vergeben beim Bestätigen im
  Review (die Variante trägt die Nummer ihres ersten Scans; die Nummer eines später hinzugezählten Hefts bleibt
  ungenutzt, das Sidecar nennt die Variante, in die es gezählt wurde). Die Nummer wird in S3 als Objekt `skunummern/<8-stellig>` belegt (Inhalt: Exemplar-ID, angelegt mit
  If-None-Match): atomar ohne Datenbank, und zugleich die Rückwärtssuche Nummer → Exemplar. Erneutes Bestätigen nach
  „Zurückholen“ behält die Nummer; Lücken (Absturz, bevor die Nummer gespeichert ist) sind möglich. Die Kurz-ID
  (12 Hex-Stellen der UUID) steht weiter in den S3-Metadaten (`kurz-id`) und erlaubt, die PDF per Präfix zu finden. Vor
  der Nummer bestätigte Exemplare behalten ihre lange SKU `<titel>-<ausgabe>-z<zustand>-<kurz-id>`.
- **Lagerposition:** Pflichtfeld im Review (Freitext, höchstens 60 Zeichen, z. B. `Regal1/Fach2`), je Variante im
  Metafeld `comic.lagerposition` (Typ Einzeiliger Text, Definition einmalig mit `python -m comic_helper.shopify_setup`).
  Der Browser merkt sich den zuletzt eingegebenen Wert, bis ihn jemand ändert. Liegen weitere Hefte einer Variante an
  einem anderen Ort, wird die Position mit „; “ angehängt (nicht doppelt); über 60 Zeichen bricht der Dienst mit einem
  Hinweis ab, das Heft lässt sich mit „Zurückholen“ korrigieren.
- **Sammelposten:** nur noch für **mehrere Zustände** in einem Posten: Anzahl > 1, fotografiert wird ein Beispielheft.
  Gewählt wird ein lückenloser Zustandsbereich (1 und 3 → 1–3). Eine Anzahl mit einem Zustand ist ein normaler Bestand. Ein Preis je Heft aus dem **Mittelwert** der Zustandsfaktoren (`sammelposten.preisregel`,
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
- Bild und Heft passen nicht eins zu eins zusammen: Die Bilder zeigen ein Beispielexemplar. Ein Verkauf lässt sich
  keinem einzelnen Heft mehr zuordnen; die SKU führt nur zum ersten Scan der Variante. Beim Sammelposten macht der
  Mittelwert-Preis ein Z3-Heft teurer als einzeln, ein Z1-Heft billiger. Tagesmail und Statistik zählen Scans, nicht Hefte.
- Die SKU sagt nichts mehr über Titel und Zustand; die Zuordnung läuft über `skunummern/` und die S3-Metadaten. Bei
  gleichen Heften bleiben Nummern ungenutzt (Lücken sind erlaubt). Ein Preis, der beim Zusammenzählen abweicht, ändert
  den Preis der Variante nicht.
- Variante je Titel und Zustand hält die Zahl der Varianten klein (Limit 2.048 je Produkt).

## Verworfene Alternativen
- Eine Variante je Exemplar mit Menge 1 und Option „Exemplar“ a, b, c (Modell bis 30.11.2026): bei 200 Heften 200
  Varianten und 200 Scans, wie es im Laden nicht läuft.
- Ein Produkt je Zustand (Option auf Produkte verteilt, offen in `docs/GO-LIVE.md` E4).
- Je Zustand eine Variante mit eigener Menge im Sammelposten (jedes Heft müsste begutachtet werden); Preis nach dem
  schlechtesten Zustand (kundenfreundlich, nicht gewählt).
- SKU mit Mapping-Tabelle (bräuchte Datenbank); Token von Hand kopieren (läuft nach 24 Stunden ab);
  Entwicklungsshop über ein Partner-Konto (für den PoC abgewählt).

## Bezug
`comic_helper/shopify.py`, `config.py`, `pricing.py`, `config/pricing.yaml`, `docs/SHOPIFY-EINRICHTUNG.md`,
`docs/SCANNEN-UND-BESTAETIGEN.md`

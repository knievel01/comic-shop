# Shopify: Menge hochzählen statt „Exemplar a, b, c“ (ADR-0012)

> **Für ausführende Agenten:** Arbeit im Worktree `scratchpad/wt-katalog` (Branch `katalog-lokal`, Stand `3c27b83`, `git fetch && git reset --hard origin/main` vorweg). Tests zuerst (erst rot, dann grün), danach Commit; pushen nur nach Romans OK. Dieser Plan kommt als `docs/plaene/2026-11-30-menge-statt-exemplar.md` ins Repo.

## Context

Der Code legt für **jedes** Heft eine eigene Shopify-Variante mit Menge 1 an. Sie unterscheiden sich durch die zweite Produktoption „Exemplar“ (a, b, c …). Das entspricht nicht mehr dem Vorgehen: Roman scannt nicht jedes Heft einzeln. Hat der Laden 200 Micky Maus in derselben Ausgabe und im Zustand 2, gibt es **eine** Variante, und ihre Anzahl wird hochgezählt. Aufgefallen ist es an „Exemplar: a“ beim Test-Produkt in Shopify. Ziel: Die Exemplar-Option entfällt, die Menge wird zusammengeführt, und ADR-0012 beschreibt das neue Modell.

Romans Entscheidungen (30.11.2026): Beim Zusammenführen **bleibt der bisherige Preis**, und die **Lagerposition wird angehängt**, wenn sie abweicht.

## Neues Modell

- **Ein Produkt** je Titel + Ausgabe + Verlag (Handle wie bisher). **Eine Option „Zustand“**: einzelne Stufe („2 – gut“) oder Bereich („Sammelposten · Zustand 1–3“, nur bei mehreren Zuständen). Eine Anzahl größer 1 mit **einem** Zustand ist **kein** Sammelposten mehr, die Variante heißt „2 – gut“.
- **Variante = (Produkt, Zustandswert), Menge = Anzahl.** Gibt es sie schon, zählt `inventoryAdjustQuantities` die Anzahl der neuen Erfassung dazu. Sonst entsteht eine neue Variante mit Menge = Anzahl.
- **Beim Zusammenführen:** Preis, Bilder und SKU der bestehenden Variante bleiben. Die Lagerposition wird mit `; ` angehängt, wenn sie nicht schon darin steht (Metafeld, höchstens 60 Zeichen, sonst Fehler mit Hinweis). Ein abweichender neuer Preis steht im Sidecar (`shopify.preis_abweichend`) und im Log.
- **Doppelzählung ausgeschlossen:** Die Mutation läuft mit `@idempotent(key: <Exemplar-ID>)`. Seit API 2026-04 ist der Schlüssel Pflicht, die Sandbox nutzt 2026-07. Ein Wiederholungslauf (n8n-Retry, Absturz vor dem Speichern des Sidecars) zählt so nur einmal.
- **Gleichzeitige Bestätigungen:** `to_shopify` läuft unter einem Prozess-Lock (`threading.Lock`; der comic-helper hat ein Replikat und einen Worker). Sonst legen zwei gleichzeitig bestätigte Hefte desselben neuen Titels zwei Produkte an (Handle „-1“). Das ist jetzt wahrscheinlicher, weil man gleiche Hefte hintereinander erfasst.
- **SKU:** Die Variante trägt die Nummer ihrer ersten Erfassung. Die Nummer, die ein späteres Heft beim Bestätigen bekommt, bleibt ungenutzt (Lücken sind laut ADR erlaubt). Das Sidecar des späteren Hefts nennt Variante und SKU, unter der es gezählt wurde.
- **Beschreibung:** Der Satz „Einzelne Exemplare haben wir selbst gescannt: Die Bilder zeigen genau das Heft, das Sie erhalten.“ ist falsch und wird ersetzt durch „Die Bilder zeigen ein Beispielexemplar; Ihr Heft kann davon leicht abweichen.“ Der Absatz „Sammelposten:“ bleibt nur für Zustandsbereiche. Bildbeschriftung immer „Beispielexemplar“.
- **Alte Produkte:** Produkte mit der Option „Exemplar“ (die Test-Hefte der Sandbox und alte Dummies, ADR-0012 sieht ihr Löschen schon vor) werden nicht mehr bedient. `add_copy` bricht mit klarer Meldung ab, statt zu raten („Produkt X hat noch die Option Exemplar, bitte in Shopify löschen“).

## Dateien

- `services/comic-helper/comic_helper/shopify.py` (Kern): `exemplar_label`/`next_exemplar` und die Option „Exemplar“ entfallen, `VariantResult` verliert `exemplar` und bekommt `zusammengefuehrt: bool`. Neue Abfragen: `inventoryItem { id }` und das Metafeld `comic.lagerposition` je Variante in `PRODUCT_BY_HANDLE`/`FIND_VARIANT`. Neue Mutation `INVENTORY_ADD` mit `@idempotent`. `add_copy` sucht erst die eigene SKU (Wiederholung nach Anlegen), dann Produkt und Variante, dann Zusammenführen oder Anlegen. `description_html` und `lot_paragraph` wie oben. Neue Hilfsfunktion `merge_lagerposition(aktuell, neu) -> str`.
- `services/comic-helper/comic_helper/app.py`: `to_shopify` unter `_SHOP_LOCK`, Sidecar `shopify` bekommt `zusammengefuehrt` statt `exemplar`.
- `services/comic-helper/comic_helper/templates/review.html`: Hinweis unter „Anzahl“ und Vorschau-Text. „Sammelposten“ nur bei mehreren Zuständen, bei einem Zustand „n Stück in Zustand X“.
- `services/comic-helper/tests/test_flow.py`: Shopify-Fake um `inventoryAdjustQuantities` (mit Idempotenzschlüssel), `inventoryItem` und Lagerposition-Metafeld je Variante erweitern. Bestehende Tests anpassen (siehe unten).
- Doku: ADR-0012 (Titel, Kontext, Entscheidung, Verworfenes, Konsequenzen; Dateiname bleibt wegen der Links), `docs/adr/README.md`, `docs/ARCHITEKTUR.md` (Menge = Anzahl), `docs/SCANNEN-UND-BESTAETIGEN.md` (Anzahl, Sammelposten nur bei Bereich, SKU-Lücken), `docs/BETRIEB.md` (Abnahme: Bestand = Anzahl), `README.md`, `future-improvements/002-comic-theme-fuer-shopify.md` (Option „Exemplar“ entfällt, Bilder sind Beispiele).

## ADR-0012 (Inhalt der Änderung)

Neu festgehalten: Nicht jedes Heft wird einzeln gescannt. Gleiche Hefte (Titel, Ausgabe, Verlag, Zustand) sind **eine** Variante mit Menge. Ein weiterer Scan zählt die Menge hoch; Preis, Bilder, SKU und Lagerort-Hauptwert bleiben, die Lagerposition wird ergänzt. Verworfen: Variante je Exemplar mit Menge 1 und Option „Exemplar“ (Bild zu Heft nicht mehr zuordenbar, bei 200 Heften 200 Varianten, Shopify-Limit 2.048 je Produkt). Konsequenzen: Ein Verkauf lässt sich keinem einzelnen Heft zuordnen, die SKU führt nur zum ersten Scan, Nummern späterer Scans bleiben ungenutzt, Preis ändert man danach von Hand in Shopify. Ein Satz zum Zeitpunkt: früher „Variante je Exemplar“ (bis 30.11.2026).

## Tests (erst rot)

Anpassen: `test_full_lifecycle` (kein `exemplar`-Wert), `test_second_copy_gets_next_exemplar_letter` (wird zu Zusammenführen), `test_lot_*`, `test_lagerposition_wird_auch_bei_vorhandener_variante_geschrieben`, `test_weiteres_exemplar_ueberschreibt_vorhandenen_inhalt_nicht`.

Neu:
1. Erstes Heft: Produkt hat nur die Option „Zustand“, Menge = Anzahl.
2. Zweites Heft, gleicher Zustand: eine Variante, Menge zählt, Preis unverändert, `created` ist falsch, `zusammengefuehrt` ist wahr.
3. Anderer Zustand: neue Variante im selben Produkt.
4. Anzahl 200 mit einem Zustand: Name „2 – gut“, Menge 200, kein Sammelposten-Absatz. Mit Bereich 1–3: Name und Absatz wie bisher.
5. Wiederholung desselben Hefts (gleicher Schlüssel): Menge wird nur einmal erhöht.
6. Lagerposition: abweichend wird angehängt, gleiche nicht doppelt, über 60 Zeichen gibt eine klare Fehlermeldung.
7. Produkt mit der alten Option „Exemplar“ ergibt eine klare Fehlermeldung.
8. `to_shopify` hält den Lock, während `add_copy` läuft.
9. Beschreibung enthält den alten Satz nicht mehr.

## Prüfung

- `cd services/comic-helper && python -m pytest -q` und `python -m pytest -q scripts/katalog services/comic-pedal` alle grün.
- Sandbox neu bauen (`scripts/sandbox-orbstack.sh up`) und gegen den echten Shop prüfen (Entwurf, `cmx-sbx-`): ein Testheft zweimal anlegen (Anzahl 3, dann 2) und in Shopify lesen. Erwartet sind **eine** Variante mit Menge 5, eine Wiederholung mit demselben Schlüssel zählt nicht doppelt, die Lagerposition steht richtig.
- **Aufräumen im Shop (Romans OK nötig):** das Test-Produkt „Ausser Dienst (Reprodukt)“ mit der alten Option und das neue Testprodukt löschen. Löschen mache ich nur mit seiner ausdrücklichen Bestätigung.
- Commit lokal, Push und Rollout im Laden erst nach seinem OK. Die Sandbox ist wie immer der erste Test (ADR-0027).

## Nicht enthalten

Preise von Hand ändern bleibt in Shopify. Kein Umbau der SKU-Vergabe (Lücken bleiben). Kein Migrationsskript für alte Produkte, sie werden gelöscht.

## Zu prüfen bei der Umsetzung

Die Doku von `inventoryAdjustQuantities` mit `@idempotent` in API 2026-07: genaue Syntax und wie lange ein Schlüssel gilt. Shopify nennt bisher nur, dass der Schlüssel seit 2026-04 Pflicht ist.

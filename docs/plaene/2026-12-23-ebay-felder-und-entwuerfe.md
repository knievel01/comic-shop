# eBay-Felder, ein Artikel je Zustand, Anlage als Entwurf (ADR-0012)

> **Für ausführende Agenten:** Umsetzung Aufgabe für Aufgabe mit superpowers:executing-plans oder
> superpowers:subagent-driven-development. Tests zuerst (erst rot, dann grün), Commits direkt auf `main`, keine PRs.
> **Jede Änderung in Shopify braucht vorher eine Erklärung und Romans OK für genau diesen Schritt.**

**Ziel:** Der Comic Helper legt jedes bestätigte Heft als Entwurf mit Tag `ebay-pending` und vollständigen
`ebay.*`-Metafeldern an, mit genau einer Variante. Danach werden die schon gescannten Comics im Shop angeglichen.
Dazu bekommt das Review einen Multiplikator für zu niedrige Katalogpreise.

**Vorgehen:** Ein neues Modul `ebay.py` baut aus den im Review bestätigten Angaben die Metafelder. Sie gehen direkt im
`productCreate` mit, ein Artikel ohne eBay-Daten kann so nicht entstehen. Zuordnungen und Längen stehen in
`config/pricing.yaml`. Was nicht auf dem Heft steht (Figuren, Zeichner, Genre), schlägt die Erkennung vor, und das
Review bestätigt es.

**Technik:** Python/FastAPI, Shopify Admin GraphQL 2026-07.

**Nicht Teil dieses Plans:** die Übertragung zu eBay. Der Plan endet bei Entwürfen mit `ebay-pending` in Shopify.

**Vorgabe:** Romans Nachrichten vom 23.12.2026 mit Sebastians Vorgaben, ergänzt um Preis-Multiplikator und
Herkunft-Vorgabe „Deutsch“. Alle Werte daraus stehen unten.

## Ist-Stand (am 23.12.2026 nur lesend geprüft)

- Die Metafeld-Definitionen `ebay.*` gibt es im Shop schon. Neue sind nicht nötig.
- **Lucky Luke 45** (`cmx-11000`) ist bereits von Hand befüllt und dient als Formatvorlage. Zustand 2 steht dort auf
  5000/Gut und wird nach der neuen Tabelle 4000/Sehr gut.
- Die Kollektion enthält 12 Produkte. 10 davon stammen vom Comic Helper: `cmx-11000` bis `cmx-11008` (aktiv) und
  `cmx-sbx-11001` (Entwurf aus der Sandbox). **Unangetastet bleiben** der Lucky-Luke-Auswahlartikel (Variantenartikel mit
  laufendem eBay-Angebot) und „LTB Band 100 Disney TEST 1“ (von Hand angelegt).
- Für das Format der Metafelder ist Lucky Luke 45 maßgeblich.

## Entscheidungen (Roman, 23.12.2026)

- Die 9 aktiven Comics werden ebenfalls auf Entwurf gesetzt. Bis zur Freigabe sind sie nicht im Onlineshop.
- Die Option „Zustand“ bleibt am Artikel, auch wenn es immer nur eine Variante gibt. Das ersetzt Punkt 2 der Vorgabe
  („keine Variantenoption“). Die Beschreibung bekommt keine Zustandszeile, der Headless-Shop bleibt unverändert.
- Der eBay-Untertitel (`ebay.subtitle`) bleibt leer, die Grenze von 55 Zeichen braucht deshalb keinen Code.
- Der Multiplikator gilt nur für Katalogpreise (Quelle `katalog`).
- Punkt 4 fehlt in der Vorgabe nicht.

## Feste Vorgaben

- Zustand → eBay: 0 → 1000 Neu, 1 → 2750 Neuwertig, 2 → 4000 Sehr gut, 3 → 5000 Gut, 4 → 6000 Akzeptabel.
  Bei einem Bereich (1–2) zählt der schlechtere Zustand (2).
- Höchstlängen: Titel 80, Untertitel 55, SKU 50, Merkmal-Name 65, Merkmal-Wert 65, Zustandsbeschreibung 1.000,
  Beschreibung inkl. HTML 500.000.
- Kategorie 259104 (Amerikanische Comics): US-Comics, Disney, LTB, Manga. Kategorie 121889: europäische Comics.
- Herkunft nicht sicher erkannt: Vorgabe **Deutsch** (Kategorie 121889, Comic-Tradition Deutsch), im Review änderbar.
- Preis-Multiplikator: im Review einstellbar, Vorgabe 1,0, im Browser gespeichert.
- Auflagennummer nie setzen. Ursprungsland „Deutschland“ nur bei Sprache `de` (Auslegung von „sofern zutreffend“),
  im Review änderbar. Unklare Angaben bleiben leer.
- Bewertung, Bewertungsexperte und Zertifikationsnummer bleiben leer, sie gelten nur für professionell bewertete Hefte.
- Neue Artikel: Status `DRAFT`, Tag `ebay-pending`, Option „Zustand“ mit genau einem Wert.
- Geschäftswerte nur in `config/pricing.yaml` (ADR-0011). Erst Sandbox, dann Comic-Rechner (ADR-0027).

**Konflikt mit ADR-0012:** Das ADR führt mehrere Zustände eines Hefts als Varianten **eines** Produkts und hat „Produkt je
Zustand“ verworfen (offen als E4 in `docs/GO-LIVE.md`). Die eBay-Felder für den Zustand hängen aber am Produkt und fassen
nur einen Wert. Deshalb gilt künftig: ein Produkt je Heft **und** Zustand. Dasselbe Heft in Zustand 1 und 2 sind zwei
Artikel, gleiches Heft im gleichen Zustand zählt weiterhin die Menge hoch. Aufgabe 4 ändert das ADR im selben Commit.

**Konflikt mit ADR-0011:** Dort ist der Katalogpreis der Endpreis, und alle Preiswerte stehen nur in `pricing.yaml`. Der
Multiplikator ist die Ausnahme: Vorgabe und Grenzen stehen in `pricing.yaml`, den aktuellen Wert stellt Sepp im Browser
ein. Aufgabe 3 ändert das ADR im selben Commit.

## Worauf besonders zu achten ist

1. Absturz zwischen Produkt- und Variantenanlage: Die Wiederholung findet ein Produkt ohne SKU und muss es fertig
   anlegen, nicht die Menge auf eine Variante ohne Preis buchen. (Aufgabe 4)
2. Hefte, die beim Rollout schon bestätigt, aber noch nicht im Shop sind, haben keine eBay-Angaben: klare Meldung mit
   „Zurückholen“, kein halber Artikel. (Aufgabe 4)
3. Titel über 80 Zeichen: erst den Verlag weglassen, dann an der Wortgrenze kürzen. (Aufgabe 1 und 4)
4. Angleichung bricht mittendrin ab: Ein zweiter Lauf macht weiter, ohne etwas doppelt zu tun. (Aufgabe 6)
5. Vorschau im Browser und Preis auf dem Server müssen mit Multiplikator gleich sein, auch bei Eingabe „1,5“ mit Komma
   und bei einem unbrauchbaren gespeicherten Wert. (Aufgabe 3)

---

### Aufgabe 1: Konfiguration und Modul `ebay.py`

**Dateien:** `config/pricing.yaml`, neu `services/comic-helper/comic_helper/ebay.py`, neu `services/comic-helper/tests/test_ebay.py`

**Liefert:**
- `kuerzen(text: str, max_zeichen: int) -> str`: kürzt an der Wortgrenze; ein einzelnes zu langes Wort wird hart gekürzt.
- `merkmale(d: dict, cfg: dict) -> dict[str, list[str]]`
- `metafelder(d: dict, zustaende: Sequence[int], cfg: dict) -> list[dict]`: `namespace`/`key`/`type`/`value` für
  `category_id`, `category_name`, `item_specifics` (json), `condition_id` (number_integer), `condition_name`,
  `condition_description` (multi_line_text_field). `ValueError`, wenn `d["ebay"]["herkunft"]` fehlt oder unbekannt ist.

`d` ist die `entscheidung` aus dem Sidecar, neu mit
`d["ebay"] = {herkunft, charaktere[], zeichner_autor[], genres[], superheldenteams[], ursprungsland}`.

- [x] **1. Konfiguration ergänzen.** Je Stufe unter `zustaende` ein Feld `ebay: {id, name}` nach der Tabelle oben. Dazu:

```yaml
ebay:
  tag_neu: ebay-pending
  herkunft_standard: deutsch   # wenn die Erkennung sich nicht sicher ist (Roman, 23.12.2026)
  max_zeichen: {titel: 80, sku: 50, merkmal: 65, zustandstext: 1000, beschreibung: 500000}
  kategorien:
    "259104": "Sammeln & Seltenes:Comics & Comic-Fanartikel:Amerikanische Comics:Comics & Graphic Novels"
    "121889": "Sammeln & Seltenes:Comics & Comic-Fanartikel:Europäische & Frankobelgische Comics:Comics & Graphic Novels"
  herkunft:   # merkmale: feste Werte dieser Herkunft; Disney und Manga ohne Comic-Tradition (nicht eindeutig)
    amerikanisch:   {kategorie: "259104", merkmale: {Comic-Tradition: Amerikanisch}}
    britisch:       {kategorie: "259104", merkmale: {Comic-Tradition: Britisch}}
    disney:         {kategorie: "259104", merkmale: {Universum: Disney}}
    manga:          {kategorie: "259104"}
    frankobelgisch: {kategorie: "121889", merkmale: {Comic-Tradition: Frankobelgisch}}
    deutsch:        {kategorie: "121889", merkmale: {Comic-Tradition: Deutsch}}
    italienisch:    {kategorie: "121889", merkmale: {Comic-Tradition: Italienisch}}
    niederlaendisch: {kategorie: "121889", merkmale: {Comic-Tradition: Niederländisch}}
    spanisch:       {kategorie: "121889", merkmale: {Comic-Tradition: Spanisch}}
  formate: {album: Softcover, softcover: Softcover, hardcover: Gebundene Ausgabe, heft: Heftbindung, taschenbuch: Taschenbuch, manga: Taschenbuch}
  sprachen: {de: Deutsch, en: Englisch, fr: Französisch, it: Italienisch, es: Spanisch, nl: Niederländisch, ja: Japanisch}
  epochen:    # nur 259104, erstes passendes "bis"
    - {bis: 1937, name: Platinum Age (1897-1937)}
    - {bis: 1955, name: Golden Age (1938-55)}
    - {bis: 1969, name: Silver Age (1956-69)}
    - {bis: 1983, name: Bronze Age (1970-83)}
    - {bis: 1991, name: Copper Age (1984-1991)}
    - {bis: 9999, name: Modern Age (Ab 1992)}
  genres: [Abenteuer, Action, Cartoon, Fantasy, Historisch & Mythologisch, Horror & Sci-Fi, Humor/Satire, Krieg,
           Krimis & Thriller, Luftfahrt, Lustiges Tier, Mystery, Romanze, Science-Fiction, Spionage, Superhelden, Western]
```

- [x] **2. Tests schreiben, rot laufen lassen.** Grundlage `LL45`: Lucky Luke 45, „Der Daily Star“,
  Delta Verlag / Ehapa, `de`, Album, `jahr` leer, `herkunft="frankobelgisch"`, Zeichner Morris/Fauche/Léturgie,
  `charaktere=["Lucky Luke"]`, `genres=["Western"]`, `ursprungsland="Deutschland"`.

```python
@pytest.mark.parametrize("zustaende,id_,name", [([0], "1000", "Neu"), ([1], "2750", "Neuwertig"),
    ([2], "4000", "Sehr gut"), ([3], "5000", "Gut"), ([4], "6000", "Akzeptabel"), ([1, 2], "4000", "Sehr gut")])
def test_zustand_schlechtester_gilt(cfg, zustaende, id_, name):
    f = {m["key"]: m["value"] for m in ebay.metafelder(LL45, zustaende, cfg)}
    assert (f["condition_id"], f["condition_name"]) == (id_, name)
    assert f["condition_description"] == cfg["zustaende"][max(zustaende)]["hilfe"]

def test_merkmale_wie_vorlage(cfg):
    assert ebay.merkmale(LL45, cfg) == {
        "Produktart": ["Comic"], "Serie": ["Lucky Luke"], "Albumtitel": ["Der Daily Star"],
        "Verlag": ["Delta Verlag / Ehapa"], "Zeichner/Autor": ["Morris", "Fauche", "Léturgie"],
        "Charakter": ["Lucky Luke"], "Genre": ["Western"], "Format": ["Softcover"], "Sprache": ["Deutsch"],
        "Ursprungsland": ["Deutschland"], "Comic-Tradition": ["Frankobelgisch"], "Verkaufseinheit": ["Einzelne Einheit"]}
```

  Weitere Tests: `disney` und `manga` ergeben `category_id == "259104"`. Dort heißt der Untertitel `Titel` statt
  `Albumtitel`, und Jahr 1985 ergibt `Epoche == ["Copper Age (1984-1991)"]`; in 121889 gibt es weder Epoche noch
  Superheldenteam. Leere Angaben und unbekannte Formate erzeugen kein Merkmal. `Auflagennummer` kommt nie vor. Ein Wert mit
  70 Zeichen wird auf ≤ 65 gekürzt. `kuerzen("aaa bbb ccc", 8) == "aaa bbb"`. Fehlende Herkunft löst `ValueError` aus.
- [x] **3. Umsetzen**, `python -m pytest -q tests/test_ebay.py` ist grün.
- [x] **4. Commit:** `eBay-Metafelder aus den Review-Angaben (gemäß ADR-0011, ADR-0012)`

### Aufgabe 2: Erkennung und Review

**Dateien:** `recognition.py`, `app.py` (`EMPTY_PROPOSAL`, `review_submit`), `templates/review.html`,
`tests/test_recognition.py`, `tests/test_flow.py`, `docs/SCANNEN-UND-BESTAETIGEN.md`, `docs/adr/0010-*.md`

**Liefert:** `vorschlag["ebay"]` und `entscheidung["ebay"]` in der Form aus Aufgabe 1.

- [x] **1. Tests, rot:** `to_proposal(e, cfg)` (neu mit `cfg`, Aufrufer anpassen) übernimmt nur Genres aus
  `cfg["ebay"]["genres"]` und macht aus der Herkunft „unklar“ den Wert `herkunft_standard` (`deutsch`) mit
  `herkunft_unsicher: true`. Eine sicher erkannte Herkunft bleibt, wie sie ist. Das Formular ist vorbefüllt und zeigt bei
  `herkunft_unsicher` den Hinweis „Nicht sicher erkannt, Vorgabe Deutsch“. Ein alter Vorschlag ohne `ebay` öffnet sich
  mit „Deutsch“ und demselben Hinweis. Absenden ohne Herkunft speichert `deutsch`, ein unbekannter Wert wird abgelehnt.
  `"Morris, Fauche , "` wird zu `["Morris", "Fauche"]`.
- [x] **2. `Erkennung` erweitern:** `herkunft` (`Literal` mit den neun Schlüsseln und `"unklar"`), `charaktere`,
  `zeichner_autor`, `genres`, `superheldenteams` (je `list[str]`, Vorgabe leer). Prompt: Für diese Felder ist sicheres
  Wissen über genau diesen Band erlaubt wie beim Inhaltstext, im Zweifel leer bzw. Herkunft `unklar`. Disney und LTB sind
  immer `disney`, Manga immer `manga`. Eine deutsche Ausgabe allein macht die Herkunft nicht „deutsch“. Höchstens 3 Figuren und 2 Genres aus der Liste. Kein zusätzlicher KI-Aufruf.
- [x] **3. Review-Abschnitt „eBay“:** Auswahl Herkunft (immer vorbelegt, mit Anzeige der Kategorie), dazu Textfelder für Figuren,
  Zeichner/Autor, Genre, Superheldenteam (mit Komma getrennt) und Ursprungsland (bei Sprache `de` mit „Deutschland“ vorbelegt).
- [x] **4.** Doku und ADR-0010 (Wissensausnahme gilt auch für die eBay-Felder) anpassen. Alle Tests grün, Commit.

### Aufgabe 3: Preis-Multiplikator im Review

**Dateien:** `config/pricing.yaml`, `pricing.py`, `app.py` (`review_submit`, `js_cfg`, `final_metadata`),
`templates/review.html`, `tests/test_pricing.py`, `tests/test_flow.py`, `docs/PREISFINDUNG.md`,
`docs/SCANNEN-UND-BESTAETIGEN.md`, `docs/adr/0011-*.md`

**Liefert:** `pricing.calculate(..., multiplikator: float = 1.0)`; `PriceResult.multiplikator`, damit auch
`entscheidung.preis.multiplikator`. S3-Metadatum `preis-multiplikator`.

Rechnung bei Quelle `katalog`: Katalogpreis des Zustands × Aufschlag × Multiplikator, **danach** auf ,50/,99 runden. Bei
anderen Quellen wirkt er nicht und wird als 1,0 gespeichert. „Endpreis überschreiben“ gilt immer unverändert. Artikel, die
schon im Shop sind, ändern ihren Preis nicht.

- [x] **1. Konfiguration:** unter `katalog:` neu `multiplikator: {standard: 1.0, min: 0.1, max: 10}`.
- [x] **2. Tests, rot** (`KAT = {1: 18, 2: 6, 3: 3}`, Zustand 2):

```python
@pytest.mark.parametrize("quelle,m,final", [("katalog", 1.0, 5.99), ("katalog", 1.5, 8.99), ("katalog", 2.0, 11.99)])
def test_multiplikator_hebt_katalogpreise(cfg, quelle, m, final):
    r = pricing.calculate(18.0, 2, quelle, cfg, katalog=KAT, multiplikator=m)
    assert (r.final, r.multiplikator) == (final, m)

def test_multiplikator_wirkt_nur_auf_den_katalog(cfg):
    r = pricing.calculate(10.0, 2, "comicguide", cfg, multiplikator=2.0)
    assert (r.final, r.multiplikator) == (5.99, 1.0)
```

  Dazu im Ablauf: Formular ohne Feld oder mit leerem Feld rechnet mit 1,0; „1,5“ und „1.5“ sind gleich; „abc“, 0 und 11
  ergeben eine Fehlermeldung; der überschriebene Endpreis bleibt; das Metadatum steht nach `finalize` in S3.
- [x] **3. Review:** Feld „Preis-Multiplikator“ im Abschnitt Preis mit dem Hinweis „nur Katalogpreise, bleibt in diesem
  Browser gespeichert“. Speichern wie bei der Lagerposition: `localStorage`-Schlüssel `comics-preis-multiplikator`, gilt
  für alle Hefte dieses Browsers, nicht Teil des Entwurfs je Heft. Ist nichts oder kein gültiger Wert gespeichert, gilt
  1,0. Ein bestätigtes oder zurückgeholtes Heft zeigt den Wert, mit dem es berechnet wurde. Die Vorschau rechnet live mit
  und nennt den Faktor in der Rechenzeile, z. B. `… × 1,5 Multiplikator = 9,00 € → gerundet`.
- [x] **4.** Im Browser (Sandbox) prüfen: Wert setzen, nächstes Heft öffnen, neu laden. Der Wert bleibt, und Vorschau und
  gespeicherter Preis sind gleich.
- [x] **5.** ADR-0011 und Doku anpassen, Tests grün, Commit: `Review: Multiplikator für Katalogpreise (gemäß ADR-0011)`

### Aufgabe 4: Anlage in Shopify

**Dateien:** `shopify.py`, `app.py` (`to_shopify`), `config/pricing.yaml`, `tests/test_flow.py`, `tests/test_pricing.py`,
`docs/adr/0012-*.md`, `docs/adr/README.md`, `docs/GO-LIVE.md` (E4), `docs/BETRIEB.md`, `docs/ARCHITEKTUR.md`

**Nutzt:** `ebay.metafelder`, `ebay.kuerzen`. **Liefert:** `artikel_handle(d, zustaende) -> str` und
`artikel_felder(d, zustaende, cfg) -> dict` mit `title` und `metafields` (auch für Aufgabe 6).

- [x] **1. Tests, rot:**
  - Neuer Artikel: Handle `asterix-12-ehapa-z2`, Status `DRAFT`, Tag `ebay-pending`, Option „Zustand“ mit
    dem einen Wert „2 – gut“, eine Variante, `condition_id` 4000 steckt in `productCreate.metafields`, kein Metafeld `ebay.specifics` an der Variante.
  - Gleiches Heft, gleicher Zustand: Menge steigt; Status, Tags und Metafelder bleiben unverändert.
  - Gleiches Heft, anderer Zustand: zweites Produkt (`…-z3`). Bereich 1–3: `…-z1-3`, `condition_id` 5000.
  - Produkt ohne SKU aus abgebrochener Anlage: Variante wird mit Preis und Menge fertig angelegt, nicht hochgezählt.
  - `entscheidung` ohne `ebay`: HTTP 502 mit Hinweis auf „Zurückholen“, `productCreate` wird nicht aufgerufen.
  - Titel über 80 Zeichen verliert zuerst „(Verlag)“ und wird dann gekürzt; Handle bleibt ungekürzt.
  - Beschreibung über 500.000 Zeichen oder SKU über 50 löst `ShopifyError` aus. `make_sku` (Altfälle) bleibt mit
    langem Titel ≤ 50, dafür Titelanteil 16 statt 30 Zeichen.
  - `load_pricing()["shopify"]["produkt_status"] == "DRAFT"` (bisher `ACTIVE`).
- [x] **2. Umsetzen.** `product_handle` bleibt ohne Zustand, weil die Ordnerumbenennung (`scan_handle`) ihn nutzt.
  `comic-key:` behält ihn ebenfalls und verbindet so dasselbe Heft in mehreren Zuständen. Option, Variantenanlage und
  Beschreibung bleiben wie bisher.
  Die Prüfung auf die alte Option „Exemplar“ und ihr Test entfallen, da neue Handles solche Produkte nicht mehr treffen.
- [x] **3. ADR-0012** auf das neue Modell ändern: Produkt je Zustand, Option mit einem Wert, Entwurf und `ebay-pending`,
  eBay-Metafelder. Das alte Modell kommt zu den verworfenen Alternativen. E4 in `GO-LIVE.md` schließen.
- [x] **4.** Alle Tests grün, Commit: `Shopify: ein Artikel je Zustand, Entwurf mit ebay-pending (gemäß ADR-0012)`

### Aufgabe 5: Sandbox, dann Comic-Rechner

- [x] **1.** Sandbox neu starten (`scripts/sandbox-orbstack.sh up`) und ein Testheft bis zum Review bringen.
- [x] **2. OK von Roman einholen:** Das Bestätigen legt einen Entwurf mit `cmx-sbx-` im echten Shop an.
- [x] **3.** Artikel zurücklesen (Sandbox-Artikel ohne Tag `ebay-pending`, damit kein Testartikel bei eBay landet): Option „Zustand“ mit einem Wert, genau eine Variante; Preis, Bestand, Bilder und alle
  sechs Metafelder stimmen.
  Danach den Testartikel mit Romans OK löschen: Dasselbe Heft aus der Produktion würde sonst in ihn hineingezählt und
  bekäme weder `cmx-`-SKU noch `ebay-pending`.
- [ ] **4.** Vor dem Ausrollen in `eingang/` nachsehen (nur lesen): Liegt dort eines der 10 vorhandenen Hefte als `offen` oder
  `bestaetigt`, erst nach Aufgabe 7 bestätigen, sonst entsteht ein zweiter Artikel neben dem vorhandenen.
- [ ] **5.** Mit Romans OK pushen und ausrollen:
  `ssh -i ~/.ssh/id_ed25519_comics comicadmin@192.168.40.120 'sudo comics-update --tags apps'`.
  Status in `docs/PLAN.md` nachziehen.
- Bis Aufgabe 7 fertig ist, keines der 10 vorhandenen Hefte erneut scannen: Der alte Handle hat keinen Zusatz `-z…`,
  der Dienst würde einen zweiten Artikel anlegen, statt die Menge zu erhöhen.

### Aufgabe 6: Skript für die vorhandenen Artikel

**Dateien:** neu `comic_helper/umstellen.py` (Aufbau wie `nachtragen.py`), neu `tests/test_umstellen.py`, neu
`docs/plaene/2026-12-23-ebay-umstellung.yaml` (Angaben je SKU in der Form der `entscheidung`)

**Aufruf:** `python -m comic_helper.umstellen [--nur SKU] [--schreiben] < angaben.yaml`. Ohne `--schreiben` nur Vorschau.

- [x] **1. Tests, rot:**
  - Vorschau schreibt nichts und zeigt alt → neu je Feld.
  - Nur Produkte mit SKU `cmx-…`, genau einer Variante und höchstens der Option „Zustand“ sind erlaubt. Der
    Lucky-Luke-Auswahlartikel und LTB TEST werden abgelehnt, auch wenn sie in der Datei stehen.
  - Vorhandene Tags bleiben, `ebay-pending` kommt dazu. Varianten-ID, SKU, Preis und Bestand sind danach gleich, sonst
    bricht das Skript ab.
  - Zweiter Lauf und Lauf nach Abbruch zwischen zwei Artikeln: Endzustand gleich, nichts doppelt.
- [x] **2. Umsetzen.** Reihenfolge je Artikel: alten Stand als JSON ausgeben (Sicherung) → `productUpdate` (Titel, Handle
  mit `redirectNewHandle: true`, Tags, Status, Metafelder) → zurücklesen und vergleichen. Die Zustandsnamen werden
  wie bei eBay (Roman, 23.12.2026): Wert der Option „Zustand“ (`productOptionUpdate`, z. B. „2 – gut“ → „2 – Sehr gut“) und
  die Liste „Unsere Zustandsstufen“ in der Beschreibung. Der übrige Text und das vorhandene Varianten-Metafeld von
  Lucky Luke 45 bleiben unverändert.
- [ ] **3.** Tests grün, Commit, ausrollen wie in Aufgabe 5.

### Aufgabe 7: Vorhandene Comics im Shop angleichen

Figuren, Zeichner und Genres trage ich anhand der Bilder ein. Roman gibt die Datei frei, bevor etwas geschrieben wird.

| SKU | Artikel | Zustand → eBay | Herkunft | Kategorie |
|---|---|---|---|---|
| cmx-sbx-11001 | Asterix 25 | 1 → 2750 | frankobelgisch | 121889 |
| cmx-11000 | Lucky Luke 45 | 2 → 4000 (bisher 5000) | frankobelgisch | 121889 |
| cmx-11001 | Bubblegum Crisis | 2 → 4000 | manga (am Heft prüfen) | 259104 |
| cmx-11002 | Corto Maltese 9 | 1 → 2750 | italienisch | 121889 |
| cmx-11003 | Rex Danny 20 | 4 → 6000 | frankobelgisch | 121889 |
| cmx-11004 | Donald Classics 2 | 2 → 4000 | disney | 259104 |
| cmx-11005 | Lucky Luke 3 | 1 → 2750 | frankobelgisch | 121889 |
| cmx-11006 | Prinz Eisenherz | 1 → 2750 | amerikanisch | 259104 |
| cmx-11007 | Travis 8 | 1 → 2750 | frankobelgisch | 121889 |
| cmx-11008 | Marsupilami | 1 → 2750 | frankobelgisch | 121889 |

- [x] **1.** Vorher: Sicherung aller 10 Artikel, dazu Zeitpunkt der letzten Bestellungen mit `sourceName: ebay` notieren.
- [x] **2.** Vorschau für alle 10 zeigen.
- [x] **3.** Asterix 25 als Probe (schon Entwurf, für niemanden sichtbar): OK, schreiben, zurücklesen, im Admin ansehen.
- [x] **4.** Lucky Luke 45: OK, schreiben, zurücklesen.
- [x] **5.** Die übrigen 8 einzeln, jeweils mit OK. Sammelfreigabe nur, wenn Roman sie ausdrücklich gibt.
- [x] **6.** Nachher: eBay-Bestellungen kommen weiter an, der Lucky-Luke-Auswahlartikel ist unverändert.

- **Zurückgestellt (Roman, 23.12.2026):** den Headless-Shop mit den neuen Zustandsnamen ausrollen (Branch `ebay-zustandsnamen` in
  comic-shop-headless), sonst heißt dieselbe Stufe dort im Artikel anders als in der Skala.

Am 23.12.2026 umgestellt, auf Romans Wunsch vor dem Rollout und vom Mac aus, weil der Comic-Rechner aus war (einmalige
Ausnahme von ADR-0027).

**Rückgängig machen:** Status, Tags, Titel, Handle, Zustandsname, Beschreibung und Metafelder kommen aus der Sicherung zurück.

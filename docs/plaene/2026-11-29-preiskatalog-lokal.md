# Preiskatalog 2027: lokale Datenbank in der Sandbox – Umsetzungsplan

> **Für ausführende Agenten:** REQUIRED SUB-SKILL: superpowers:executing-plans (empfohlen, siehe „Ausführung“) oder superpowers:subagent-driven-development. Schritte mit Checkbox (`- [ ]`).
> Repo: `/Users/roman/Documents/work/comic-shop`. Gearbeitet wird direkt auf `main`, ohne PRs. Vor dem Start `CLAUDE.md` und die ADRs 0003, 0004, 0005, 0011 und 0027 lesen. Tests zuerst (erst rot, dann grün), ein Commit je Aufgabe. ADR-Änderungen kommen in den Commit der Umsetzung, die ADRs stehen in der Commit-Message.
> Nach der Freigabe liegt dieser Plan als `docs/plaene/2026-11-29-preiskatalog-lokal.md` im Repo.

**Goal:** Die Preise aus dem Comic-Preiskatalog 2027 liegen in einer lokalen Postgres-Datenbank in der OrbStack-Sandbox auf dem Mac. Der Sandbox-comic-helper füllt bei jeder Erkennung Z1 aus dem Katalog vor; die Websuche läuft nur noch, wenn es keinen Treffer gibt.

**Architecture:**
- Ein Skript auf dem Mac liest die 766 Scan-Seiten einmalig ein: Apple Vision für die Texterkennung, Claude Opus 5.5 per Batch-API für die Struktur, danach eine Gegenprüfung der Zahlen. Ergebnis ist eine CSV.
- Ein Ladeskript schreibt sie in die Datenbank `katalog` im vorhandenen Sandbox-Postgres (`postgres:17.11-alpine`).
- Der comic-helper liest per `KATALOG_DSN` und liefert den Vorschlag im Format von `marktpreis.suggest()`.
- Das SQL bleibt Aurora-DSQL-kompatibel, damit der geparkte AWS-Plan später nur Verbindung und Index-Anweisung tauscht.

**Tech Stack:**
- Python 3.12 und anthropic 2.3.0 (Batch-API, Structured Outputs)
- psycopg 3 (neu)
- Swift/Vision unter macOS
- Docker Compose in OrbStack
- FastAPI und Jinja

**Spec:** Abstimmung im Chat vom 29.11.2026. Plan „Einlesen, Datenbank, Anbindung“; das Rechtliche hat Roman geklärt. Roman hat entschieden: zuerst eine lokale Datenbank auf dem Mac, und zwar Postgres in der Sandbox; AWS wird geparkt.

## Entscheidungen

- **Datenbank:** `katalog` im bestehenden Sandbox-Postgres (`infra/sandbox-orbstack/compose.yaml`, Dienst `postgres`, Benutzer `n8n`).
  - Mac-Skripte erreichen sie über `127.0.0.1:5433`.
  - Der Sandbox-comic-helper verbindet sich über `postgres:5432`.
  - Der Wert kommt per Compose-Interpolation aus der Geheimnisdatei `~/.config/comics/comics.env`, also kein Passwort im Repo.
- **Produktion bleibt unverändert:** Auf dem Comic-Rechner ist `KATALOG_DSN` leer, die Katalogsuche damit aus. `marktpreis.automatisch` bleibt `true`, die Websuche läuft dort weiter wie heute.
  - „Websuche nur per Knopf“ (`automatisch: false`) wird erst mit einer Produktions-DB eingeschaltet (geparkter AWS-Plan).
  - Der Code darf vorher auf `main` landen, denn der Comic-Rechner zieht `main`.
- **DSQL-kompatibel bleiben:**
  - keine Erweiterungen (kein `pg_trgm`), unscharfe Suche in Python
  - keine Fremdschlüssel, kein TRUNCATE
  - Einfügen in Blöcken zu 500 Zeilen, DDL getrennt von DML
  - Listen per `IN (%s, …)` statt Array-Parametern
  - die Verbindung entsteht an genau einer Stelle (`katalog._connect`)

## Global Constraints

- **Sprache:** Doku, Commits und UI auf Deutsch; Bezeichner, Code-Kommentare und Logs auf Englisch. Schlüssel in den Datenstrukturen bleiben deutsch (`basis_z1`, `quelle`, `serie`, `nr_von` …).
- Keine Geheimnisse im Repo (ADR-0003). Neue Variable `KATALOG_DSN` ohne Wert in `.env.example`.
- **Katalogdaten nie ins Git-Repo:** `scripts/katalog/arbeit/` steht in `.gitignore`. Als Sicherung CSV und Rohdaten nach S3 unter `katalog/2027/`.
- Geschäftswerte stehen nur in `config/pricing.yaml`: `marktpreis.automatisch`, `katalog.mindest_aehnlichkeit`, Aufschlag.
- **Extraktion:** Modell `claude-opus-5-5`, `max_tokens=16000`, `output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}}`. Batches mit höchstens 100 Seiten (Limit 256 MB).
- Katalogausgabe `ausgabe = 2027`. Sandbox-Regeln nach ADR-0027 und `docs/SANDBOX-MAC.md`.
- **Python auf dem Mac:** venv mit 3.12 (`brew install python@3.12`, falls nötig), darin `pip install -r services/comic-helper/requirements.txt -r services/comic-helper/requirements-dev.txt`.

## Review Focus

1. Eine Serie läuft über einen Spalten- oder Seitenwechsel weiter: Die Zeilen erben Serie und Verlag der vorigen Seite. Test in Aufgabe 3.
2. Dieselbe Serie gibt es in mehreren Jahrgängen oder bei mehreren Verlagen: Gewinnen soll der Eintrag mit passendem Jahrgang, danach der mit passendem Verlag. Test in Aufgabe 6.
3. Das Heft hat keine Nummer: Ein Treffer zählt nur, wenn der Eintrag keine Nummer hat oder die Serie genau einen Eintrag besitzt. Test in Aufgabe 6.
4. Die Datenbank läuft nicht, etwa weil die Sandbox ohne DB gestartet ist oder ein `reset` die Daten gelöscht hat: Die Erkennung läuft normal weiter, ohne Katalogvorschlag, mit einer Warnung im Log. Tests in Aufgabe 6 und 8.
5. Ein Katalogeintrag hat keinen Z1-Preis: Er wird übersprungen, statt 0 € vorzuschlagen. Test in Aufgabe 6.

## Dateien

| Datei | Aufgabe |
|---|---|
| `scripts/katalog/ocr.swift` (neu) | Apple-Vision-Texterkennung pro Bild |
| `scripts/katalog/extrahieren.py` (neu) | Unterbefehle `bilder`, `ocr`, `senden`, `holen`, `pruefen` |
| `scripts/katalog/laden.py` (neu) | DB `katalog` anlegen, Tabelle neu bauen, CSV in Blöcken laden |
| `scripts/katalog/trefferquote.py` (neu) | Abgleich gegen die erfassten Comics (nur lesend) |
| `scripts/katalog/test_extrahieren.py`, `test_laden.py` (neu) | Tests der reinen Funktionen |
| `services/comic-helper/comic_helper/katalog.py` (neu) | `series_key`, `Catalog`, `matches`, `suggest` |
| `services/comic-helper/tests/test_katalog.py` (neu) | Abgleich und Fehlerfälle, ohne Netz |
| `comic_helper/app.py`, `config.py`, `templates/review.html` | Anbindung, Einstellung, Formular |
| `infra/sandbox-orbstack/compose.yaml` | Port 5433 für Postgres, `KATALOG_DSN` für den comic-helper |
| `config/pricing.yaml`, `requirements.txt`, `.env.example`, `.gitignore`, `.github/workflows/test.yml` | Konfiguration und CI |
| `docs/adr/0004…`, `0011…`, `docs/PREISFINDUNG.md`, `docs/SANDBOX-MAC.md`, `docs/PLAN.md` | Doku |

---

### Aufgabe 1: Seiten aufbereiten (Bilder und Texterkennung)

**Files:**
- Create: `scripts/katalog/ocr.swift`, `scripts/katalog/extrahieren.py`, `scripts/katalog/test_extrahieren.py`
- Modify: `.gitignore` (`scripts/katalog/arbeit/`), `.github/workflows/test.yml` (zusätzlich `python -m pytest -q scripts/katalog`)

**Interfaces – Produces:**
- `catalog_page(pdf_name: str, pdf_page: int) -> int`
- `price_tokens(text: str) -> collections.Counter[str]` liefert normalisierte Preise wie `"2200,00"`.
- `column_boxes(gray: PIL.Image.Image) -> list[tuple[int, int, int, int]]` liefert 6 Ausschnitte: Spalte 1 oben, Spalte 1 unten, Spalte 2 oben, und so weiter.
- Ablage: `arbeit/sNNN/1.jpg` … `6.jpg`, `arbeit/sNNN/ocr.txt`, dazu die Markierung `arbeit/sNNN/ohne_preise`.

- [ ] **Schritt 1: Tests schreiben**
```python
def test_catalog_page_maps_first_file_with_missing_pages():
    assert catalog_page("Seite 1-98.pdf", 1) == 1      # cover
    assert catalog_page("Seite 1-98.pdf", 2) == 4      # pages 2-3 are missing in the scan
    assert catalog_page("Seite 1-98.pdf", 96) == 98
    assert catalog_page("Seite 99-150.pdf", 1) == 99
    assert catalog_page("Seite 701-768.pdf", 68) == 768

def test_price_tokens_normalizes_thousands():
    assert price_tokens("...... 160,00 100,00 60,00\n+10,00 2.200,00") == Counter(
        {"160,00": 1, "100,00": 1, "60,00": 1, "10,00": 1, "2200,00": 1})

def test_column_boxes_split_at_gutters():
    # 900x1200 white, black blocks at x 50-280, 330-560, 610-840 (full height)
    boxes = column_boxes(img)
    assert len(boxes) == 6 and all(not crosses_gutter(b) for b in boxes) and boxes[0][3] == boxes[1][1]
```
- [ ] **Schritt 2:** `python -m pytest -q scripts/katalog` muss mit `ImportError` fehlschlagen.
- [ ] **Schritt 3: Implementieren.**
  - `catalog_page`: Startseite aus dem Dateinamen. Ausnahme in der ersten Datei: PDF-Seite k ≥ 2 wird Katalogseite k + 2.
  - `price_tokens`: Regex `\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2}`, die Punkte entfernen.
  - `column_boxes`:
    - Spaltengrenzen sind die zwei breitesten senkrechten Weißstreifen (null Pixel mit Grau < 128) zwischen 20 % und 80 % der Breite. Fallback: Drittel.
    - Den Schnitt zwischen oben und unten setzt je Spalte die Zeile mit den wenigsten dunklen Pixeln zwischen 45 % und 55 % der Höhe.
  - Unterbefehl `bilder --pdf-dir DIR [--von 86 --bis 768 | --seiten 86,90]`:
    - `pdftoppm -r 300 -f N -l N -png`
    - `rotate(-90, expand=True)`, also im Uhrzeigersinn
    - 6 Ausschnitte als Farb-JPEG mit Qualität 85
  - Unterbefehl `ocr`:
    - übersetzt `ocr.swift` einmal mit `swiftc -O` nach `arbeit/ocr`
    - erkennt die 6 Bilder und schreibt den Text nach `ocr.txt`
    - liefert `price_tokens` nichts, wird `ohne_preise` angelegt
- [ ] **Schritt 4:** Die Tests laufen grün. Probe: `python scripts/katalog/extrahieren.py bilder --pdf-dir "/Users/roman/Documents/Comic Katalog" --seiten 86` gefolgt von `ocr`. In `arbeit/s086/ocr.txt` muss „160,00 100,00 60,00“ stehen.
- [ ] **Schritt 5:** Commit „Katalog: Seiten rendern, schneiden, Texterkennung (gemäß ADR-0011)“.

### Aufgabe 2: Claude-Batch (`senden`, `holen`)

**Files:** Modify `scripts/katalog/extrahieren.py`, `test_extrahieren.py`

**Interfaces:**
- Consumes: die Ablage aus Aufgabe 1.
- Produces: `arbeit/sNNN/claude.json` (`{"seite": int|null, "zeilen": [...]}`), `arbeit/sNNN/usage.json`, `arbeit/batches.json`.
- `SCHEMA` ist ein Objekt mit `seite` (`["integer","null"]`) und `zeilen`. Felder einer Zeile, alle `required`, mit `additionalProperties: false`:
  - Text oder null: `serie`, `verlag`, `format`, `erschienen`, `titel`, `zuschlag`, `hinweis`
  - Ganzzahl oder null: `jahrgang`, `nr_von`, `nr_bis`
  - Text: `nr_text`
  - Zahl oder null: `z1`, `z2`, `z3`
- `build_request(page: int, images: list[bytes]) -> Request`:
  - `custom_id=f"s{page:03d}"`
  - der Inhalt besteht aus 6 Bildblöcken (`{"type":"image","source":{"type":"base64","media_type":"image/jpeg","data":...}}`) und danach `PROMPT`

**PROMPT legt fest** (deutsch, vollständig im Code):
- Die Bilder in der gegebenen Reihenfolge lesen. Jede Zeile mit Preis wird ein Eintrag.
- `serie` ist der blaue oder braune Haupttitel, so wie er gedruckt ist. Innerhalb der Seite werden Serie, Verlag, Format und Erscheinungszeit weitergetragen; Zeilen vor dem ersten Titel der Seite bekommen `serie: null`.
- `nr_text` übernimmt die Nummer genau wie gedruckt.
- `nr_von`/`nr_bis`, wenn eindeutig: „1–12“ wird 1/12, „(3)“ wird 3/3. Sonst null.
- Nach Jahr gegliederte Listen („1958: 1–52“) kommen in `jahrgang`.
- `z1`–`z3` als Euro-Zahl; fehlt eine Spalte, dann null. „+10,00 Beilage“ kommt in `zuschlag`.
- Ein Hinweis-Kasten gehört in `hinweis` der Zeile davor.
- `seite` ist die gedruckte Seitenzahl.
- Unleserliches nicht raten, sondern die Zeile mit dem Hinweis „unleserlich“ ausgeben.

- [ ] **Schritt 1: Test schreiben**
```python
def test_build_request_has_six_images_and_schema():
    req = build_request(86, [b"jpg"] * 6)
    blocks = req["params"]["messages"][0]["content"]
    assert req["custom_id"] == "s086" and [b["type"] for b in blocks].count("image") == 6
    assert req["params"]["output_config"]["format"]["type"] == "json_schema"
```
- [ ] **Schritt 2:** Er muss rot sein. **Schritt 3:** Umsetzen.
  - `senden`: Seiten ohne `ohne_preise` und ohne `claude.json` in Batches zu höchstens 100 per `client.messages.batches.create(requests=[...])` abschicken, die IDs nach `batches.json`.
  - `holen`: alle 60 s `client.messages.batches.retrieve(id).processing_status` abfragen, bis der Status `"ended"` ist. Dann `client.messages.batches.results(id)`: Bei `succeeded` den Textblock nach `claude.json` und `usage` nach `usage.json`. `errored`/`expired` nur auflisten, ein neuer `senden`-Lauf holt sie nach.
- [ ] **Schritt 4:** Die Tests laufen grün. **Schritt 5:** Commit „Katalog: Seiten per Claude-Batch lesen (gemäß ADR-0011)“.

### Aufgabe 3: Zusammensetzen und prüfen (`pruefen`)

**Files:** Modify `scripts/katalog/extrahieren.py`, `test_extrahieren.py`

**Interfaces – Produces:**
- `section(page: int) -> str` mit den Bereichen:
  - 86–97 `vorkrieg`
  - 98–626 `nachkrieg`
  - 627–731 `manga`
  - 732–745 `werbecomics`
  - 746–759 `sekundaerliteratur`
  - 760–768 `sammelmappen`
- `assemble(pages: list[tuple[int, dict]]) -> list[dict]` versieht die Zeilen mit `ausgabe=2027`, `seite` und `abschnitt` und trägt Serie, Verlag, Format und Erscheinungszeit über Seiten hinweg weiter.
- `cross_check(page: int, rows: list[dict], ocr_text: str, printed: int | None) -> list[dict]` liefert Befunde `{seite, art, wert}`. `art` ist `nur_claude`, `nur_ocr`, `reihenfolge` oder `seitenzahl`.
- Dateien: `arbeit/eintraege.csv` (Spalten `ausgabe, seite, abschnitt, serie, verlag, format, erschienen, jahrgang, nr_von, nr_bis, nr_text, titel, z1, z2, z3, zuschlag, hinweis`; UTF-8, csv-Modul) und `arbeit/pruefliste.csv`.
- Die Zusammenfassung nennt Seiten, Zeilen, Befunde je Art und die Kosten (Σ Eingabe × 2 $/Mio + Σ Ausgabe × 10 $/Mio, Batch-Preise Opus 5.5).

- [ ] **Schritt 1: Tests schreiben**
```python
def test_assemble_carries_series_across_pages():          # Review Focus 1
    rows = assemble([(120, {"seite": 120, "zeilen": [row(serie="MICKY MAUS", verlag="Ehapa")]}),
                     (121, {"seite": 121, "zeilen": [row(serie=None, verlag=None, nr_text="13-20")]})])
    assert rows[1]["serie"] == "MICKY MAUS" and rows[1]["verlag"] == "Ehapa" and rows[1]["abschnitt"] == "nachkrieg"

def test_cross_check_reports_invented_and_missing_prices():
    found = cross_check(86, [row(z1=160.0, z2=100.0, z3=61.0)], "160,00 100,00 60,00 45,00", 86)
    assert {(f["art"], f["wert"]) for f in found} == {("nur_claude", "61,00"), ("nur_ocr", "60,00"), ("nur_ocr", "45,00")}

def test_cross_check_flags_wrong_order_and_page_number():
    found = cross_check(86, [row(z1=10.0, z2=20.0, z3=None)], "10,00 20,00", 87)
    assert {f["art"] for f in found} == {"reihenfolge", "seitenzahl"}
```
- [ ] **Schritt 2:** Er muss rot sein. **Schritt 3:** Umsetzen. Preise aus den Zeilen werden mit `f"{x:.2f}".replace(".", ",")` formatiert, die Zahl im `zuschlag` gehört dazu; verglichen wird als `Counter` gegen `price_tokens(ocr)`. **Schritt 4:** Grün. **Schritt 5:** Commit.

### Aufgabe 4: Pilot und Volllauf (Betrieb, kein Code)

- [ ] **Pilot über 10 Seiten:** `--seiten 86,90,97,120,250,400,610,650,735,750`, dann `bilder`, `ocr`, `senden`, `holen`, `pruefen`.
- [ ] **Bericht an Roman:**
  - Kosten pro Seite
  - Befunde pro Seite
  - 50 zufällige Zeilen von Hand gegen die Bildausschnitte geprüft

  **Haltepunkt:** Roman entscheidet über den Volllauf und das Modell.
- [ ] **Volllauf:** `--von 86 --bis 768` (geschätzt 35–50 $). Danach die Prüfliste abarbeiten: falsche Zeilen in `eintraege.csv` korrigieren, `pruefen` erneut laufen lassen.
- [ ] **Sicherung:** `aws s3 cp scripts/katalog/arbeit/eintraege.csv s3://sepp-comics-scans/katalog/2027/eintraege.csv`, dazu `tar czf` der `claude.json` nach `katalog/2027/roh.tar.gz`.

### Aufgabe 5: Lokale Datenbank in der Sandbox

**Files:**
- Modify: `infra/sandbox-orbstack/compose.yaml`, `.env.example`, `docs/SANDBOX-MAC.md`, `docs/adr/0004-…md`

**Interfaces – Produces:**
- Der Dienst `postgres` bekommt `ports: ["127.0.0.1:5433:5432"]`, nur lokal erreichbar.
- Der Dienst `comic-helper` bekommt unter `environment:` den Wert `KATALOG_DSN: "host=postgres port=5432 dbname=katalog user=n8n password=${POSTGRES_PASSWORD}"`. Er wird per `--env-file` aus `~/.config/comics/comics.env` interpoliert, das Passwort ist ein Hex-Wert (`openssl rand -hex 32`).
- Mac-DSN für die Skripte: `host=localhost port=5433 dbname=katalog user=n8n password=<POSTGRES_PASSWORD aus der Geheimnisdatei>`
- `.env.example` bekommt `KATALOG_DSN=` mit dem Kommentar „leer = Katalogsuche aus. Sandbox: setzt compose.yaml. Produktion: noch keine Katalog-DB (AWS-Plan geparkt)“.

- [ ] **Schritt 1:** Compose, `.env.example` und `SANDBOX-MAC.md` ändern. Der neue Abschnitt „Preiskatalog“ in `SANDBOX-MAC.md` beschreibt: Laden mit `laden.py`; nach `sandbox-orbstack.sh reset` neu laden.
- [ ] **Schritt 2:** Das ADR-0004 bekommt den Abschnitt **Referenzdaten**:
  - Die Preise des gedruckten Katalogs liegen in einer Postgres-kompatiblen Datenbank `katalog`, abgeleitet aus `katalog/<jahr>/eintraege.csv` und jederzeit neu ladbar.
  - Keine Exemplardaten in der DB.
  - Derzeit nur in der Sandbox. Der Produktionsstandort ist offen; Aurora DSQL ist geprüft und geparkt.
- [ ] **Schritt 3:** `docker compose --env-file ~/.config/comics/comics.env -f infra/sandbox-orbstack/compose.yaml config >/dev/null` muss ohne Fehler laufen. Danach `scripts/sandbox-orbstack.sh up`; `nc -z localhost 5433` muss erfolgreich sein und `docker compose --env-file ~/.config/comics/comics.env -f infra/sandbox-orbstack/compose.yaml exec postgres psql -U n8n -c 'select 1'` muss `1` liefern.
- [ ] **Schritt 4:** Commit „Sandbox: Postgres-Port für den Preiskatalog, KATALOG_DSN (gemäß ADR-0004, ADR-0027)“.

### Aufgabe 6: Modul `katalog.py` im comic-helper

**Files:**
- Create: `services/comic-helper/comic_helper/katalog.py`, `services/comic-helper/tests/test_katalog.py`
- Modify: `services/comic-helper/requirements.txt` (`psycopg[binary]==<aktuelle 3.x, exakt pinnen>`)

**Interfaces – Produces:**
- `series_key(text: str) -> str`:
  - NFKD nach ASCII, Kleinbuchstaben
  - einen führenden Artikel (`der|die|das|ein|eine|the|le|la|les|el|il`) entfernen
  - nur `[a-z0-9 ]`, Leerzeichen zusammenfassen
- `class Catalog(dsn: str)`:
  - `series() -> dict[str, str]`, `serie_key` → `serie`, 24 h im Objekt zwischengespeichert, per `SELECT DISTINCT`
  - `entries(keys: list[str]) -> list[dict]`, nur die neueste `ausgabe` (`ausgabe = (SELECT max(ausgabe) FROM eintrag)`), Liste per `IN (%s, …)`
  - eine Verbindung pro Aufruf über `_connect(dsn)` = `psycopg.connect(dsn, connect_timeout=5)`
- `matches(proposal: dict, catalog, cfg: dict) -> list[dict]`: bester Treffer zuerst, höchstens 3.
- `suggest(proposal: dict, cfg: dict, catalog: Catalog | None) -> dict | None`:
  - liefert `{"basis_z1": float, "quelle": "katalog", "beleg": "", "hinweis": str, "notiz": str, "alternativen": [{"basis_z1": float, "hinweis": str}]}`
  - `hinweis` = `"Katalog {ausgabe}, S. {seite}: {serie} · {verlag} · Nr. {nr_text} ({jahrgang})"`; Verlag, Nummer und Jahrgang nur, wenn vorhanden
  - `beleg` bleibt leer, weil der Server dort nur Links annimmt (`app.py:916`)

**Abgleich, festgelegt:**
1. Kandidaten über `difflib.get_close_matches(series_key(titel), series, n=5, cutoff=cfg["katalog"]["mindest_aehnlichkeit"])`.
2. Einträge ohne `z1` verwerfen.
3. Nummernfilter:
   - Ist `ausgabe` eine Zahl n, gilt `nr_von ≤ n ≤ (nr_bis or nr_von)`.
   - Sonst gelten nur Einträge ohne `nr_von`, oder alle, wenn die Serie genau einen Eintrag hat.
4. Sortieren nach Titelähnlichkeit, `jahrgang == jahr`, Verlagsähnlichkeit (`difflib.SequenceMatcher`), Seite.

`psycopg.Error` führt zu `log.warning("catalog lookup failed: %s", e)` und `None`.

- [ ] **Schritt 1:** Tests schreiben, mit `FakeCatalog(series=..., entries=...)` und ohne Netz:
```python
def test_series_key_ignores_case_umlauts_and_articles():
    assert series_key("Die Abenteuer des Prof. Gütterli") == "abenteuer des prof gutterli"
    assert series_key("MICKY MAUS") == series_key("Micky  Maus")

def test_suggest_finds_issue_in_range():
    hint = suggest(prop("Micky Maus", "12", 1958), CFG, fake(e("MICKY MAUS", 1, 52, z1=30, seite=123, jahrgang=1958)))
    assert hint["basis_z1"] == 30.0 and hint["quelle"] == "katalog" and "S. 123" in hint["hinweis"]

def test_suggest_prefers_matching_year():                  # Review Focus 2
    hint = suggest(prop("Micky Maus", "12", 1958), CFG, fake(e(..., jahrgang=1959, z1=25), e(..., jahrgang=1958, z1=30)))
    assert hint["basis_z1"] == 30.0 and hint["alternativen"][0]["basis_z1"] == 25.0

def test_suggest_prefers_matching_publisher(): ...          # Review Focus 2: Ehapa vs. Condor -> Ehapa
def test_suggest_without_issue_number_needs_unambiguous_entry(): ...   # Review Focus 3: 2 numbered entries -> None
def test_suggest_skips_entries_without_z1(): ...            # Review Focus 5: only z1=None -> None
def test_suggest_none_without_title_match(): ...            # "Asterix" vs. only "MICKY MAUS" -> None
def test_suggest_none_when_number_outside_ranges(): ...
def test_suggest_db_error_returns_none(caplog): ...         # Review Focus 4: series() raises psycopg.OperationalError -> None, warning logged
def test_suggest_disabled_without_catalog(): assert suggest(prop("Micky Maus", "12", 1958), CFG, None) is None
```
- [ ] **Schritt 2:** `cd services/comic-helper && python -m pytest -q tests/test_katalog.py` muss rot sein.
- [ ] **Schritt 3:** Umsetzen. **Schritt 4:** Die ganze Suite grün: `python -m pytest -q`.
- [ ] **Schritt 5:** Commit „Katalog-Abgleich im comic-helper (gemäß ADR-0004, ADR-0005)“.

### Aufgabe 7: Ladeskript `laden.py`

**Files:** Create `scripts/katalog/laden.py`, `scripts/katalog/test_laden.py`

**Interfaces:**
- Consumes: `comic_helper.katalog.series_key` (Aufgabe 6; Import über `sys.path` wie in `scripts/vergleichstest.py`) und `eintraege.csv` (Aufgabe 3).
- `rows_from_csv(text: str) -> list[tuple]`: Zahlen als `int`/`Decimal`, leere Felder als `None`, zusätzlich `serie_key`.
- `blocks(items: list, size: int = 500) -> Iterator[list]`
- **CLI:** `laden.py --dsn DSN --csv PFAD [--csv …]`
- **Ablauf:**
  1. Fehlt die Datenbank `katalog`, legt das Skript sie über eine Verbindung zu `postgres` an (`psycopg.conninfo.make_conninfo(dsn, dbname="postgres")`, autocommit, `CREATE DATABASE katalog`, Prüfung über `pg_database`).
  2. In `katalog` jede Anweisung einzeln mit autocommit:
```sql
DROP TABLE IF EXISTS eintrag;
CREATE TABLE eintrag (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), ausgabe smallint NOT NULL,
  seite smallint NOT NULL, abschnitt text NOT NULL, serie text NOT NULL, serie_key text NOT NULL,
  verlag text, format text, erschienen text, jahrgang smallint, nr_von integer, nr_bis integer,
  nr_text text, titel text, z1 numeric(10,2), z2 numeric(10,2), z3 numeric(10,2), zuschlag text, hinweis text);
CREATE INDEX eintrag_serie_key ON eintrag (serie_key);   -- DSQL later: CREATE INDEX ASYNC
```
  3. `INSERT … VALUES` per `executemany` in Blöcken zu 500, ein `commit` pro Block.

- [ ] **Schritt 1: Tests schreiben**
```python
def test_rows_from_csv_types_values_and_adds_key():
    (r,) = rows_from_csv(HEADER + "\n2027,86,vorkrieg,ADAMSON,,Erich Zander,BQ,1924,,,,,,100.00,50.00,25.00,,\n")
    assert r[COL["z1"]] == Decimal("100.00") and r[COL["jahrgang"]] is None and r[COL["serie_key"]] == "adamson"

def test_blocks_respect_dsql_limit():
    assert [len(b) for b in blocks(list(range(1201)))] == [500, 500, 201]
```
- [ ] **Schritt 2:** Rot. **Schritt 3:** Umsetzen. **Schritt 4:** Grün.
- [ ] **Schritt 5:** Laden in die Sandbox: `python scripts/katalog/laden.py --dsn "host=localhost port=5433 dbname=katalog user=n8n password=$(grep ^POSTGRES_PASSWORD= ~/.config/comics/comics.env | cut -d= -f2-)" --csv scripts/katalog/arbeit/eintraege.csv`.
- [ ] **Schritt 6:** Prüfen: `SELECT count(*) FROM eintrag` = Zeilen der CSV. Ein zweiter Lauf liefert dieselbe Zahl, das Laden ist also beliebig wiederholbar.
- [ ] **Schritt 7:** Commit „Katalog: Ladeskript für die lokale Datenbank (gemäß ADR-0004)“.

### Aufgabe 8: Anbindung in Erkennung, Review und Konfiguration, ADR-0011

**Files:**
- Modify:
  - `comic_helper/app.py` (Aufrufstelle `app.py:245-250`, Sidecar `app.py:263-265`, Endpunkt `recognize`)
  - `comic_helper/config.py`
  - `comic_helper/templates/review.html` (Zeilen 214–232)
  - `config/pricing.yaml`
  - `docs/adr/0011-…md`, `docs/PREISFINDUNG.md`
- Tests: `tests/test_flow.py`

**Interfaces:**
- Consumes: `katalog.Catalog` und `katalog.suggest` (Aufgabe 6).
- Produces:
  - `config.Settings.katalog_dsn: str = ""` (aus `KATALOG_DSN`)
  - `app.get_katalog(s: Settings = Depends(get_settings)) -> katalog.Catalog | None`: ohne DSN `None`, sonst ein Objekt pro DSN (`lru_cache`), damit die Serienliste erhalten bleibt
- **Ablauf:**
  - `price_hint = katalog.suggest(proposal, cfg, kat)`
  - nur wenn `None` und `cfg["marktpreis"].get("automatisch")`, läuft `marktpreis.suggest(...)`
  - danach die Coverpreis-Regel wie bisher
  - `"preis_suche": _utc() if price_usage.get("attempts") else None`
- **pricing.yaml:**
  - `marktpreis.automatisch: true` mit dem Kommentar „Websuche bei jeder Erkennung ohne Katalogtreffer (ca. 0,29 $ je Comic). false = nur per Knopf, erst mit einer Produktions-Katalog-DB“
  - neuer Block `katalog: {mindest_aehnlichkeit: 0.8}`
  - beim Aufschlag ein Kommentar „katalog: Wert mit Sepp klären (ohne Eintrag gilt aufschlag 1.5)“
- **review.html:**
  - `prefill` gilt auch für `quelle == 'katalog'`
  - vorausgewählte Quelle = `preis_vorschlag.quelle` bei `prefill`
  - die Alternativen als Knöpfe `data-z1`; ein Klick setzt `#basis`, setzt `#quelle` auf `katalog` und löst `input` aus

Bestehende Tests bleiben unverändert, weil `automatisch` standardmäßig `true` bleibt.

- [ ] **Schritt 1: Tests schreiben.** Die Helfer `fake`, `e` und `prop` kommen aus `tests/test_katalog.py`.
```python
def test_catalog_hit_prefills_price_and_skips_web_search(env, monkeypatch):
    env.client.app.dependency_overrides[app_module.get_katalog] = lambda: fake(e("ASTERIX", 1, 40, z1=8, seite=123))
    monkeypatch.setattr(env.claude.messages, "create", lambda **kw: pytest.fail("web search called"))
    # claim + recognize as in test_full_lifecycle
    assert side["preis_vorschlag"]["quelle"] == "katalog" and side["preis_vorschlag"]["basis_z1"] == 8.0
    assert side["preis_suche"] is None
    page = c.get(f"/review/{cid}").text
    assert 'value="8.00"' in page and "<option selected>katalog</option>" in page and "S. 123" in page

def test_no_web_search_when_automatic_off_and_no_hit(env, monkeypatch):
    env.cfg["marktpreis"]["automatisch"] = False
    # get_katalog -> fake without entries; claude.messages.create must not be called
    assert side["preis_vorschlag"] == {"basis_z1": 4.66, "quelle": "coverpreis"}
    assert "keine passenden Angebote" not in page and "Preis automatisch neu suchen" in page

def test_catalog_error_keeps_recognition(env): ...        # Review Focus 4: fake.series() raises -> 200, status "offen"
```
- [ ] **Schritt 2:** Rot. **Schritt 3:** Umsetzen, dazu die Doku:
  - ADR-0011: Quelle `katalog` steht vor der Websuche; Schalter `marktpreis.automatisch`; in Produktion bis zur Katalog-DB unverändert.
  - `PREISFINDUNG.md`: Ablauf und Quellentabelle (Katalog 2027 SR Verlag, Nutzung geklärt am 29.11.2026).
- [ ] **Schritt 4:** `python -m pytest -q` ist komplett grün und `kubectl kustomize infra/k3s >/dev/null` läuft.
- [ ] **Schritt 5:** Commit „Preisvorschlag aus dem Katalog vor der Websuche (gemäß ADR-0011, ADR-0004)“.

### Aufgabe 9: Trefferquote messen

**Files:** Create `scripts/katalog/trefferquote.py`

**Interfaces:** Consumes `katalog.Catalog` und `katalog.suggest` (Aufgabe 6).

- [ ] **Schritt 1: Skript schreiben.**
  - Liest mit Romans AWS-Profil nur lesend die Sidecars `aktiv/*.json` aus dem Produktiv-Bucket (`--max 300`): `vorschlag` sowie Basis und Quelle aus `entscheidung.preis`.
  - Ruft je Comic `suggest` gegen die lokale DB auf (`--dsn` wie in Aufgabe 7).
  - Gibt aus: Anzahl, Trefferquote, Median der Abweichung von Katalog-Z1 zur gespeicherten Basis je Quelle, 20 Titel ohne Treffer.
  - Die Sandbox selbst nutzt keine Produktivdaten (ADR-0027); das Skript ist ein Auswertungswerkzeug auf dem Mac.
- [ ] **Schritt 2:** Ergebnis an Roman, bei Bedarf `katalog.mindest_aehnlichkeit` und die Artikelliste in `series_key` nachstellen; danach Aufgabe 6 Schritt 4 wiederholen.
- [ ] **Schritt 3:** Commit „Katalog: Trefferquote gegen erfasste Comics messen“.

### Aufgabe 10: Sandbox-Durchlauf und Abschluss

- [ ] **Durchlauf:** `scripts/sandbox-orbstack.sh build` und `up`, ein Heft mit bekanntem Katalogeintrag über „Hochladen“ erfassen. Erwartet:
  - Vorschlag „Katalog 2027, S. …“ mit vorausgefülltem Z1 und Quelle `katalog`
  - kein Eintrag „preissuche“ mit Tokens in der Statistik
  - der Knopf „Preis automatisch neu suchen“ funktioniert weiter
- [ ] **Fehlerfall:** `docker compose … stop postgres`, dann ein Heft erfassen. Die Erkennung läuft durch (ohne Katalog, mit Websuche); im Log steht „catalog lookup failed“.
- [ ] **Produktion:** Der Code ist dort harmlos (ohne `KATALOG_DSN` ist die Katalogsuche aus, `automatisch: true`), deshalb kein eigener Rollout-Schritt. Beim nächsten `comics-update` läuft er einfach mit.
- [ ] **Abschluss:** `docs/PLAN.md` mit dem Status nachziehen; Hinweis auf den geparkten AWS-Plan. Commit.

## Geparkt: Produktions-DB in AWS (Aurora DSQL)

Wird später als eigener Plan umgesetzt. Stand der Recherche vom 29.11.2026 (eu-central-1, netto):
- **DSQL laufend 0 $:** jeden Monat 100.000 DPU und 1 GB frei; darüber 9,50 $ pro Million DPU und 0,45 $ pro GB. Das Laden kostet einmalig ≈ 0,50 $.
- Der AWS Pricing Calculator führt DSQL nicht. Gegenprobe im Rechner, RDS db.t4g.micro: 13,87 + 2,74 = 16,61 $, plus IPv4 3,65 $ = 20,26 $. Seine Standardwerte mit RDS Proxy und Database Insights ergeben 61,14 $.
- Lightsail kostet 15 $, Aurora Serverless v2 16–55 $.

Für den Umzug zu ändern:
- Terraform: `aws_dsql_cluster` und `dsql:DbConnect` für `comics-app`.
- In `katalog._connect` das IAM-Token per `boto3.client("dsql").generate_db_connect_auth_token(Hostname=…, Region=…)` als Passwort, dazu `sslmode=require`.
- `CREATE INDEX ASYNC`, außerdem eine Leserolle `katalog_leser` mit `AWS IAM GRANT`.
- ADR-0025: ausgehend Port 5432. Dazu `KATALOG_DSN` in der Produktion und `marktpreis.automatisch: false`.

## Verifikation (Ende zu Ende)

- `cd services/comic-helper && python -m pytest -q`, außerdem `python -m pytest -q scripts/katalog`
- `kubectl kustomize infra/k3s >/dev/null`, dazu `docker compose … config`
- Pilotbericht mit Abweichungsquote und Kosten; im Volllauf ist die Prüfliste abgearbeitet
- Zeilenzahl in der lokalen DB = CSV, auch nach einem zweiten Laden
- Trefferquote aus Aufgabe 9; Sandbox-Durchlauf mit Treffer und mit gestoppter DB

## Offene Punkte

- **Aufschlag auf Katalogpreise:** 1,5 wie bei Comicguide (gilt ohne Eintrag automatisch) oder anders? Entscheidet Sepp.
- **Bewusst weggelassen:** Suche im Katalog direkt aus der Review-Oberfläche, Leserolle in der Sandbox (comic-helper liest dort als `n8n`), Budget-Alarm. Die Produktions-DB ist der geparkte AWS-Plan.

## Ausführung

Empfehlung: **Native** (superpowers:executing-plans) in dieser Sitzung. Begründung:
- Die Aufgaben hängen eng aneinander (`series_key` und das CSV-Format).
- Es gibt Haltepunkte bei Roman und Sepp: Pilot, Aufschlag.
- Fehler fangen Tests und Sandbox ab.

Am Ende prüft ein einzelner Reviewer den ganzen Stand.

## Quellen

- AWS Price List, offiziell: `pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{AmazonRDS,AuroraDSQL,AmazonVPC}/current/eu-central-1/index.csv`
- AWS Pricing Calculator: https://calculator.aws/#/createCalculator/RDSPostgreSQL (DSQL ist dort nicht verfügbar)
- https://aws.amazon.com/rds/aurora/dsql/pricing/
- https://docs.aws.amazon.com/aurora-dsql/latest/userguide/CHAP_quotas.html
- https://docs.aws.amazon.com/aurora-dsql/latest/userguide/working-with-postgresql-compatibility-unsupported-features.html
- https://docs.aws.amazon.com/boto3/latest/reference/services/dsql/client/generate_db_connect_auth_token.html

## Nachtrag 29.11.2026: Datenhaltung vor dem Volllauf optimiert

Ergebnis von Pilot und Review, umgesetzt vor dem Volllauf (kein neuer Claude-Lauf nötig, alles aus den gespeicherten Antworten):

- **Eine Zeile je Heft:** `laden.py` zerlegt die gedruckte Nummer mit `katalog.expand_issues` (Parser, nicht das Modell): „1, 5-7“ → 4 Zeilen, „1930: 14, 16; 1931: 8“ → mit Jahrgang, „1 VC (200 Ex.)“ → 1, „1/2“ → 1 und 2. Spalte `nr` statt `nr_von`/`nr_bis`; Abfrage `serie_key IN (…) AND nr = …`, Index `(serie_key, nr)`. Pilot: 559 Katalogzeilen → 1.570 DB-Zeilen; ganzer Katalog grob 110.000–150.000.
- **Prüfstatus `pruefung` je Zeile:** `ok` oder Gründe (`preis_unbestaetigt`, `reihenfolge`, `unleserlich`, `serie_geerbt`, `hauptserie_unbekannt`, `nummer_unlesbar`). Steht im Hinweis des Vorschlags („bitte im Katalog prüfen: …“).
- **Unterreihen** hängen nur an einem Haupttitel in Großbuchstaben; nach einer fehlenden Seite wird nichts geerbt.
- Die CSV bleibt eine Zeile je gedruckter Katalogzeile (zum Prüfen und Korrigieren).

## Nachtrag 29.11.2026: Volllauf und Vollständigkeit

- Volllauf S. 86–768 mit `effort: low`: 658 Seiten, 45.875 Zeilen, 51,45 $. Dabei fiel auf: Mit niedrigem Denkaufwand lässt Claude Zeilen aus, auf einzelnen Seiten fast alle (S. 252: 2 statt 94 Zeilen), auf vielen Seiten vereinzelt.
- Neue Gegenrichtung der Prüfung: `missed_prices` sucht Preiszeilen der Texterkennung, die keine Claude-Zeile abdeckt. Heftnummern („1-9,11-12“), alte Heftpreise („DM 1,50“) und Preise in Titel oder Hinweis zählen nicht als Lücke. Befundart `fehlt_in_claude` in der Prüfliste.
- Alle Seiten mit Lücke gehen mit `effort: medium` (0,12 $ je Seite, `max_tokens` 64000) erneut an Claude. Bei 40 Probeseiten fielen die Lücken damit von 1.251 auf 23. Der Rest wird von Hand geprüft. Die Voreinstellung ist jetzt `medium`.
- Falsch gelesene Preise sind bei `low` nicht häufiger als bei `medium` (2,1 % gegenüber 3,7 % unbestätigt), es geht nur ums Auslassen.

## Nachtrag 29.11.2026: Schiedsrichter-Lesung, Ergebnis des Volllaufs

- Jede Stelle, an der Claude und die Texterkennung verschieden lesen, bekommt eine dritte Lesung (`schiri-senden`): ein Ausschnitt mit rot umrahmter Zeile bis zum Spaltenrand. Zwei gleiche Lesungen gelten (`apply_verdicts`).
  - Preis abweichend: Claude bestätigt, oder der Preis wird übernommen (Prüfstatus `korrigiert`).
  - Lücke: Claude hat die Zeile (Lesefehler der Texterkennung), oder sie wird unter der Nachbarzeile nachgetragen (`nachgetragen`, bei abweichender Überschrift zusätzlich `serie_pruefen`).
  - Zeile nur bei Claude: Suche auf der ganzen Seite (`schiri-suche`). Eine Änderung braucht die Texterkennung als Stütze.
- Offene Stellen erneut lesen: `schiri-senden --nochmal-offen preis,luecke`. Jedes Ergebnis steht in `arbeit/schiri-ergebnis.csv`.
- Ergebnis 2027:
  - 659 Preisseiten, 47.114 Katalogzeilen, 166.143 Hefte in der Sandbox-DB.
  - Von 1.942 Abweichungen: 1.620 bestätigt, 64 korrigiert, 90 nachgetragen, 168 offen zur Prüfung von Hand.
  - Claude-Kosten insgesamt 94,39 $ (Batch).
- Offene Stellen tragen in der DB den Prüfstatus `preis_unbestaetigt`. Der Preisvorschlag zeigt dann „bitte im Katalog prüfen“.

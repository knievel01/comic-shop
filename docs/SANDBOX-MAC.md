# Sandbox auf dem MacBook mit OrbStack

Gemäß ADR-0027 (ersetzt ADR-0027): Die Sandbox läuft als **Docker Compose in OrbStack**, ohne K3s.
Alles dafür liegt im Repo: `infra/sandbox-orbstack/compose.yaml` und `scripts/sandbox-orbstack.sh`.
Jede Änderung an comic-helper, Workflows und `config/pricing.yaml` kommt zuerst hierher (ADR-0027),
danach auf den Comic-Rechner. Die Sandbox nutzt nie Produktivdaten.

## Ziel

Postgres, n8n und comic-helper laufen lokal. Ein Foto im Hochladen-Formular wird erkannt, erscheint in der
Review-Oberfläche und lässt sich in den Shopify-Entwicklungsshop übernehmen.

- n8n: <http://localhost:5678/>
- Review-Oberfläche: <http://localhost:8080/review/>

Beide Ports sind nur an `127.0.0.1` gebunden, im WLAN ist nichts erreichbar.

## Stand

Im Repo fertig, **unter Linux mit Docker 29 getestet**: Compose-Datei, Skript, Start bis „healthy“ aller drei
Container, Netzwerk-Alias für die Workflows, Import der vier Workflows in n8n.

**Auf dem Mac mit OrbStack noch nicht ausprobiert.** Nicht getestet ist auch ein kompletter Durchlauf mit echtem
Bucket, Anthropic-Key und Shopify-Entwicklungsshop. Ohne `S3_BUCKET` antwortet die Review-Seite mit 500.

## Schritte

### 1. OrbStack installieren
- `brew install --cask orbstack`, OrbStack einmal starten. Die Docker-CLI mit Compose kommt mit.
- Prüfung: `docker compose version` und `docker info` laufen ohne Fehler.

### 2. Geheimnisdatei anlegen
```bash
scripts/sandbox-orbstack.sh env
```
Legt `~/.config/comics/comics.env` (Rechte 600) aus `.env.example` an und erzeugt `N8N_ENCRYPTION_KEY`,
`POSTGRES_PASSWORD` und `HELPER_TOKEN` zufällig. `WEBHOOK_URL` und `REVIEW_BASE_URL` zeigen auf `localhost`.
Danach im Editor mindestens `S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` und `ANTHROPIC_API_KEY` eintragen.
Shopify nur mit Entwicklungsshop. Format `NAME=wert`, keine Anführungszeichen. Werte nicht in Chats oder Tickets kopieren.
Der Test-Bucket ist ein eigener, nicht der Produktiv-Bucket (ADR-0027).

### 3. Starten
```bash
scripts/sandbox-orbstack.sh up
```
Baut das comic-helper-Image und startet alles. Bei einer Codeänderung dasselbe Kommando noch einmal: Compose baut neu und
ersetzt nur den geänderten Container.
- Prüfung: `scripts/sandbox-orbstack.sh status` zeigt drei Container `healthy`.

### 4. n8n einrichten
1. <http://localhost:5678/> öffnen und gleich das Owner-Konto anlegen (nur für die Sandbox).
2. Credentials mit **genau diesen Namen** anlegen: „Comic Helper Token“ (*Header Auth*, Name `X-Helper-Token`, Wert =
   `HELPER_TOKEN` aus der Geheimnisdatei) und, nur für Tagesmail und Fehler-Alarm, „SMTP Comics“.
3. Workflows importieren:
   ```bash
   scripts/sandbox-orbstack.sh import
   ```
4. Credentials zuordnen und Workflows aktivieren. Sinnvoll: **01** (Scan-Ingest und Erkennung) und **02**
   (Bestätigt → Shopify, nur mit Shopify-Zugang in `comics.env`); **04** und **99** nur mit SMTP. Schreibt die Sandbox in den
   Shop der Produktion, trennt `compose.yaml` sie davon: SKU-Präfix `cmx-sbx-` (`SKU_PRAEFIX`) und Produkte nur als
   Entwurf (`SHOPIFY_PRODUKT_STATUS=DRAFT`) ohne den Tag `ebay-pending` (`EBAY_TAG_NEU` leer). Gibt es ein Test-Heft im
   selben Zustand im Shop schon, zählt die Sandbox die **echte Menge** hoch (Handle aus Titel und Zustand): dafür einen nicht vorhandenen Titel nehmen. Aktiv-Zustand liegt in der
   n8n-Datenbank, nicht im Repo (dort bleibt `active: false`). Aktivieren per CLI statt Oberfläche (n8n 2.x, geprüft am
   29.11.2026 mit 2.46), Workflow 01 hat die ID `cmxScanIngest001`:
   ```bash
   docker exec comics-sandbox-n8n-1 n8n publish:workflow --id=cmxScanIngest001
   docker restart comics-sandbox-n8n-1   # sonst greift die Aktivierung nicht
   ```
   Das Credential geht ebenfalls ohne Oberfläche: eine JSON-Liste mit `id` `cmxHelperToken01`, `name`
   „Comic Helper Token“, `type` `httpHeaderAuth` und `data` `{"name": "X-Helper-Token", "value": <HELPER_TOKEN>}` per
   `docker exec -i … sh -c 'cat > /tmp/cred.json'` hineinreichen, `n8n import:credentials --input=/tmp/cred.json`,
   danach die Datei löschen. Das Token nie in die Shell-Historie schreiben.
   Woran man es merkt, wenn das fehlt: Hochgeladene Hefte bleiben auf „Wartet auf Workflow 01“, und das n8n-Log meldet
   `The requested webhook "POST scan-neu" is not registered`.
5. Ändert die Sandbox bewusst einen Workflow, der ins Repo soll: in n8n exportieren und committen wie in
   `docs/BETRIEB.md` (ohne Credentials, niemals `--decrypted`).

Die Workflows rufen `http://comic-helper.comics.svc.cluster.local:8080` auf. Der Compose-Container trägt diesen Namen
als Alias, es ist nichts an den Workflows zu ändern.

### 5. Erster Test
In der Review-Oberfläche **Hochladen**, ein Foto vom Cover und eins von der Rückseite wählen. Der comic-helper legt die
zweiseitige PDF unter `eingang/{UUID}.pdf` mit `status=neu` ab (ADR-0007). Workflow 01 holt sie innerhalb weniger
Minuten ab; danach steht das Exemplar unter „Zu prüfen“.

### 6. Täglicher Betrieb
| Aufgabe | Befehl |
| --- | --- |
| Logs | `scripts/sandbox-orbstack.sh logs [comic-helper\|n8n\|postgres]` |
| Stoppen, Daten behalten | `scripts/sandbox-orbstack.sh down` |
| Alles löschen (n8n-Datenbank weg) | `scripts/sandbox-orbstack.sh reset` |

`restart: unless-stopped` startet die Container nach einem Neustart von OrbStack wieder. OrbStack selbst lässt sich in
dessen Einstellungen beim Login starten. Schläft der Mac, stehen die Container still; laufende Tests also wach halten
(`caffeinate -i`).

### Preiskatalog (Aurora DSQL)
Die Katalogpreise (ADR-0004, ADR-0011) liegen in Aurora DSQL (`infra/aws-katalog`), dieselbe Datenbank wie in Produktion,
von der Sandbox nur gelesen (Ausnahme zu „keine gemeinsamen Daten“, ADR-0027: es sind Referenzdaten). `compose.yaml` setzt
`KATALOG_DSN` und `KATALOG_ROLE_ARN`; ein Geheimnis ist nicht dabei: der comic-helper übernimmt die IAM-Rolle mit den
Sandbox-Schlüsseln aus `comics.env` und meldet sich mit einem Token als Datenbankrolle `katalog_leser` an. Geladen wird
vom Mac aus mit dem Profil `admin`, siehe `docs/BETRIEB.md`, Abschnitt „Katalog neu laden“. Ohne AWS-Zugang oder bei einem
Fehler läuft die Erkennung normal weiter, nur ohne Katalogvorschlag.

Rückfall ohne AWS: lokale Datenbank `katalog` im Sandbox-Postgres (nur über `127.0.0.1:5433` erreichbar). In `compose.yaml`
den lokalen DSN aus dem Kommentar eintragen, `KATALOG_ROLE_ARN` weglassen und laden:
```bash
python scripts/katalog/laden.py --dsn "host=localhost port=5433 dbname=katalog user=n8n password=$(grep ^POSTGRES_PASSWORD= ~/.config/comics/comics.env | cut -d= -f2-)" --csv scripts/katalog/arbeit/eintraege.csv
```
Nach dem Laden den comic-helper neu starten (`docker restart comics-sandbox-comic-helper-1`), er hält die Serienliste
sonst bis zu 24 Stunden. Nach `scripts/sandbox-orbstack.sh reset` ist die lokale Datenbank weg: einfach neu laden.

### 7. Vom Handy erreichen (optional, nicht Teil von ADR-0027)
Die Ports sind absichtlich nur lokal. Wer die Sandbox unterwegs braucht, installiert Tailscale auf dem Mac und
veröffentlicht die Review-Seite nur im Tailnet (geprüft am 29.11.2026 mit der Tailscale-App für macOS):
```bash
/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg --yes --http=80 8080
```
Danach ist sie mit eingeschaltetem VPN unter `http://<Mac-Name>.<tailnet>.ts.net/review/` erreichbar (MagicDNS; die nackte
Tailscale-IP liefert 404). HTTP reicht, der Verkehr im Tailnet ist verschlüsselt. Abschalten:
`… Tailscale serve --http=80 off`. Die Freigabe bleibt über Neustarts bestehen, bis sie abgeschaltet wird.
Ports auf `0.0.0.0` zu öffnen ist keine Lösung: Ohne `REVIEW_PASSWORD` könnte dann jedes Gerät im Netz Comics bestätigen
und hochladen.

## Was die Sandbox nicht prüft

Kubernetes-Besonderheiten aus `infra/k3s`: Ingress-Pfade, `securityContext`, Probes, Secret-Einbindung, Volumes. Änderungen an
`infra/k3s/` und `os/` werden gerendert (`kubectl kustomize infra/k3s`) und beim ersten Rollout bewusst auf dem
Comic-Rechner beobachtet (ADR-0027). Außerdem: `arm64` hier gegen `amd64` auf dem Comic-Rechner.

Die Image-Versionen von Postgres und n8n stehen in `infra/k3s/base/` **und** in `infra/sandbox-orbstack/compose.yaml`.
Wer eine ändert, ändert beide.

## Abnahme

- [ ] `scripts/sandbox-orbstack.sh up` läuft auf dem Mac durch, alle drei Container sind `healthy`.
- [ ] Ein Foto läuft über **Hochladen** bis zur Bestätigung, mit Test-Bucket und Entwicklungsshop.
- [ ] Nach einem Neustart von OrbStack sind die Container wieder oben.
- [ ] `~/.config/comics/comics.env` hat Rechte 600, nichts davon steht im Repo.

## Risiken

- **Schlafmodus:** Die Sandbox ist aus, sobald der Mac schläft.
- **Unterschied zum Zielaufbau:** siehe oben; Fehler, die nur in Kubernetes auftreten, fallen erst auf dem Comic-Rechner auf.
- **Apple-Silicon-spezifisch:** Alle verwendeten Images (Postgres, n8n, python-slim) haben `arm64`-Varianten; ein neues Paket im
  `comic-helper` könnte das ändern.

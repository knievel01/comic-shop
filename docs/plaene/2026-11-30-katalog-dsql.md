# Preiskatalog in AWS (Aurora DSQL) – Umsetzungsplan

> **Für ausführende Agenten:** REQUIRED SUB-SKILL: superpowers:executing-plans. Schritte mit Checkbox (`- [ ]`).
> Repo `/Users/roman/Documents/work/comic-shop`. Gearbeitet wird im Worktree `scratchpad/wt-katalog`, dort zuerst `git fetch && git reset --hard origin/main` (Stand 67a102e). Der Haupt-Checkout steht auf einem fremden Branch. Commit nach `main` ohne PR, gepusht wird nur nach Romans OK. Tests zuerst (erst rot, dann grün), ADRs in der Commit-Message. Dieser Plan kommt als `docs/plaene/2026-11-30-katalog-dsql.md` ins Repo.

## Context

Der Katalog 2027 (166.143 Hefte) liegt bisher nur im Sandbox-Postgres auf Romans Mac. Der Laden sucht Preise deshalb weiter per Websuche, das kostet etwa 0,29 $ je Comic (ADR-0011). Roman will die Katalog-DB jetzt in AWS: Laden und Sandbox lesen sie, die Websuche gibt es nur noch per Knopf. Im Plan vom 29.11. war Aurora DSQL dafür gewählt und geparkt. Laut Recherche kostet es im Freikontingent laufend 0 $.

**Goal:** Der Comic-Rechner im Laden schlägt Preise aus dem Katalog vor. Die DB liegt in Aurora DSQL in eu-central-1.

**Architecture:**
- Ein DSQL-Cluster und eine IAM-Rolle `comics-katalog-leser` entstehen per Terraform in einem eigenen Stack `infra/aws-katalog/`.
- Der comic-helper übernimmt diese Rolle per STS mit den AWS-Schlüsseln, die der Pod schon hat (`comics-prod-app`, in der Sandbox `comics-sandbox-app`). Mit den Rollen-Zugangsdaten erzeugt er einen IAM-Token und verbindet sich damit als DB-Rolle `katalog_leser`.
- Der DSN und die Rollen-ARN sind keine Geheimnisse. Sie stehen im K3s-Manifest und in `compose.yaml`.
- `laden.py` lädt vom Mac aus mit dem Profil `admin` als DB-Rolle `admin`.

**Warum eine IAM-Rolle statt der vorhandenen IAM-User:** Die aktuelle DSQL-Doku verlangt für `AWS IAM GRANT` eine IAM-*Rolle*. IAM-User werden nur in einem alten Handbuch erwähnt. Wir nehmen deshalb den dokumentierten Weg.

**Tech Stack:**
- Terraform mit hashicorp/aws ~> 6.0; `aws_dsql_cluster` gibt es seit Provider 5.100
- boto3 1.43 mit den Clients `sts` und `dsql`
- psycopg 3.3

## Entscheidungen

- **Sandbox und Laden lesen dieselbe DSQL-DB, nur lesend.** Das hat Roman am 30.11. entschieden. ADR-0027 bekommt dafür eine Ausnahme für Referenzdaten. Der lokale Postgres-Katalog bleibt als Rückfall, wenn `KATALOG_DSN` auf ihn zeigt.
- **Eigener Terraform-Stack statt `infra/aws`.** Der Produktions-State liegt im Passwort-Manager und enthält Schlüssel, der neue Stack braucht ihn nicht. Er liest die vorhandenen IAM-User nur per `data "aws_iam_user"` und hängt ihnen eine Richtlinie `sts:AssumeRole` an.
- **`marktpreis.automatisch: false`** (Plan vom 29.11.): Die Websuche läuft dann in beiden Umgebungen nur noch per Knopf.
- **Neu laden einmal im Jahr** per `DROP TABLE` und Neuaufbau. In den etwa 5 Minuten gibt es keinen Katalogvorschlag, die Erkennung läuft trotzdem weiter.

## Global Constraints

- **Geheimnisse:** keine im Repo (ADR-0003). Der State von `infra/aws-katalog` enthält keine Schlüssel. Er bleibt lokal, Roman sichert ihn im Passwort-Manager.
- **Katalogdaten:** nie ins Git. Gesichert werden sie in `s3://comics-scans-roman-prod-0001/katalog/2027/`. Nicht unter `backup/` ablegen, das wird nach 90 Tagen gelöscht.
- **DSQL-Grenzen:**
  - kein `CREATE DATABASE`, also `dbname=postgres` und Schema `public`
  - Index nur per `CREATE INDEX ASYNC` und `SELECT sys.wait_for_job(id)`
  - höchstens 3000 Zeilen je Transaktion, also Blöcke zu 500
  - DDL einzeln mit autocommit
- **Token:** pro Verbindung neu, weil `_connect` sowieso je Abfrage verbindet. Ein Token gilt 15 Minuten. `assume_role` ist ein STS-Aufruf von etwa 100 ms, zweimal je Erkennung. Bei rund 2.000 Comics im Monat lohnt sich kein Cache.
- **Netz:** Der Comic-Rechner darf nach außen verbinden (ufw `outgoing allow`, `os/ansible/roles/base/tasks/main.yml:73`).
- **Rollout:** `ssh -i ~/.ssh/id_ed25519_comics comicadmin@192.168.40.120 'sudo comics-update --tags apps'` (ADR-0027).

## Review Focus

1. **Schlüssel fehlen oder AssumeRole wird abgelehnt:** kein Katalogvorschlag, Warnung im Log, die Erkennung läuft weiter. Test in Aufgabe 1.
2. **DSN zeigt auf lokales Postgres (Rückfall):** kein STS-Aufruf und kein Token. Test in Aufgabe 1.
3. **`user=admin` (laden.py):** Hier ist der Admin-Token mit den eigenen Zugangsdaten nötig, ohne AssumeRole. Test in Aufgabe 1.
4. **Zweites Laden:** gleiche Zeilenzahl, die Rolle besteht weiter, `GRANT SELECT` ist nach dem `DROP TABLE` wieder gesetzt. Prüfung in Aufgabe 3.
5. **DSQL-Cluster nicht erreichbar:** höchstens 5 s Wartezeit je Verbindung (`connect_timeout=5`), danach geht es ohne Katalog weiter. Prüfung in Aufgabe 4 (Fehlerfall).

---

### Aufgabe 1: Token-Verbindung (comic-helper und laden.py)

**Files:** `services/comic-helper/comic_helper/katalog.py`, `config.py`, `tests/test_katalog.py`, `scripts/katalog/laden.py`, `scripts/katalog/test_laden.py`

**Interfaces – Produces:** `katalog.conninfo(dsn: str, role_arn: str = "") -> str`
- Host `*.dsql.<region>.on.aws` ohne `password` und `user=admin`: `generate_db_connect_admin_auth_token(host, region)` mit den eigenen Zugangsdaten.
- Host `*.dsql.<region>.on.aws` ohne `password`, anderer User:
  - mit `role_arn`: `sts.assume_role(RoleArn=role_arn, RoleSessionName="comic-helper", DurationSeconds=900)`, dann eine `boto3.Session` mit diesen Zugangsdaten und daraus `client("dsql").generate_db_connect_auth_token(host, region)`
  - ohne `role_arn`: dasselbe mit den eigenen Zugangsdaten
- In beiden DSQL-Fällen: DSN plus `password=<token>` und `sslmode=require`.
- Jeder andere DSN bleibt unverändert.
- `Catalog(dsn, role_arn="")` reicht `role_arn` an `_connect` weiter. Der Wert kommt aus der neuen Einstellung `Settings.katalog_role_arn` (Variable `KATALOG_ROLE_ARN`), die `app.get_katalog` übergibt.

- [ ] Tests mit Fake-`boto3` per monkeypatch:
  - `test_conninfo_assumes_role_for_reader`: Die Rolle wird übernommen, der Token kommt von der Nicht-Admin-Methode, im DSN steht `sslmode=require`.
  - `test_conninfo_uses_admin_token_for_admin`: Admin-Methode, kein STS-Aufruf.
  - `test_conninfo_leaves_local_postgres_alone`
  - `test_suggest_returns_none_when_role_fails`: `assume_role` wirft `ClientError`, dann kommt `None` zurück und eine Warnung steht im Log. Dafür fängt `suggest` neben `psycopg.Error` auch `botocore.exceptions.BotoCoreError` und `ClientError` ab.
- [ ] Die Tests laufen rot. Dann umsetzen, danach grün: `cd services/comic-helper && python -m pytest -q`.
- [ ] `laden.py`, die Tests zuerst in `test_laden.py`:
  - reine Funktion `ddl(dsql: bool) -> list[str]`; bei DSQL `CREATE INDEX ASYNC`
  - Bei DSQL entfällt `ensure_database`, nach dem Index wird `sys.wait_for_job` abgewartet.
  - Neue Option `--leser ROLLE ARN`:
    - `CREATE ROLE ROLLE WITH LOGIN`, wenn die Rolle in `pg_roles` fehlt
    - `AWS IAM GRANT ROLLE TO 'ARN'` (wenn die Zuordnung schon besteht, wird der Fehler ignoriert)
    - `GRANT USAGE ON SCHEMA public TO ROLLE`
    - nach dem Laden `GRANT SELECT ON eintrag TO ROLLE`
  - `laden.py` nutzt `katalog.conninfo` und importiert es wie heute `series_key`.
- [ ] `python -m pytest -q scripts/katalog` grün. Commit: „Katalog: IAM-Token und Leserolle für Aurora DSQL (gemäß ADR-0004)“.

### Aufgabe 2: Terraform-Stack `infra/aws-katalog`

**Files (neu):** `infra/aws-katalog/{versions.tf,main.tf,variables.tf,outputs.tf,README.md}`. `.gitignore` bekommt den State und `.terraform/`. CI: `terraform validate` und `fmt -check` auch für diesen Ordner in `.github/workflows/test.yml`.

- Ressourcen:
  - `aws_dsql_cluster.katalog`: `deletion_protection_enabled = true`, Tag `project=comic-shop`
  - `data "aws_iam_user"` für jeden Namen in `var.leser_user` (Standard `["comics-prod-app", "comics-sandbox-app"]`)
  - `aws_iam_role.katalog_leser` mit dem Namen `comics-katalog-leser`:
    - Vertrauensrichtlinie: genau diese User-ARNs als Principal
    - Inline-Richtlinie: `dsql:DbConnect` auf die Cluster-ARN
  - `aws_iam_user_policy` „katalog-assume“ je User: `sts:AssumeRole` auf die Rollen-ARN
- Outputs:
  - `endpoint`
  - `role_arn`
  - `katalog_dsn` = `host=<endpoint> port=5432 dbname=postgres user=katalog_leser`
- [ ] `brew install hashicorp/tap/terraform`, danach `terraform -chdir=infra/aws-katalog init` und `validate`.
- [ ] **Haltepunkt Roman:** Ich zeige ihm `AWS_PROFILE=admin terraform plan`. `apply` erst nach seinem OK.
- [ ] Roman legt den State in den Passwort-Manager. Commit: „Katalog-DB in Aurora DSQL per Terraform (gemäß ADR-0004)“.

### Aufgabe 3: Laden, Leserolle, Sicherung

- [ ] **Probe zuerst:** `laden.py --leser` mit einer Mini-CSV von 3 Zeilen. Danach mit den Sandbox-Schlüsseln aus `~/.config/comics/comics.env` und `KATALOG_ROLE_ARN` per `katalog.conninfo` verbinden und `SELECT count(*) FROM eintrag` ausführen. Schlägt das fehl, ist das ein Haltepunkt.
- [ ] Voll laden:
  ```
  AWS_PROFILE=admin python scripts/katalog/laden.py \
    --dsn "host=<endpoint> dbname=postgres user=admin" \
    --csv "/Users/roman/Documents/Comic Katalog/auswertung-2027/eintraege.csv" \
    --leser katalog_leser <role_arn>
  ```
  Erwartet: 166.143 Einträge. Ein zweiter Lauf ergibt dieselbe Zahl, und die Leserolle liest weiter.
- [ ] Sichern:
  - `AWS_PROFILE=admin aws s3 cp …/eintraege.csv s3://comics-scans-roman-prod-0001/katalog/2027/eintraege.csv`
  - dazu `roh.tar.gz` aus `auswertung-2027/` (`claude.json` je Seite)

### Aufgabe 4: Sandbox auf DSQL

**Files:** `infra/sandbox-orbstack/compose.yaml`, `docs/SANDBOX-MAC.md`

- [ ] Beim comic-helper `KATALOG_DSN` auf `katalog_dsn` und `KATALOG_ROLE_ARN` auf `role_arn` setzen. Die AWS-Schlüssel kommen schon aus `comics.env`. Prüfen, dass `AWS_REGION` im Container ankommt.
- [ ] `scripts/sandbox-orbstack.sh build` und `up`, dann ein Heft mit bekanntem Eintrag hochladen. Erwartet: „Katalog 2027, S. …“, die Quelle `katalog` und keine Websuche.
- [ ] Fehlerfall: Für einen Lauf den Host falsch setzen. Die Erkennung läuft trotzdem durch, im Log steht „catalog lookup failed“.
- [ ] Doku: Der lokale Katalog ist nur noch der Rückfall. Commit.

### Aufgabe 5: Produktion

**Files:**
- `infra/k3s/base/comic-helper.yaml`: `env` bekommt `KATALOG_DSN` und `KATALOG_ROLE_ARN`
- `config/pricing.yaml`: `marktpreis.automatisch: false`
- ADRs: `docs/adr/0004…` (Referenzdaten in DSQL), `0011…` (Websuche nur per Knopf), `0027…` (Ausnahme Referenzdaten)
- Doku: `docs/PREISFINDUNG.md`, `docs/BETRIEB.md` (Abschnitt „Katalog neu laden“), `docs/PLAN.md`

- [ ] `kubectl kustomize infra/k3s >/dev/null` läuft durch, alle Suiten sind grün. Commit: „Preiskatalog in Produktion, Websuche nur per Knopf (gemäß ADR-0004, ADR-0011, ADR-0027)“.
- [ ] **Haltepunkt Roman:** Push und Rollout erst mit seiner Freigabe. Dann den Rollout-Befehl per SSH ausführen.
- [ ] Prüfen, nur lesend: Der Pod läuft und im Log steht keine Katalog-Warnung. Roman oder Sepp erfassen ein Heft und sehen den Katalogvorschlag.

## Verifikation

- Alle Suiten grün: comic-helper, `scripts/katalog`, comic-pedal, dazu `terraform validate` und `kubectl kustomize`, auch in der CI
- In DSQL 166.143 Zeilen, auch nach einem zweiten Laden; die Leserolle liest danach weiter
- Sandbox: einmal mit Treffer, einmal mit kaputtem Host
- Laden: Katalogvorschlag bei einem echten Heft
- Nach einer Woche die Kosten im Cost Explorer prüfen. Erwartet sind 0 $ im Freikontingent.

## Nicht in diesem Plan

- Trefferquote gegen echte Comics (Aufgabe 9 vom 29.11.)
- Aufräumen der alten IAM-User `comics-app` und `comics-scan-upload`
- Budget-Alarm

## Quellen

- https://docs.aws.amazon.com/aurora-dsql/latest/userguide/using-database-and-iam-roles.html („You must use an IAM role“)
- https://docs.aws.amazon.com/aurora-dsql/latest/userguide/working-with-create-index-async.html
- https://docs.aws.amazon.com/aurora-dsql/latest/userguide/SECTION_authentication-token.html
- https://dev.classmethod.jp/articles/aurora-dsql-terraform-aws-provider-support/ (`aws_dsql_cluster` ab Provider 5.100)

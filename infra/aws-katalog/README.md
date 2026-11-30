# AWS: Preiskatalog in Aurora DSQL

Legt an: einen Aurora-DSQL-Cluster (`eu-central-1`, Löschschutz an) und die IAM-Rolle `comics-katalog-leser`.
Die in `leser_user` genannten IAM-User (Standard `comics-prod-app`, `comics-sandbox-app`) dürfen die Rolle übernehmen;
die Rolle darf sich am Cluster als Datenbankrolle anmelden (`dsql:DbConnect`). An den Usern selbst ändert der Stack nichts.

Der State enthält keine Schlüssel, nur Ids. Er bleibt lokal (nicht im Git) und gehört in den Passwort-Manager.

```bash
cd infra/aws-katalog
AWS_PROFILE=admin terraform init
AWS_PROFILE=admin terraform plan
AWS_PROFILE=admin terraform apply
terraform output            # endpoint, role_arn, katalog_dsn
```

Danach die Tabelle laden und die Leserolle einrichten: siehe `scripts/katalog/laden.py` (Kopfkommentar) und
`docs/BETRIEB.md`, Abschnitt „Katalog neu laden“. Kosten: im monatlichen Freikontingent von DSQL 0 $.

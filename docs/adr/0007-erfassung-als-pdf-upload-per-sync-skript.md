# ADR-0007: Erfassung als 2-seitige PDF, Upload per Sync-Skript mit UUID

- **Status:** Akzeptiert
- **Datum:** 2026-10-27, konsolidiert 2026-11-13 (enthält frühere ADR-0018, ADR-0030), Fußschalter 2026-11-15

## Kontext
Pro Comic entsteht eine zweiseitige PDF (Cover, Rückseite) mit der UUID als Dateiname in `eingang/`. Ein
FUSE-Mount im Cluster wäre heikel. Der geplante A3-Scanner ist noch nicht da; stattdessen gibt es eine Canon-Kamera.
Einzelne Exemplare sollen auch ohne Station erfassbar sein.

## Entscheidung
- Die Erfassung legt PDFs nach `/srv/scans/neu/`. `comics-scan-sync` (systemd-Timer, 1 min) prüft „nicht mehr in
  Bearbeitung“ und genau 2 Seiten, vergibt die UUID, lädt mit `If-None-Match` und Tag `status=neu` hoch und
  verschiebt lokal nach `hochgeladen/`. Falsche Seitenzahl → `fehler/`. **Die UUID ist die Exemplar-ID** für den
  ganzen Lebenszyklus. n8n holt neue Scans per Polling (2 min), nicht per S3-Event.
- **Standard-Eingang ist die Kamera** (Rolle `camera`, Skript `comics-capture`): Enter löst die Canon per gphoto2/USB aus,
  erst Cover, dann Rückseite; Ergebnis ist dieselbe 2-seitige PDF. Ein SANE-Scanner bleibt möglich.
- **Auslösung per Fußschalter** (Rolle `camera`, Dienst `comics-pedal`, `services/comic-pedal/`): Schalter 1 legt
  `/srv/scans/erfassung/<uuid>/` an (ein Heft), Schalter 2 löst die Kamera aus (Canon über eine offene python-gphoto2-Sitzung in den Kamera-Speicher, Rückfall SD-Karte und Kommandozeile, nur ohne Canon die Webcam; ein Canon-Fehler ist ein Fehler, kein Webcam-Bild) und
  legt das Foto in den Ordner. Der nächste Druck auf Schalter 1 oder 5 Minuten Ruhe schließen den Ordner: erstes Foto =
  Cover, letztes = Rückseite, daraus `neu/<uuid>.pdf` (2 Seiten, die Erkennung bleibt unverändert). **Der Ordnername ist
  die Exemplar-ID**; `comics-scan-sync` übernimmt die UUID aus dem PDF-Namen. Nach der Erkennung benennt der Root-Schritt
  `comics-folder-rename` (`ExecStartPost=+` derselben Unit) den Ordner nach dem Shop-Handle um
  (`GET /api/scans/{id}/handle`) und verschiebt ihn nach `hochgeladen/`. Die Seite „Hochladen“ zeigt den Stand
  (Dienst antwortet nur auf `127.0.0.1:8099`). `comics-capture` im Terminal bleibt möglich.
- **Freistellen der Shop-Bilder** (`pdf.freistellen`, beim Erkennen): Ist am Bildrand eine einfarbige Unterlage zu
  sehen (dunkle Unterlage unter der Kamera, auch das weiße Scannerbett, auch mit Lichtverlauf), wird das Heft danach
  ausgeschnitten.
  Sonst schneidet der Dienst nach dem Rahmen, den Claude im selben Erkennungsaufruf liefert (`cover_rahmen`,
  `rueckseite_rahmen`, relativ 0..1, kein Zusatzaufruf). Rundum kommt ein weißer Rand von `bilder.rand_anteil`
  (4 %, ca. 1 cm) der Kante. Bleibt im Rahmen noch Unterlage übrig, wird sie enger weggeschnitten. Im selben Aufruf nennt
  Claude die Drehung (`cover_drehung`, `rueckseite_drehung`: 0/90/180/270 im Uhrzeigersinn); falsch herum
  gescannte Hefte werden nach dem Zuschnitt aufrecht gestellt (`bilder_drehung` im Sidecar). Die Angabe ist Pflicht
  (kein Leerwert, im Zweifel die wahrscheinlichste Drehung). Die Schräglage von wenigen Grad schätzt das
  Modell nicht (es liefert nur Viertelschritte); sie wird bei einfarbiger Unterlage aus dem Umriss des Hefts
  gemessen (kleinste umschließende Box, ±10°), das unbeschnittene Foto wird um Viertelschritt plus Schräglage
  gedreht und neu freigestellt (`pdf.aufrichten`). Ohne Unterlage bleibt es bei den Viertelschritten. Im Review dreht ein Knopf je Foto von Hand
  (`POST /review/{id}/drehen`, nur solange das Heft offen ist; die Summe steht als `bilder_manuell` im Sidecar). Das Verfahren steht im Sidecar (`bilder_verfahren`) und im Review. Die PDF bleibt
  unverändert.
- **Zweiter Eingang: Foto-Upload** im Review (`/review/hochladen`, z. B. Handyfotos). Der comic-helper baut dieselbe
  2-seitige PDF und legt sie wie der Sync-Weg in `eingang/` ab. Der comic-helper darf schon dorthin schreiben:
  kein neuer Dienst, kein neuer Schlüssel.

## Konsequenzen
- Der Upload-Schlüssel kann nur schreiben (ADR-0003). Bis zu ~3 Minuten zwischen Aufnahme und Erkennung.
- Die Kamera muss von libgphoto2 mit Fernauslösung unterstützt werden (vorher `comics-capture --probe`).
- Fotos sind schlechter als Scans (Perspektive, Licht); die Prüfung im Review fängt Fehler ab. HEIC wird nicht gelesen.
- Zwei Auslösungen je Comic; Zeit je Comic ist zu messen.
- Die Schalter haben dieselbe USB-ID und werden an der gesendeten Taste unterschieden: `1` (Zahlenreihe oder Keypad) =
  Schalter 1, `2` = Schalter 2. Ein Gerät mit zwei Pedalen genügt (ein defekter USB-Port zwingt nicht zu zwei Geräten);
  die Pedale sind dafür am Gerät zu programmieren. Der Ordnername entsteht aus dem KI-Vorschlag; eine
  spätere Korrektur im Review ändert ihn nicht. Ausbau: `future-improvements/001`.

## Verworfene Alternativen
- s3fs-Mount; S3-Event an Webhook (mehr bewegliche Teile).
- Direkter Browser-Upload mit vorsignierter URL oder eigener Upload-Dienst (PDF muss trotzdem serverseitig entstehen).
- Handy-Upload als Standard (mehr Handarbeit); Kamera per HDMI/Webcam-Modus (schlechtere Qualität).

## Bezug
Rollen `sync`, `camera`; Workflow 01; `comic_helper/pdf.py`, `app.py`

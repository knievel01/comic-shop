# Scannen und Bestätigen – auf einer Seite

## Erfassen mit den Fußschaltern

1. **Schalter 1** treten: neues Heft (Ton). Das Heft aufs Pult legen.
2. **Schalter 2**: Cover fotografieren. Heft wenden, **Schalter 2**: Rückseite. Weitere Fotos sind möglich, das letzte
   gilt als Rückseite.
3. Nächstes Heft: wieder **Schalter 1**. Das letzte Heft des Tages schließt sich nach 5 Minuten Ruhe von selbst.
4. Die Seite „Hochladen“ zeigt am Scan-Rechner groß, welcher Schalter dran ist, dazu Cover und Rückseite des Hefts und
   welche Kamera ausgelöst hat. Ohne Fußschalter geht es genauso: Taste **1** = neues Heft, Taste **2** = Foto
   (Zahlenreihe oder Ziffernblock), oder die beiden Kacheln anklicken. Die Seite muss dafür im Vordergrund sein.
5. Darunter steht „Erfasst seit Start“: jedes Heft seit dem Start des Fußschalter-Dienstes als Kachel mit Cover und
   Stand (Lädt hoch, Erkennung läuft, Prüfen, Fehler, Bestätigt). Ein Klick öffnet die Prüfseite.
6. Klick auf ein Foto öffnet es groß; ein Klick ins Bild zeigt es in 100 % (Schärfe prüfen), Pfeiltasten blättern,
   Esc schließt.

Die Canon wird vor jedem Foto auf „Medium Fine JPEG“ gestellt (3088×2056) und auf die SD-Karte; das Foto wird nicht
mehr umgerechnet, nur verlustfrei um 90° nach rechts gedreht (hochkant; `comics_camera_rotate`). Vertauschte Schalter: Das linke Pedal muss die Taste `1` senden (neues Heft), das rechte die Taste `2` (Foto);
bei vertauschter Zuordnung die Pedale neu programmieren (`docs/INSTALL.md`, „Fußschalter einrichten“).
Senden beide Pedale dieselbe Taste (ab Werk `B`), unterscheidet der Dienst sie am USB-Port: `comics_pedal_port_actions`
(Standard `1.4=neu,1.2=foto`, links am Hub-Port 4 = neues Heft, rechts am Hub-Port 2 = Foto). Die Zuordnung gilt nur für
Geräte, die weder `1` noch `2` senden, und gilt nur, solange die Pedale an diesen Ports stecken.

Das Heft liegt flach auf der **dunklen, einfarbigen Unterlage** und ist ganz im Bild, nicht in der Hand. Dann wird es
für den Shop sauber freigestellt (gleich breiter weißer Rand). Sonst schneidet die KI nach Augenmaß; im Review steht
bei den Bildern, wie geschnitten wurde.

Ein Warnton heißt: Schalter 2 ohne Heft (erst Schalter 1), Kamera nicht erreichbar oder ein Heft mit nur einem Foto
(landet in `fehler/`). Nach der Erkennung heißt der Ordner wie das Heft (`/srv/scans/hochgeladen/<Heft>/`).

### Kamera einrichten (Canon EOS 450D, einmalig)

Die Kamera hängt per USB am Scan-Rechner, WLAN hat sie nicht. Ist sie an, nimmt Schalter 2 die Canon, sonst die Webcam.
Klappt die Canon nicht, gibt es einen Warnton, aber nie heimlich ein Webcam-Bild.

1. USB-Kabel (Mini-B auf USB-A) direkt an den Rechner, nicht über einen Hub.
2. Strom über einen Akku-Dummy mit Netzteil (Canon ACK-E5 oder Nachbau „LP-E5 Dummy“). Eine SD-Karte kann drin
   bleiben; die Fotos gehen aber direkt in den Kamera-Speicher und weiter an den Rechner (schnell, etwa 1 s). Nur wenn
   das einmal scheitert, nimmt der Dienst die SD-Karte.
3. Menü: Abschaltautomatik **Aus**, Qualität **JPEG L** (kein RAW), Rückschau **Aus**, Autom. Drehen **Aus**.
   Steht sie auf RAW, sagt die Seite „Hochladen“ das.
4. Wählrad **Av**, Blende 8, ISO 200–400, Weißabgleich passend zum Licht.
5. Einmal scharf stellen, dann am Objektiv auf **MF** schalten. Die Höhe bleibt gleich, die Schärfe auch.
6. Kamera senkrecht von oben, darunter die dunkle, matte Unterlage. Das größte Heft füllt gut 80 % des Bildes.
   Zwei Lampen seitlich im 45°-Winkel, damit glänzende Cover nicht spiegeln.

Prüfen am Scan-Rechner: `gphoto2 --auto-detect` zeigt „Canon EOS 450D (PTP mode)“.

## Scannen (Scanner)

1. NAPS2 öffnen, Profil **„Comic A3, 2 Seiten“** wählen.
2. **Cover** auflegen → Scannen. **Rückseite** auflegen → Scannen.
3. **Speichern als PDF** in den Ordner `Scans/neu` (Name egal).
   Eine PDF = ein Comic = genau 2 Seiten (erst Cover, dann Rückseite).
4. Nächster Comic. Hochladen passiert automatisch innerhalb einer Minute.

Hat eine PDF nicht genau 2 Seiten, landet sie in `Scans/fehler`. Dann den Comic einfach neu scannen.

## Bestätigen

Im Browser **http://comics-01/review/** öffnen. Die Liste zeigt alle offenen Comics.
„Nachkontrolle“ heißt: Die KI ist sich nicht sicher, also genau hinschauen.

Pro Comic:

1. **Titel, Ausgabe, Verlag** mit dem Bild vergleichen und bei Bedarf korrigieren. **Format** ist eine Auswahl
   (Hardcover oder Softcover, `formate` in `config/pricing.yaml`). Vorausgewählt ist Softcover (`format_standard`);
   Hardcover setzt die KI nur, wenn sie den festen Einband erkennt.
   Auf ein Bild klicken = groß anzeigen, mit der Maus darüberfahren = Lupe.
   Die **Herkunft** prüfen: Sie bestimmt die eBay-Kategorie. Gemeint ist, woher die Serie stammt,
   nicht wo das Heft gedruckt wurde (Asterix ist frankobelgisch, Disney und LTB immer „Disney“, Manga immer „Manga“). Steht
   dort „Nicht sicher erkannt, Vorgabe Deutsch“, bitte selbst wählen. Figuren, Zeichner/Autor, Genre und
   Heldenteam schlägt die KI vor (mehrere mit Komma trennen); was unklar ist, bleibt leer.
   **Lagerposition** eintragen (Pflicht), z. B. `Regal1/Fach2` oder `Postbox4711`. Eine Nummer muss
   dabei sein, „im Lager“ reicht nicht. Der Browser merkt sich den Wert für alle
   weiteren Comics, bis du ihn änderst. Wer morgens anfängt, trägt ihn einmal ein.
2. **Anzahl** prüfen. Es muss nicht jedes Heft einzeln gescannt werden: Bei mehreren gleichen Heften im selben Zustand
   wird eins gescannt und die Stückzahl eingetragen (falls sie beim Hochladen noch nicht angegeben wurde). Gibt es das Heft
   in diesem Zustand im Shop schon, wird dessen Menge hochgezählt; Preis und Bilder des Artikels bleiben, eine andere
   Lagerposition wird angehängt.
   **Zustand** 0–4 wählen. Auf jeder Kachel steht klein, wie viel vom Preis für Zustand 1 gilt; Zustand 4 kostet immer 1 €. Im Zweifel die schlechtere Stufe.
   Nur wenn ein Stapel **mehrere Zustände** hat (Sammelposten), den besten und den schlechtesten anklicken, z. B. 1 und 3:
   Im Shop steht dann „Sammelposten · Zustand 1–3“. Kein Heft darf schlechter sein als die schlechteste Stufe.
3. **Preis Zustand 1**:
   - Oben stehen die Treffer aus dem Preiskatalog, der gelbe ist gewählt. Passt eine andere Auflage besser, die Zeile
     anklicken. **Blau mit „1. Auflage“** nur wählen, wenn das Heft wirklich eine ist (meist im Impressum). Soll
     „Erstauflage“ auch in Titel und Beschreibung stehen, zusätzlich **„Als 1. Auflage kennzeichnen“** anhaken: Das Heft bekommt
     dann einen eigenen Artikel. Ist kein Treffer blau, nennt der Katalog die Auflage nicht. **Ansehen** zeigt die ganze Katalogseite: der Eintrag ist gelb, weitere Treffer darauf sind hellblau; findet der Dienst die Zeile nicht, fehlt die Markierung. Der Knopf **Lupe** vergrößert die Stelle unter der Maus (am Handy: antippen).
   - Sonst auf **Comicguide** klicken, den Preis für **Zustand 1** ablesen und eintragen.
     ZVAB/Booklooker nur zum Vergleichen.
   - Sind die Preise zu niedrig, den **Multiplikator** erhöhen, z. B. 1,5. Er wirkt immer, außer beim
     Preis der automatischen Suche, und bleibt in diesem Browser für alle weiteren Comics gespeichert, bis du ihn änderst.
4. Der Endpreis wird groß angezeigt. Nur einen **eigenen Endpreis** eintragen, wenn Sepp es so will. Er genügt
   allein, der Preis für Zustand 1 darf dann leer bleiben. Aus glatten Beträgen wird automatisch ein Preis mit ,99 (18 → 17,99 €).
5. **Inhaltstext prüfen** (Abschnitt „Inhalt“, nur wenn eingeschaltet): Passt der Text zum Heft? Er soll kurz sein und nichts
   verraten. Steht dort „aus Modellwissen, bitte prüfen“, muss **„Text geprüft“** angekreuzt werden, sonst lässt sich das
   Formular nicht bestätigen. Im Zweifel den Text löschen: leer ist erlaubt und besser als falsch. Mit **„Inhalt neu
   schreiben“** entsteht ein neuer Vorschlag (ersetzt den Text im Feld).
6. **Bestätigen und in den Shop.** Dabei bekommt das Heft seine SKU-Nummer (`cmx-11000`, `cmx-11001` …), sie steht danach im Kopf der Seite. Wird es zu einem vorhandenen Artikel gezählt, gilt im Shop dessen SKU, die Nummer bleibt ungenutzt. Das nächste Exemplar öffnet sich automatisch.

Der Comic kommt danach von selbst in den Shop, als Entwurf mit dem Tag `ebay-pending`. Er ist für Kunden erst sichtbar,
wenn er in Shopify freigegeben ist. In der Liste steht er unter „Zuletzt in den Shop“, ein Klick auf die Kachel öffnet den
Artikel in Shopify.

Auf der Prüfseite blättern die Pfeile links und rechts am Bildschirmrand (oder Alt + Pfeiltaste) durch die Comics, die
noch zu prüfen sind (offene zuerst, dann fehlerhafte, jeweils der älteste zuerst), ohne zurück zur Liste zu müssen.
Oben steht, das wievielte Comic es ist („Comic 3 von 8“); bestätigte Comics sind nicht mehr dabei.

## Wenn etwas nicht stimmt

- Exemplar mit rotem **„Fehler“**: Steht dort „Seiten statt 2“, neu scannen.
  Sonst **„Erneut erkennen“** drücken und nach ein paar Minuten wieder schauen.
- Seite lädt nicht: Rechner an? Netzwerkkabel? Sonst Roman Bescheid geben.
- Falsch bestätigt: Roman Bescheid geben (Exemplar-Nummer steht unter den Bildern).

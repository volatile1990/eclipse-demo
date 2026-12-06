# Eclipse Kino

Startzentrale fürs Heimkino: Filme, Demo-Szenen und Musik per Kachel am Zidoo
starten, bedienbar vom Tablet oder Handy: **https://kino.home.arpa** (Heimnetz
und VPN; `demo.home.arpa` leitet dorthin weiter).

Beim Start eines Titels stellt die Startzentrale die StormAudio passend ein:
Preset, Lautstärke aus einer Pegelmessung und, falls es für den Film einen
gibt, BEQ (Bass-EQ aus dem Katalog von beqcatalogue/ezBEQ).

## So funktioniert es

- **Auswahl = Ordner.** Die Startseite zeigt die Abschnitte aus
  `EDEMO_SECTIONS`, hier **Filme** (`\\unas.home.arpa\Cinema\Movies`) und
  **Demos** (`\\unas.home.arpa\Cinema\Demos\Preview`). Jede Video- oder
  Musikdatei erscheint nach wenigen Sekunden als Kachel, Unterordner als
  Ordner-Kacheln, beliebig tief. Der geöffnete Ordner steht in der Adresse
  (`#/Filme/Unterordner`); Zurück im Browser funktioniert. Die Suche oben
  findet Titel in allen Abschnitten.
- **Der Zidoo spielt direkt von der UNAS.** Die Startzentrale sagt ihm nur,
  welche Datei er öffnen soll; Bild und Ton laufen nicht über den Heimserver.
- **Pro Titel einstellbar** (Bearbeiten → Kachel): Titel, Untertitel,
  Kategorie, bei Demos Start- und Endzeit, die Lautstärke der Storm, ein Preset
  und der BEQ-Eintrag. „Anspielen“ startet die Datei.
- **Alle abspielen** bzw. **Ordner abspielen** gibt es nur bei Demos: erst die
  Dateien des Ordners in der eingestellten Reihenfolge, dann die Unterordner
  alphabetisch.
- **Im Titel spulen** über die Zeitleiste oder mit **−10 s**/**+10 s**.
- **Fernbedienung hat Vorrang.** Startet jemand am Zidoo etwas anderes, mischt
  sich die Startzentrale nicht in die Wiedergabe ein. Ist „Auch beim Start
  über die Fernbedienung des Zidoo einstellen“ an, stellt sie aber die Storm
  für einen am Zidoo gestarteten Titel genauso ein wie beim Start über die
  Kachel (Preset, BEQ, Lautstärke). Was beim Neustart des Dienstes schon
  läuft, bleibt unangetastet.
- Das Einschalten des Kinos bleibt bei Home Assistant. Ist der Zidoo aus,
  zeigt die Seite einen Link dorthin. Ist die Storm im Standby oder schlägt
  etwas fehl, startet der Titel trotzdem und die Seite nennt den Grund.

### Lautstärke aus der Pegelmessung

Der Dienst misst jede Datei einmal im Hintergrund, aber nur, solange der
Zidoo nichts abspielt (beide lesen von der UNAS). Gemessen wird die Lautheit
(EBU R128) des Center-Kanals, also im Wesentlichen der Dialog, über acht
Ausschnitte von je 30 Sekunden; ohne Center die ganze Tonspur. Bei
Dolby-Spuren (AC-3, E-AC-3) liest der Dienst zusätzlich den Dialnorm-Wert aus
dem Datenstrom und rechnet ihn ein, wie es die Storm beim Abspielen tut.

Daraus ergibt sich ein Vorschlag für die Lautstärke: Ein Film mit
durchschnittlichem Dialog bekommt die Grundlautstärke aus den Einstellungen
(Vorgabe −17 dB), ein 4 dB leiserer Film 4 dB mehr. Sobald Filme eine von Hand
eingetragene Lautstärke haben, richten sich die Vorschläge nach diesen. Der
Vorschlag gilt beim Start, wenn der Film keine eigene Lautstärke hat und
„automatisch einstellen“ an ist. Nie lauter als `STORM_MAX_VOLUME` (Vorgabe
−15 dB).

### BEQ

**Zurzeit abgeschaltet (`BEQ_ENABLED=0`).** Der MSO-Import der Storm
(`mso-parser.py`, Stand Dezember 2026) kopiert bei jedem Import das Profil mit
dem übergebenen Namen in ein neues Profil (`BEQ-1`, `BEQ-2`, …) und ersetzt dort
die Parametrik-Bänder der Subs; ein bestehendes Profil füllt er nicht, und die
Steuerschnittstelle kann Profile weder löschen noch deren EQ setzen. Jeder
Film würde also ein Profil hinterlassen. Der folgende Ablauf gilt erst wieder,
wenn es einen Weg gibt, ein festes Profil zu füllen.

BEQ gleicht den Tiefbass aus, den viele Filmabmischungen unterhalb von etwa
30 Hz absenken, mit wenigen Filtern (meist Low-Shelf), die nur für diesen
Film gelten. Die Startzentrale lädt den Katalog von beqcatalogue einmal am Tag
(nur Filme) und schlägt pro Film passende Einträge vor. Zugeordnet wird im
Bearbeiten-Dialog; „Kein BEQ“ merkt sich, dass es keinen gibt.

Ablauf beim Start eines Films mit BEQ:

1. Ist gerade das BEQ-Preset aktiv, wechselt die Storm kurz auf das Preset
   ohne BEQ.
2. Die Filter des Films gehen über den MSO-Import der Storm (`/mso.php`, wie
   bei ezBEQ) in das Profil mit dem eingestellten Namen.
3. Die Storm wählt das BEQ-Preset, danach die Lautstärke.

Ein Film ohne BEQ schaltet zurück auf das Preset ohne BEQ.

**Einmalig an der Storm einrichten** (Weboberfläche `http://192.168.1.163`):

1. Ein Preset **BEQ** anlegen, z. B. als Kopie des üblichen Film-Presets.
2. In diesem Preset ein MSO-Profil mit dem Namen **BEQ** für die
   Subwoofer-Ausgänge verwenden. Der Name steht in der Startzentrale unter
   Einstellungen → BEQ → „Profilname für den Import“.
3. In der Startzentrale unter Einstellungen → BEQ das **BEQ-Preset** und das
   **Preset ohne BEQ** wählen und die Zahl der **Subwoofer-Kanäle** setzen,
   die der MSO-Import füllen soll.
4. Prüfen: einen Film mit BEQ starten und in der Weboberfläche nachsehen, ob
   das Profil die Filter des Films enthält und die eigene Raumkorrektur
   (Dirac) unverändert ist.

## Aufbau auf dem Heimserver

| Teil | Ort |
| --- | --- |
| Container `eclipse-demo` (Python-Standardbibliothek und ffmpeg, UID 10050, nur lesend) | `deploy/compose.yaml`, Netz `nexus_default`, kein eigener Port |
| Cinema-Freigabe, nur lesend eingehängt | `//unas.home.arpa/Cinema` → `/srv/eclipse-demo/media/cinema` (`deploy/systemd/eclipse-demo-cinema.mount`) |
| Einstellungen, Messwerte, BEQ-Katalog | `/srv/eclipse-demo/data/` (`library.json`, `analysis.json`, `beq.json`) |
| HTTPS über die NEXUS-CA | Caddy `nexus-proxy`, Block aus `deploy/Caddyfile.eclipse-demo-site` |
| DNS | `kino.home.arpa` → `192.168.1.175` (UniFi, `deploy/configure_dns.py`); `demo.home.arpa` bleibt für die Weiterleitung |
| Releases | `/opt/eclipse-demo/releases/<commit>`, `current` zeigt auf das aktive |

Geräte: Zidoo `192.168.1.56:9529`, StormAudio `192.168.1.163` (Steuerung
über TCP-Port 23, BEQ über `http://192.168.1.163/mso.php`). Für den
BEQ-Katalog braucht der Container Zugriff auf `raw.githubusercontent.com`.

### Umstellung von Eclipse Demo

Beim ersten Start übernimmt der Dienst die alten Einträge (Titel, Zeiten,
Lautstärken, Reihenfolge) aus `library.json` in den Abschnitt Demos.

```sh
# Mount umstellen
sudo systemctl disable --now 'srv-eclipse\x2ddemo-media-preview.mount'
sudo install -m 0644 deploy/systemd/eclipse-demo-cinema.mount \
  '/etc/systemd/system/srv-eclipse\x2ddemo-media-cinema.mount'
sudo install -d -o 10050 -g 10050 /srv/eclipse-demo/media/cinema
sudo systemctl daemon-reload
sudo systemctl enable --now 'srv-eclipse\x2ddemo-media-cinema.mount'
# Caddy-Block ersetzen; DNS-Eintrag anlegen (configure_dns.py, erst ohne --apply)
```

### Neues Release einspielen

```sh
# auf dem Windows-Rechner im Repository
git archive --format=tar.gz -o eclipse-demo.tar.gz HEAD
scp eclipse-demo.tar.gz heimserver:/tmp/
# auf dem Heimserver
REL=/opt/eclipse-demo/releases/$(git rev-parse --short=12 HEAD)   # Commit vorher notieren
sudo mkdir -p "$REL" && sudo tar -xzf /tmp/eclipse-demo.tar.gz -C "$REL"
sudo ln -sfn "$REL" /opt/eclipse-demo/current
cd /opt/eclipse-demo/current/deploy
sudo EDEMO_IMAGE=eclipse-demo:<commit> docker compose -p eclipse-demo up -d --build
```

## Entwicklung

```sh
python -m unittest discover -s tests -v
```

Die Tests starten den Dienst gegen einen simulierten Zidoo (`tests/mock_zidoo.py`)
und eine simulierte StormAudio samt MSO-Import und BEQ-Katalog
(`tests/mock_storm.py`); `tests/test_kino.py` erzeugt dazu Testfilme mit ffmpeg.
Lokal starten: `EDEMO_DATA=./data EDEMO_MEDIA=<ordner> ZIDOO_HOST=<ip> python app/server.py`.

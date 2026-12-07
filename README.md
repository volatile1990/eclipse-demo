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
- **Fernsteuerung für Luma:** `/api/state` nennt beim laufenden Video Zeichen
  (`playing.token`), Ton- und Untertitelspuren (`playing.tracks`) und die gewählten
  (`playing.audio`/`playing.subtitle`). `POST /api/track {kind, index, token}`
  wechselt die Spur, `POST /api/key {key}` sendet eine Taste (`up down left right ok
  back info menu rewind forward`), `/api/seek` nimmt Sprünge bis sechs Stunden.
  `GET /api/volume` liest die Lautstärke der Storm, `POST /api/volume {step: ±1}`
  ändert sie um 1 dB (nie über die höchste Lautstärke), `{mute: true|false}` schaltet
  stumm.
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
„automatisch einstellen“ an ist.

Der **persönliche Ausgleich** (Einstellungen → Lautstärke) kommt auf jede
Lautstärke, die die Startzentrale setzt, eigene wie vorgeschlagene: −5 dB
heißt alles 5 dB leiser. Die Seite zeigt und nimmt Lautstärken mit Ausgleich;
gespeichert wird der Wert ohne, sodass bei einer Änderung des Ausgleichs alle
Titel mitwandern. Danach gilt die **höchste Lautstärke** (Vorgabe −15 dB),
einstellbar bis zur festen Grenze `STORM_MAX_VOLUME` (Vorgabe −5 dB). Die Seite
nennt, wie viele Filme an diese Grenze stoßen.

### BEQ

BEQ gleicht den Tiefbass aus, den viele Filmabmischungen unterhalb von etwa
30 Hz absenken, mit wenigen Filtern (meist Low-Shelf), die nur für diesen
Film gelten. Die Startzentrale lädt den Katalog von beqcatalogue einmal am Tag
(nur Filme) und ordnet jedem Film automatisch einen Eintrag zu, neuen Filmen
sobald sie im Ordner liegen, allen erneut, wenn der Katalog sich ändert
(`app/beqmatch.py`, Ergebnis in `beq-auto.json`):

- Titel aus dem Dateinamen (auch Szene-Namen wie `Dune.Part.Two.2024.German…`)
  und dem Titel im Container; deutsche Titel und Aliasse der Katalogfilme kommen
  aus Wikidata (`beq-names.json`). Abgefragt werden dort nur die TMDB-Nummern
  des Katalogs, keine Dateinamen.
- Folgennummern müssen passen („Iron Man“ ≠ „Iron Man 2“), die Laufzeit muss
  zum Film passen (trennt Remakes wie Dune 1984/2021; Langfassungen bekommen
  einen Extended-Eintrag, wenn es einen gibt).
- Unter den Einträgen des Films gewinnt der für die abgespielte Tonspur, dann
  der für eine andere Tonspur der Datei (meist die englische), dann der neueste.
  Einträge mit mehr als ±18 dB scheiden aus.
- Ist ein Treffer nicht eindeutig, bleibt der Film ohne BEQ; der Grund steht im
  Bearbeiten-Dialog.

Im Bearbeiten-Dialog lässt sich die Zuordnung überstimmen (anderer Eintrag
oder „Kein BEQ“); „Automatisch“ gibt sie wieder frei.

Ablauf beim Start eines Films mit BEQ:

1. Ist gerade das BEQ-Preset aktiv, wechselt die Storm kurz auf das Preset
   ohne BEQ.
2. Die Filter des Films gehen über die Weboberfläche der Storm (Expert Setup →
   Equalizer) in die 20 Parametrik-Bänder der Sub-Kanäle des Profils **BEQ**;
   übrige Bänder werden ausgeschaltet. Dirac/ART (eigene Tabelle der Storm)
   und alle anderen Profile bleiben unberührt. Jedes Band wird nach dem
   Speichern zurückgelesen.
3. Die Storm wählt das BEQ-Preset, danach die Lautstärke.

Ein Film ohne BEQ schaltet zurück auf das Preset ohne BEQ.

Schutz: Die Startzentrale schreibt nur, wenn das Profil genau einmal existiert,
ausschließlich vom BEQ-Preset benutzt wird und nicht aktiv ist, und nur, wenn
die Sub-Bänder leer sind oder genau dem entsprechen, was sie zuletzt selbst
geschrieben hat (`/srv/eclipse-demo/data/beq-written.json`). Hat jemand die
Bänder von Hand geändert, startet der Film ohne BEQ mit einem Hinweis. Filter
mit mehr als ±18 dB (Grenze der Storm) lehnt sie pro Film ab.

Warum nicht der MSO-Import (`/mso.php`, wie bei ezBEQ)? Er kopiert bei jedem
Import das Profil in ein neues (`BEQ-1`, `BEQ-2`, …); ein festes Profil füllt
er nicht, und die Steuerschnittstelle kann Profile weder löschen noch deren
EQ setzen.

**Einmalig einrichten:**

1. Storm (Weboberfläche `http://192.168.1.163`): Preset **BEQ** mit eigenem
   Profil **BEQ** anlegen, als Kopie des üblichen Film-Presets (hier „Pure“).
   Die Sub-Bänder des Profils BEQ leer lassen.
2. Heimserver: das Expert-Passwort der Storm in
   `/srv/eclipse-demo/secrets.env` eintragen (root:root, 0600):
   `STORM_WEB_PASSWORD=…`, dann den Container neu starten. Ohne diese Datei
   läuft alles außer BEQ.
3. Startzentrale → Einstellungen → BEQ: **BEQ-Preset**, **Preset ohne BEQ**
   und das **BEQ-Profil** wählen.
4. Prüfen: einen Film mit BEQ starten und in der Weboberfläche nachsehen, ob
   die Sub-Kanäle des Profils BEQ die Filter des Films enthalten und Dirac
   unverändert ist.

## Aufbau auf dem Heimserver

| Teil | Ort |
| --- | --- |
| Container `eclipse-demo` (Python-Standardbibliothek und ffmpeg, UID 10050, nur lesend) | `deploy/compose.yaml`, Netz `nexus_default`, kein eigener Port |
| Zugang für Luma („Abspielen auf → Kino (Zidoo)“) | internes Netz `luma-kino` (gehört zu Luma, ohne Routing): Kino `172.31.218.3:8080`, Luma `172.31.218.2`; Luma nutzt nur `/api/health`, `/api/demos`, `/api/state`, `/api/play`, `/api/stop`, `/api/pause` |
| Cinema-Freigabe, nur lesend eingehängt | `//unas.home.arpa/Cinema` → `/srv/eclipse-demo/media/cinema` (`deploy/systemd/eclipse-demo-cinema.mount`) |
| Einstellungen, Messwerte, BEQ-Katalog | `/srv/eclipse-demo/data/` (`library.json`, `analysis.json`, `beq.json`, `beq-names.json`, `beq-auto.json`) |
| HTTPS über die NEXUS-CA | Caddy `nexus-proxy`, Block aus `deploy/Caddyfile.eclipse-demo-site` |
| DNS | `kino.home.arpa` → `192.168.1.175` (UniFi, `deploy/configure_dns.py`); `demo.home.arpa` bleibt für die Weiterleitung |
| Releases | `/opt/eclipse-demo/releases/<commit>`, `current` zeigt auf das aktive |

Geräte: Zidoo `192.168.1.56:9529`, StormAudio `192.168.1.163` (Steuerung
über TCP-Port 23, BEQ über die Weboberfläche `http://192.168.1.163/`). Für den
BEQ-Katalog braucht der Container Zugriff auf `raw.githubusercontent.com`, für
die deutschen Titel auf `query.wikidata.org` (`BEQ_NAMES_URL`, leer = aus).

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
und eine simulierte StormAudio samt Weboberfläche (Equalizer) und BEQ-Katalog
(`tests/mock_storm.py`); `tests/test_kino.py` erzeugt dazu Testfilme mit ffmpeg.
Lokal starten: `EDEMO_DATA=./data EDEMO_MEDIA=<ordner> ZIDOO_HOST=<ip> python app/server.py`.

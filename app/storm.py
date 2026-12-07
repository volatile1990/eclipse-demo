"""StormAudio: Lautstärke und Presets über die TCP-API, BEQ-Filter über die Weboberfläche.

TCP-API (Port 23, StormAudio "ISP TCP/IP API protocol"): Befehle sind Textzeilen,
z. B. ``ssp.vol.[-20.0]``. Beim Verbinden schickt die Storm zuerst alle aktuellen
Werte; Antworten kommen im Format der Lesebefehle zurück.

Den MSO-Import (``/mso.php``, wie ezBEQ) nutzt die Startzentrale nicht: Er kopiert
bei jedem Aufruf das Profil in ein neues („BEQ-1“, „BEQ-2“, …), und die TCP-API
kann Profile nicht löschen. Stattdessen schreibt sie die Sub-Bänder eines festen
Profils so, wie es der EQ-Editor der Weboberfläche tut (siehe unten).
"""
import json
import re
import socket
import time
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

PRESET_LINE = re.compile(r'^ssp\.preset\.list\.\["((?:[^"\\]|\\.)*)",\s*(-?\d+)')
PRESET_NOW = re.compile(r"^ssp\.preset\.\[(-?\d+)\]")
PROCSTATE = re.compile(r"^ssp\.procstate\.\[(\d+)\]")


class StormError(Exception):
    pass


class Session:
    """Eine kurze TCP-Verbindung zur Storm."""

    def __init__(self, host, port=23, timeout=3.0):
        try:
            self.sock = socket.create_connection((host, port), timeout)
        except OSError as e:
            raise StormError(f"StormAudio nicht erreichbar ({e}).")
        self.buf = b""
        self.lines = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.sock.sendall(b"ssp.close\n")
        except OSError:
            pass
        self.sock.close()

    def _read(self, until, quiet=0.25):
        """Liest Zeilen, bis `until(zeile)` zutrifft, die Zeit um ist oder die Storm schweigt."""
        end = time.time() + until[1]
        match = until[0]
        last = time.time()
        while time.time() < end:
            self.sock.settimeout(0.1)
            try:
                data = self.sock.recv(65536)
                if not data:
                    break
                self.buf += data
                last = time.time()
            except socket.timeout:
                if match is None and time.time() - last > quiet:
                    break
                continue
            except OSError:
                break
            *done, self.buf = self.buf.split(b"\n")
            for raw in done:
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self.lines.append(line)
                    if match and match(line):
                        return line
        return None

    def drain(self, seconds=1.2):
        self._read((None, seconds))

    def command(self, text, expect=None, seconds=3.0):
        self.sock.sendall((text + "\n").encode("ascii"))
        return self._read((expect, seconds))


def _ensure_on(session):
    session.drain()
    states = [PROCSTATE.match(l) for l in session.lines]
    states = [int(m.group(1)) for m in states if m]
    if not states:
        line = session.command("ssp.procstate", lambda l: PROCSTATE.match(l) is not None)
        states = [int(PROCSTATE.match(line).group(1))] if line else []
    if not states:
        raise StormError("StormAudio antwortet nicht auf der Steuerschnittstelle.")
    if states[-1] != 2:
        raise StormError("StormAudio ist im Standby; Einstellungen nicht gesetzt.")


def presets(host, port=23):
    """Liefert ({"id", "name"}-Liste, aktive Preset-ID)."""
    with Session(host, port) as s:
        _ensure_on(s)
        s.command("ssp.preset.list", lambda l: l.startswith("ssp.preset.end"))
        current = None
        if not any(PRESET_NOW.match(l) for l in s.lines):
            s.command("ssp.preset", lambda l: PRESET_NOW.match(l) is not None)
        found = {}
        for line in s.lines:
            m = PRESET_LINE.match(line)
            if m:
                found[int(m.group(2))] = m.group(1).replace('\\"', '"')
            m = PRESET_NOW.match(line)
            if m:
                current = int(m.group(1))
        return [{"id": k, "name": v} for k, v in sorted(found.items())], current


def apply(host, port, preset_id=None, volume=None):
    """Wählt ein Preset und/oder setzt die Lautstärke. Gibt die aktive Preset-ID zurück."""
    with Session(host, port) as s:
        _ensure_on(s)
        current = None
        for line in s.lines:
            m = PRESET_NOW.match(line)
            if m:
                current = int(m.group(1))
        if preset_id is not None:
            line = s.command(f"ssp.preset.[{int(preset_id)}]", lambda l: PRESET_NOW.match(l) is not None, 6.0)
            if line:
                current = int(PRESET_NOW.match(line).group(1))
            if current != int(preset_id):
                raise StormError(f"StormAudio hat das Preset {preset_id} nicht übernommen.")
        if volume is not None:
            s.command(f"ssp.vol.[{float(volume):.1f}]", lambda l: l.startswith("ssp.vol."), 2.0)
        return current


VOLUME_NOW = re.compile(r"^ssp\.vol\.\[(-?\d+(?:\.\d+)?)\]")
MUTE_NOW = re.compile(r"^ssp\.mute\.(on|off)$")


def _level(lines):
    volume = muted = None
    for line in lines:
        m = VOLUME_NOW.match(line)
        if m:
            volume = float(m.group(1))
        m = MUTE_NOW.match(line)
        if m:
            muted = m.group(1) == "on"
    return volume, muted


def level(host, port=23, step=None, mute=None, maximum=None):
    """Liest Lautstärke und Stummschaltung; `step` ändert die Lautstärke um so viele dB
    (nie über `maximum`), `mute` schaltet stumm oder wieder laut. Gibt (dB, stumm) zurück."""
    with Session(host, port) as s:
        _ensure_on(s)
        volume, muted = _level(s.lines)
        if volume is None:
            s.command("ssp.vol", lambda l: VOLUME_NOW.match(l) is not None, 2.0)
            volume, muted = _level(s.lines)
        if volume is None:
            raise StormError("StormAudio meldet keine Lautstärke.")
        if step:
            wanted = round(volume + float(step), 1)
            if maximum is not None and step > 0:
                wanted = min(wanted, max(volume, float(maximum)))
            if wanted != volume:
                line = s.command(f"ssp.vol.[{wanted:.1f}]", lambda l: VOLUME_NOW.match(l) is not None, 2.0)
                if not line:
                    raise StormError("StormAudio hat die Lautstärke nicht bestätigt.")
                volume = float(VOLUME_NOW.match(line).group(1))
        if mute is not None and mute != muted:
            line = s.command("ssp.mute." + ("on" if mute else "off"), lambda l: MUTE_NOW.match(l) is not None, 2.0)
            if not line:
                raise StormError("StormAudio hat die Stummschaltung nicht bestätigt.")
            muted = MUTE_NOW.match(line).group(1) == "on"
        return volume, bool(muted)


# ------------------------------------------------------- BEQ über die Weboberfläche
#
# Die Storm speichert pro Profil und Kanal 20 Parametrik-Bänder (Tabelle "eqs").
# Die Weboberfläche (Expert Setup) liest sie mit ``getAllEQsTmpPerChannel`` und
# schreibt sie mit ``saveEqsTmp`` (temp=0) zeilenweise über ihre ID zurück. So
# füllt die Startzentrale die Sub-Bänder eines festen Profils, ohne ein neues
# Profil anzulegen; Dirac/ART liegen in eigenen Tabellen und bleiben unberührt.
# Werte in der Datenbank (Firmware 4.7r3p1, dbVersion 31): Gain = 960 + 10 × dB,
# Frequenz in ganzen Hz, Q in 0,05-Schritten; Typ 0 = aus.

EQ_TYPES = {"LowShelf": 21, "HighShelf": 22, "PeakingEQ": 23}
EQ_OFF = {"type": 0, "frequency": 1000, "gain": 960, "q": 0.25, "bypass": 0}
MAX_GAIN_DB = 18.0
G_STATE = re.compile(r"^\s*g_state\s*=\s*(\{.*\});?\s*$", re.M)
CHANNEL_OPTION = re.compile(r'<option value="(\d+)"[^>]*>\s*\d+\s*::\s*([^<]+?)\s*</option>')


def eq_bands(entry):
    """Wandelt die Filter eines Katalogeintrags in Bänder der Storm um."""
    bands = []
    for idx, f in enumerate(entry["filters"]):
        kind = EQ_TYPES.get(f.get("type"))
        if not kind:
            raise StormError(f"BEQ-Filter {idx + 1} hat einen Typ, den die Storm nicht kennt ({f.get('type')}).")
        freq, gain, q = float(f["freq"]), float(f["gain"]), float(f["q"])
        if not (1 <= freq <= 20000 and abs(gain) <= MAX_GAIN_DB and 0.05 <= q <= 32):
            raise StormError(f"BEQ-Filter {idx + 1} liegt außerhalb des Bereichs der Storm "
                             f"({freq:g} Hz, {gain:+g} dB, Q {q:g}).")
        bands.append({"type": kind, "frequency": int(round(freq)), "gain": 960 + int(round(gain * 10)),
                      "q": round(round(q / 0.05) * 0.05, 2), "bypass": 0})
    return bands


def _band(row):
    return (int(row["type"]), int(row["frequency"]), int(row["gain"]), round(float(row["q"]), 2), int(row["bypass"]))


class WebUI:
    """Angemeldete Sitzung an der Weboberfläche der Storm (Expert Setup)."""

    def __init__(self, base_url, password, timeout=20.0):
        self.base = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        if not password:
            raise StormError("Für BEQ fehlt das Expert-Passwort der Storm (STORM_WEB_PASSWORD).")
        self._open("login.php")
        page, url = self._open("login.php", {"password": password, "connexion": "Login"})
        page, url = self._open("main-speakers.php")
        if "login.php" in url or 'name="password"' in page:
            raise StormError("Die Storm hat das Expert-Passwort nicht angenommen.")
        self.main_page = page

    def _open(self, path, form=None):
        data = None if form is None else urlencode(form).encode()
        req = Request(self.base + path, data=data, headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"} if data else {})
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                return r.read().decode("utf-8", "replace"), r.geturl()
        except HTTPError as e:
            raise StormError(f"Die Weboberfläche der Storm antwortet mit HTTP {e.code} ({path}).")
        except (URLError, OSError) as e:
            raise StormError(f"Die Weboberfläche der Storm ist nicht erreichbar ({e}).")

    def state(self):
        m = G_STATE.search(self.main_page)
        if not m:
            raise StormError("Die Weboberfläche der Storm liefert keine Profilliste (Firmware geändert?).")
        try:
            return json.loads(m.group(1))
        except ValueError:
            raise StormError("Die Profilliste der Storm ist nicht lesbar (Firmware geändert?).")

    def sub_channels(self, zone, profile):
        page, _ = self._open(f"equalizer.php?canal=0&zone={zone}&profile={profile}")
        return [int(v) for v, name in CHANNEL_OPTION.findall(page) if "sub" in name.lower()]

    def bands(self, zone, profile, channel):
        # Die Seite lädt die gespeicherten Bänder des Kanals in den Bearbeitungspuffer.
        self._open(f"equalizer.php?canal={channel}&zone={zone}&profile={profile}")
        raw, _ = self._open("scripts/ajaxMYSQL.php", {"submit": "getAllEQsTmpPerChannel", "canalEQ": channel})
        try:
            rows = json.loads(raw)
        except ValueError:
            raise StormError("Die Storm liefert die EQ-Bänder nicht lesbar (Firmware geändert?).")
        rows = sorted(rows, key=lambda r: int(r["filternumber"]))
        if not rows or any(int(r["zone_profiles_id"]) != profile or int(r["channel"]) != channel for r in rows):
            raise StormError("Die Storm hat für das BEQ-Profil unerwartete EQ-Bänder geliefert; nichts geändert.")
        return rows

    def save(self, rows):
        form = [("submit", "saveEqsTmp"), ("temp", "0")]
        for r in rows:
            for key in ("id", "type", "frequency", "gain", "q", "bypass", "filternumber", "channel",
                        "zone_id", "zone_profiles_id"):
                form.append((f"data[{r['filternumber']}][{key}]", str(r[key])))
        self._open("scripts/ajaxMYSQL.php", form)


def write_beq(base_url, password, profile_name, preset_name, bands, written=None):
    """Schreibt `bands` in die Sub-Kanäle des Profils `profile_name`.

    Sicherungen: Das Profil muss genau einmal existieren, darf nur vom BEQ-Preset
    benutzt werden und gerade nicht aktiv sein. Stehen in seinen Sub-Bändern Werte,
    die weder leer sind noch von der Startzentrale stammen (`written`), bricht die
    Funktion ab, statt Handarbeit zu überschreiben. Gibt die geschriebenen Bänder je
    Kanal zurück (für `written` beim nächsten Mal).
    """
    ui = WebUI(base_url, password)
    st = ui.state()
    profiles = [p for p in st.get("EqList") or [] if p.get("name") == profile_name]
    if len(profiles) != 1:
        raise StormError(f"In der Storm gibt es {'kein' if not profiles else 'mehr als ein'} Profil „{profile_name}“.")
    prof = profiles[0]
    pid, zone = int(prof["id"]), int(prof.get("zone_id") or 2)
    users = sorted({p.get("name") for p in st.get("PresetList") or [] if int(p.get("eq") or 0) == pid})
    if users != [preset_name]:
        raise StormError(f"Das Profil „{profile_name}“ gehört nicht allein zum Preset „{preset_name}“ "
                         f"(benutzt von: {', '.join(users) or 'keinem Preset'}); BEQ nicht geladen.")
    if int(prof.get("active") or 0) or int(st.get("ActiveProfile") or 0) == pid:
        raise StormError(f"Das Profil „{profile_name}“ ist gerade aktiv; BEQ nicht geladen.")
    channels = ui.sub_channels(zone, pid)
    if not channels:
        raise StormError(f"Im Profil „{profile_name}“ gibt es keine Subwoofer-Kanäle.")
    if written is None:
        written = {}
    plan = {}
    for ch in channels:
        rows = ui.bands(zone, pid, ch)
        if len(rows) < len(bands):
            raise StormError(f"Das Profil „{profile_name}“ hat nur {len(rows)} EQ-Bänder für Kanal {ch}.")
        new = [dict(r, **(bands[i] if i < len(bands) else EQ_OFF)) for i, r in enumerate(rows)]
        now = [_band(r) for r in rows]
        mine = [tuple(b) for b in written.get(str(ch), [])]
        if any(b[0] != 0 for b in now) and now != mine and now != [_band(r) for r in new]:
            raise StormError(f"Die Sub-Bänder im Profil „{profile_name}“ wurden außerhalb der Startzentrale "
                             "geändert; BEQ nicht geladen, damit nichts überschrieben wird.")
        plan[ch] = new
    for ch, new in plan.items():
        ui.save(new)
        check = [_band(r) for r in ui.bands(zone, pid, ch)]
        # Was in der Storm steht, gilt als von der Startzentrale geschrieben, auch wenn ein
        # späterer Kanal scheitert; `written` wird deshalb sofort fortgeschrieben.
        written[str(ch)] = [list(b) for b in check]
        if check != [_band(r) for r in new]:
            raise StormError(f"Die Storm hat die BEQ-Bänder für Kanal {ch} nicht wie geschrieben gespeichert.")
    return written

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
        try:
            self.sock.sendall((text + "\n").encode("ascii"))
        except OSError as e:          # Storm hat getrennt (Standby, Neustart)
            raise StormError(f"Die Verbindung zur StormAudio ist abgebrochen ({e}).")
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


def check_on(session):
    """Wartet auf den Zustandsbericht nach dem Verbinden und prüft, dass die Storm an ist."""
    _ensure_on(session)


def read_presets(session):
    """Auf einer geprüften Sitzung: ({"id", "name"}-Liste, aktive Preset-ID laut TCP)."""
    session.command("ssp.preset.list", lambda l: l.startswith("ssp.preset.end"))
    if not any(PRESET_NOW.match(l) for l in session.lines):
        session.command("ssp.preset", lambda l: PRESET_NOW.match(l) is not None)
    found, current = {}, None
    for line in session.lines:
        m = PRESET_LINE.match(line)
        if m:
            found[int(m.group(2))] = m.group(1).replace('\\"', '"')
        m = PRESET_NOW.match(line)
        if m:
            current = int(m.group(1))
    return [{"id": k, "name": v} for k, v in sorted(found.items())], current


def select(session, preset_id=None, volume=None):
    """Auf einer geprüften Sitzung: Preset wählen und/oder Lautstärke setzen. Gibt die aktive Preset-ID zurück."""
    current = None
    for line in session.lines:
        m = PRESET_NOW.match(line)
        if m:
            current = int(m.group(1))
    failure = None
    if preset_id is not None:
        line = session.command(f"ssp.preset.[{int(preset_id)}]", lambda l: PRESET_NOW.match(l) is not None, 6.0)
        if line:
            current = int(PRESET_NOW.match(line).group(1))
        if current != int(preset_id):
            failure = StormError(f"StormAudio hat das Preset {preset_id} nicht übernommen.")
    # Die Lautstärke gilt auch, wenn das Preset nicht umschaltet: sonst liefe der Film mit
    # der (womöglich viel höheren) Lautstärke des vorigen.
    if volume is not None:
        line = session.command(f"ssp.vol.[{float(volume):.1f}]", lambda l: VOLUME_NOW.match(l) is not None, 2.0)
        if line is None:
            raise StormError("StormAudio hat die Lautstärke nicht bestätigt."
                             + (f" {failure}" if failure else ""))
    if failure:
        raise failure
    return current


def presets(host, port=23):
    """Liefert ({"id", "name"}-Liste, aktive Preset-ID)."""
    with Session(host, port) as s:
        _ensure_on(s)
        return read_presets(s)


def apply(host, port, preset_id=None, volume=None):
    """Wählt ein Preset und/oder setzt die Lautstärke. Gibt die aktive Preset-ID zurück."""
    with Session(host, port) as s:
        _ensure_on(s)
        return select(s, preset_id, volume)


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
# Werte in der Datenbank (Firmware 4.7r3p1, dbVersion 31): Gain = 960 + 10 × dB,
# Frequenz in ganzen Hz, Q in 0,05-Schritten; Typ 0 = aus.
#
# Wichtig: Die EQ-Seite eines Profils (equalizer.php?profile=…) schaltet die Storm
# beim Öffnen hörbar auf dieses Profil um. Die Startzentrale öffnet deshalb nur die
# Seite des gerade aktiven Profils und schreibt die Bänder mit dem „Copy to“ des
# EQ-Editors (``copyequalizer``) direkt in die Sub-Kanäle anderer Profile; das
# schaltet nichts um. Dirac/ART liegen in eigenen Tabellen und bleiben unberührt.

EQ_TYPES = {"LowShelf": 21, "HighShelf": 22, "PeakingEQ": 23}
EQ_OFF = {"type": 0, "frequency": 1000, "gain": 960, "q": 0.25, "bypass": 0}
MAX_GAIN_DB = 18.0
G_STATE = re.compile(r"^\s*g_state\s*=\s*(\{.*\});?\s*$", re.M)
COPY_OPTION = re.compile(r'<option value="(\d+)-(\d+)"[^>]*>\s*\d+\s*:\s*([^<]+?)\s*</option>')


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


class Layout:
    """Profile und Presets laut Weboberfläche, ohne etwas umzuschalten."""

    def __init__(self, st):
        self.profiles = [{"id": int(p["id"]), "name": p.get("name") or "", "zone": int(p.get("zone_id") or 0),
                          "active": bool(int(p.get("active") or 0))} for p in st.get("EqList") or []]
        self.presets = [{"id": int(p["id"]), "name": p.get("name") or "", "eq": int(p.get("eq") or 0),
                         "active": bool(int(p.get("active") or 0))} for p in st.get("PresetList") or []]
        self.active_profile = int(st.get("ActiveProfile") or 0)

    def active_preset(self):
        """Das Preset, dessen Profil aktiv ist (eindeutig) oder None.

        "active" in der Presetliste heißt nur „verfügbar“ (steht bei allen auf 1), und
        "Preset" in g_state kann wie die TCP-API ein gelöschtes Preset melden.
        """
        active = {p["id"] for p in self.profiles if p["active"]} | {self.active_profile}
        found = [p["id"] for p in self.presets if p["eq"] in active]
        return found[0] if len(found) == 1 else None

    def active_in_zone(self, zone):
        found = [p["id"] for p in self.profiles if p["zone"] == zone and p["active"]]
        if len(found) == 1:
            return found[0]
        if any(p["id"] == self.active_profile and p["zone"] == zone for p in self.profiles):
            return self.active_profile
        return None

    def profile_of(self, preset_id):
        for p in self.presets:
            if p["id"] == preset_id:
                return p["eq"]
        return None

    def beq_profiles(self, mapping, fallback, base_preset=""):
        """Prüft die BEQ-Profile aus der Zuordnung (Preset ohne BEQ → BEQ-Profil).

        Ein BEQ-Profil muss genau einmal existieren, von genau einem Preset benutzt
        werden, und dieses Preset darf keines der Presets ohne BEQ sein. Liefert
        {Profilname: {"id", "zone", "preset_id", "preset", "error"}}.
        """
        bases = {n.casefold() for n in mapping} | ({base_preset.casefold()} if base_preset else set())
        base_profiles = {p["eq"] for p in self.presets if p["name"].casefold() in bases}
        out = {}
        for name in list(dict.fromkeys(list(mapping.values()) + [fallback])):
            if not name:
                continue
            info = {"id": None, "zone": 0, "preset_id": None, "preset": "", "error": ""}
            out[name] = info
            found = [p for p in self.profiles if p["name"] == name]
            if len(found) != 1:
                info["error"] = f"In der Storm gibt es {'kein' if not found else 'mehr als ein'} Profil „{name}“."
                continue
            info.update(id=found[0]["id"], zone=found[0]["zone"])
            users = [p for p in self.presets if p["eq"] == found[0]["id"]]
            if len(users) != 1:
                info["error"] = (f"Das Profil „{name}“ gehört nicht genau einem Preset "
                                 f"(benutzt von: {', '.join(p['name'] for p in users) or 'keinem Preset'}).")
                continue
            info.update(preset_id=users[0]["id"], preset=users[0]["name"])
            if users[0]["name"].casefold() in bases or found[0]["id"] in base_profiles:
                info["error"] = (f"Das Profil „{name}“ gehört zu einem Preset ohne BEQ "
                                 f"(„{users[0]['name']}“); dort schreibt die Startzentrale nichts.")
        return out


class BeqWriter:
    """Schreibt BEQ-Bänder per „Copy to“ in die Sub-Kanäle anderer Profile.

    Öffnet dafür nur die EQ-Seite des aktiven Profils der Zone (schaltet nichts um).
    """

    def __init__(self, ui, layout, zone):
        active = layout.active_in_zone(zone)
        if not active:
            raise StormError("Die Storm meldet kein eindeutig aktives Profil; BEQ nicht geladen.")
        self.ui, self.active, self.target = ui, active, None
        page, _ = ui._open(f"equalizer.php?canal=0&zone={zone}&profile={active}")
        self.subs = {}
        for pid, ch, label in COPY_OPTION.findall(page):
            if "sub" in label.lower():
                self.subs.setdefault(int(pid), []).append(int(ch))
        own = self.subs.get(active) or sorted({int(ch) for pid, ch, _ in COPY_OPTION.findall(page)
                                               if int(pid) == active})[:1]
        if not own:
            raise StormError("Die EQ-Seite der Storm zeigt keine Kopierziele (Firmware geändert?).")
        # Die Nummern der Bänder liest die Startzentrale aus dem aktiven Profil.
        ui._open(f"equalizer.php?canal={own[0]}&zone={zone}&profile={active}")
        raw, _ = ui._open("scripts/ajaxMYSQL.php", {"submit": "getAllEQsTmpPerChannel", "canalEQ": own[0]})
        try:
            rows = json.loads(raw)
        except ValueError:
            raise StormError("Die Storm liefert die EQ-Bänder nicht lesbar (Firmware geändert?).")
        if not rows or any(int(r["zone_profiles_id"]) != active for r in rows):
            raise StormError("Die Storm hat unerwartete EQ-Bänder geliefert; BEQ nicht geladen.")
        self.numbers = sorted(int(r["filternumber"]) for r in rows)

    def write(self, bands, profile_ids):
        """Schreibt `bands` (Rest: aus) in alle Sub-Kanäle der Profile `profile_ids`."""
        if len(bands) > len(self.numbers):
            raise StormError(f"Der BEQ-Eintrag hat {len(bands)} Filter, die Storm nur {len(self.numbers)} Bänder.")
        targets = []
        for pid in profile_ids:
            if pid == self.active:
                raise StormError("Das aktive Profil schreibt die Startzentrale nicht.")
            if not self.subs.get(pid):
                raise StormError(f"Im Profil {pid} gibt es keine Subwoofer-Kanäle.")
            targets += [f"{pid}-{ch}" for ch in self.subs[pid]]
        form = [("submit", "copyequalizer")]
        for i, n in enumerate(self.numbers):
            band = bands[i] if i < len(bands) else EQ_OFF
            for key in ("type", "frequency", "gain", "q", "bypass"):
                form.append((f"data[{n}][{key}]", str(band[key])))
        form += [("copy[]", t) for t in targets]
        raw, _ = self.ui._open("scripts/ajaxMYSQL.php", form)
        if raw.strip() != "1":
            raise StormError(f"Die Storm hat die BEQ-Bänder nicht übernommen (Antwort „{raw.strip()[:40]}“).")
        return targets

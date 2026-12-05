"""StormAudio: Lautstärke und Presets über die TCP-API, BEQ-Filter über den MSO-Import.

TCP-API (Port 23, StormAudio "ISP TCP/IP API protocol"): Befehle sind Textzeilen,
z. B. ``ssp.vol.[-20.0]``. Beim Verbinden schickt die Storm zuerst alle aktuellen
Werte; Antworten kommen im Format der Lesebefehle zurück.

MSO-Import (Weboberfläche, ab Firmware 4.7r2): ein JSON-POST auf ``/mso.php``.
Aufbau wie bei ezBEQ (github.com/3ll3d00d/ezbeq, ezbeq/stormaudio.py): ``global``
mit Profilname und BEQ-Angaben, ``Sub`` mit einer EQ-Liste je Subwoofer-Kanal.
"""
import base64
import json
import re
import socket
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener, HTTPSHandler

FILTER_TYPES = {"PeakingEQ": "Bell", "LowShelf": "Low Shelf", "HighShelf": "High Shelf"}
MAX_FILTERS = 20
IMPORT_OK = re.compile(r"\bmodifications?\s+(?:have\s+been\s+)?(?:committed|commitees|commitées)\b", re.I)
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


# ------------------------------------------------------------------ MSO-Import

def mso_payload(entry, profile_name, sub_count):
    eq = []
    for idx, f in enumerate(entry["filters"]):
        ftype = FILTER_TYPES.get(f.get("type"))
        if not ftype:
            raise StormError(f"BEQ-Filter {idx + 1} hat einen Typ, den die Storm nicht kennt ({f.get('type')}).")
        item = {"ftype": ftype, "f": float(f["freq"]), "g": float(f["gain"]), "q": float(f["q"])}
        if not (1 <= item["f"] <= 20000 and -96 <= item["g"] <= 48 and 0.05 <= item["q"] <= 32):
            raise StormError(f"BEQ-Filter {idx + 1} liegt außerhalb des Bereichs der Storm.")
        eq.append(item)
    if len(eq) > MAX_FILTERS:
        raise StormError(f"Die Storm nimmt höchstens {MAX_FILTERS} Filter.")
    return {
        "global": {
            "profile_name": profile_name,
            "beq_title": entry["title"],
            "beq_year": entry.get("year"),
            "beq_audioTypes": entry.get("audioTypes") or [],
            "beq_author": entry.get("author"),
            "beq_digest": entry["digest"],
            "beq_mv": entry.get("mv") or 0.0,
            "beq_catalogue_url": entry.get("url") or "",
            "beq_ratio": {"default": {"gain": 1.0, "q": 1.0}, "byType": {}},
        },
        "Sub": [{"eq": list(eq)} for _ in range(int(sub_count))],
    }


class _KeepPost(HTTPRedirectHandler):
    """Die Storm leitet http:// auf https:// um; der POST muss dabei POST bleiben."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() != "POST":
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        new = Request(urljoin(req.full_url, newurl), data=req.data, method="POST",
                      headers={k: v for k, v in req.header_items() if k.lower() != "host"})
        return new


def mso_import(url, payload, user="", password="", timeout=30.0):
    """Schickt die Filter an die Storm. Wirft StormError mit verständlichem Text."""
    # Die Storm hat ein selbstsigniertes Zertifikat; im Heimnetz wird es nicht geprüft.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    opener = build_opener(_KeepPost(), HTTPSHandler(context=ctx))
    headers = {"Content-Type": "application/json"}
    if user:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    req = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read()
    except HTTPError as e:
        if e.code in (401, 403):
            raise StormError(f"Die Storm hat den BEQ-Import abgelehnt (HTTP {e.code}). "
                             "Braucht die Weboberfläche ein Passwort?")
        raise StormError(f"Die Storm hat den BEQ-Import mit HTTP {e.code} beantwortet.")
    except (URLError, OSError) as e:
        raise StormError(f"Die Weboberfläche der Storm ist nicht erreichbar ({e}).")
    try:
        body = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise StormError("Die Storm hat auf den BEQ-Import keine verständliche Antwort gegeben.")
    if body.get("ok") is True:
        return
    stdout = str((body.get("parser") or {}).get("stdout", ""))
    if IMPORT_OK.search(stdout):
        return
    detail = (body.get("error") or body.get("message") or stdout or "").strip()[:200]
    raise StormError("Die Storm hat die BEQ-Filter nicht übernommen" + (f": {detail}" if detail else "."))

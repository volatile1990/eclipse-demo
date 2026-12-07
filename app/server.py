#!/usr/bin/env python3
"""Eclipse Kino: Filme, Demo-Szenen und Musik per Kachel am Zidoo starten.

Die Auswahl ergibt sich aus Ordnern der UNAS-Freigabe (auf dem Heimserver
eingehängt), aufgeteilt in Bereiche wie „Filme“ und „Demos“. Der Zidoo spielt
die Dateien direkt von derselben Freigabe; dieser Dienst sagt ihm nur, welche
Datei er öffnen soll, springt zur Startzeit und hält am Ende an.

Vor dem Start stellt er die StormAudio ein: Lautstärke (von Hand oder aus der
Pegelmessung), Preset und auf Wunsch BEQ-Filter aus dem BEQ-Katalog, die über
die Weboberfläche der Storm in die Sub-Bänder eines festen BEQ-Profils kommen.

Nur Python-Standardbibliothek (plus ffmpeg für die Pegelmessung).
Konfiguration über Umgebungsvariablen (README).
"""
import json
import math
import os
import statistics
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import urlopen

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import beq  # noqa: E402
import beqmatch  # noqa: E402
import loudness  # noqa: E402
import storm  # noqa: E402

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
APP_NAME = os.environ.get("EDEMO_NAME", "Eclipse Kino")
DATA = os.environ.get("EDEMO_DATA", "/data")
MEDIA = os.environ.get("EDEMO_MEDIA", "/media")
REQUIRE_MOUNT = os.environ.get("EDEMO_REQUIRE_MOUNT", "") == "1"
PORT = int(os.environ.get("EDEMO_PORT", "8080"))
ZIDOO_HOST = os.environ.get("ZIDOO_HOST", "")
ZIDOO_PORT = int(os.environ.get("ZIDOO_PORT", "9529"))
UNAS_HOSTS = [h.strip().lower() for h in
              os.environ.get("UNAS_HOSTS", "192.168.1.88,unas.home.arpa,unas").split(",") if h.strip()]
UNAS_SHARE = os.environ.get("UNAS_SHARE", "Cinema")
UNAS_SUBPATH = os.environ.get("UNAS_SUBPATH", "Demos/Preview").strip("/")
FOLDER_LABEL = os.environ.get("EDEMO_FOLDER_LABEL", r"\\unas.home.arpa\Cinema\Demos\Preview")
MIGRATE_PREFIX = os.environ.get("EDEMO_MIGRATE_PREFIX", "").strip("/")
STORM_HOST = os.environ.get("STORM_HOST", "")
STORM_PORT = int(os.environ.get("STORM_PORT", "23"))
# Feste Obergrenze des Servers; darunter gilt die einstellbare „Höchste Lautstärke“.
STORM_MAX_VOLUME = float(os.environ.get("STORM_MAX_VOLUME", "-5"))
STORM_WEB_URL = os.environ.get("STORM_WEB_URL") or (f"http://{STORM_HOST}/" if STORM_HOST else "")
STORM_WEB_PASSWORD = os.environ.get("STORM_WEB_PASSWORD", "")   # Expert-Passwort der Weboberfläche
BEQ_ENABLED = os.environ.get("BEQ_ENABLED", "1" if STORM_HOST and STORM_WEB_PASSWORD else "0") == "1"
BEQ_CATALOGUE_URL = os.environ.get("BEQ_CATALOGUE_URL",
                                   "https://raw.githubusercontent.com/3ll3d00d/beqcatalogue/master/docs/")
# Deutsche Titel der Katalogfilme (nur über deren TMDB-Nummern abgefragt); leer = aus.
BEQ_NAMES_URL = os.environ.get("BEQ_NAMES_URL", "https://query.wikidata.org/sparql")
beqmatch.MIN_MINUTES = float(os.environ.get("BEQ_MIN_MINUTES", beqmatch.MIN_MINUTES))
ANALYSE_ENABLED = os.environ.get("EDEMO_ANALYSE", "1") == "1"
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
HA_URL = os.environ.get("HA_URL", "https://homeassistant.home.arpa/dashboard-kino/controller")
LIBRARY_FILE = os.path.join(DATA, "library.json")
ANALYSIS_FILE = os.path.join(DATA, "analysis.json")
BEQ_AUTO_FILE = os.path.join(DATA, "beq-auto.json")         # automatische Zuordnung je Film

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".mov", ".ts", ".m2ts", ".mts", ".avi", ".webm", ".iso", ".wmv"}
AUDIO_EXT = {".flac", ".wav", ".mp3", ".m4a", ".aac", ".dsf", ".dff", ".ogg", ".opus",
             ".wv", ".ape", ".aiff", ".aif", ".mka", ".ac3", ".eac3", ".dts", ".thd", ".mlp"}
DEFAULT_SETTINGS = {
    "autoVolume": True,        # Filme ohne eigene Lautstärke bekommen den Messvorschlag
    "baseVolume": -17.0,       # Lautstärke für einen Film mit durchschnittlichem Dialogpegel
    "volumeOffset": 0.0,       # Persönlicher Ausgleich: kommt auf jede Lautstärke, die die Startzentrale setzt
    "maxVolume": -15.0,        # Höchste Lautstärke, nach dem Ausgleich (nie über STORM_MAX_VOLUME)
    "applyOnRemote": True,     # Einstellungen auch beim Start über die Fernbedienung setzen
    # Preset ohne BEQ → BEQ-Profil mit demselben LFE-Pegel. Ein Film mit BEQ bekommt seine
    # Filter in die Sub-Bänder aller dieser Profile und startet auf dem Preset des passenden.
    "beqProfiles": {"Pure": "BEQ", "LFE +5": "BEQ +5", "LFE +10": "BEQ +10", "LFE +15": "BEQ +15"},
    "beqProfile": "BEQ",       # BEQ-Profil für alle Presets, die oben nicht stehen
    "basePreset": "",          # Preset für Filme ohne BEQ; leer = das zum BEQ-Profil passende
    "dialnorm": True,          # Dialnorm von Dolby-Spuren in den Pegel einrechnen
}


def parse_sections(text):
    """"Filme=Movies:film;Demos=Demos/Preview:demo" → [(Anzeige, Pfad, Art)]."""
    out = []
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        label, _, rest = part.partition("=")
        path, _, kind = rest.partition(":")
        kind = kind.strip() or "demo"
        if kind not in ("film", "demo"):
            raise SystemExit(f"EDEMO_SECTIONS: Art „{kind}“ unbekannt (film oder demo).")
        out.append((label.strip(), path.strip().strip("/"), kind))
    return out or [("", "", "demo")]


SECTIONS = parse_sections(os.environ.get("EDEMO_SECTIONS", ""))


class ZidooError(Exception):
    pass


class PlaybackChanged(Exception):
    pass


class NotStarted(Exception):
    """Ein Start wurde abgelehnt, bevor irgendetwas geändert oder gesendet wurde."""


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)


def decode_zidoo_path(value):
    """FileControl liefert absolute Pfade teils roh, teils mitsamt Schrägstrichen URL-kodiert."""
    path = value or ""
    if path.lower().startswith(("%2f", "%5c", "smb%3a%2f%2f", "nfs%3a%2f%2f", "file%3a%2f%2f")):
        return unquote(path)
    return path


# ---------------------------------------------------------------- Speicher

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except ValueError as e:
        sys.exit(f"{path} ist kein gültiges JSON: {e}")


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_library():
    data = load_json(LIBRARY_FILE, {})
    lib = {"order": list(data.get("order") or []), "meta": dict(data.get("meta") or {}),
           "zidooFolder": decode_zidoo_path(data.get("zidooFolder")),
           "settings": json.loads(json.dumps({**DEFAULT_SETTINGS, **(data.get("settings") or {})})),
           "stormPrevPreset": data.get("stormPrevPreset"),
           "layout": int(data.get("layout") or 1)}
    migrated = False
    lib["settings"].pop("beqPreset", None)   # früher fest eingestellt; jetzt aus den BEQ-Profilen abgeleitet
    if MIGRATE_PREFIX and lib["layout"] < 2:
        # Früher lag nur der Demo-Ordner im Container; jetzt die ganze Freigabe.
        p = MIGRATE_PREFIX
        lib["order"] = [f"{p}/{x}" for x in lib["order"]]
        lib["meta"] = {f"{p}/{k}": v for k, v in lib["meta"].items()}
        folder = lib["zidooFolder"].rstrip("/")
        lib["zidooFolder"] = folder[:-len(p) - 1] if folder.lower().endswith("/" + p.lower()) else ""
        lib["layout"] = 2
        migrated = bool(data)
    return lib, migrated


def save_library():
    save_json(LIBRARY_FILE, library)


library, library_migrated = load_library()
analysis = dict(load_json(ANALYSIS_FILE, {}))
state_lock = threading.RLock()
command_lock = threading.RLock()
storm_lock = threading.Lock()
status = {"online": False, "np": None, "model": "", "generation": 0, "token": None}
tracks = {"path": None, "ok": False, "at": 0.0, "audio": [], "subtitle": []}   # Spuren des laufenden Videos
files = []            # gescannte Dateien: {"id", "kind", "folder", "section"}
media_ok = True
active = None         # laufende, von hier gestartete Demo
generation = 0        # steigt mit jedem Start/Stopp; entwertet ältere Aktionen
notice = {"id": 0, "text": ""}
version = 1           # steigt, wenn sich Dateien oder Einstellungen ändern
folder_search = {"running": False, "last": 0.0, "result": ""}
storm_state = {"presets": [], "current": None, "checked": 0.0, "error": "", "last": None,
               "beq": {"profiles": {}, "error": "", "checked": 0.0}}
beq_round = [0]       # steigt mit jedem Einstellen der Storm; entwertet ältere Hintergrund-Kopien
analysis_state = {"current": None, "error": "", "wake": threading.Event()}
seen = {"path": None, "at": 0.0}   # zuletzt am Zidoo gesehener Titel (Fernbedienungsstart)
preparing = {"text": ""}
catalogue = beq.Catalogue(DATA, BEQ_CATALOGUE_URL, BEQ_NAMES_URL) if BEQ_ENABLED else None
beq_wake = threading.Event()
beq_auto = load_json(BEQ_AUTO_FILE, {}) if catalogue else {}   # Datei -> Ergebnis der Zuordnung
beq_auto_state = {"running": False, "wake": threading.Event()}


def bump():
    global version
    version += 1


def set_notice(text):
    with state_lock:
        notice["id"] += 1
        notice["text"] = text
    log(text)


def settings():
    return library["settings"]


# ------------------------------------------------------------- Dateiordner

def scan_media():
    found = []
    for label, rel, section in SECTIONS:
        base = os.path.join(MEDIA, *rel.split("/")) if rel else MEDIA
        if not os.path.isdir(base):
            continue
        for root, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if not d.startswith((".", "@", "#")))
            for name in names:
                if name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext not in VIDEO_EXT and ext not in AUDIO_EXT:
                    continue
                full = os.path.join(root, name)
                file_id = os.path.relpath(full, MEDIA).replace(os.sep, "/")
                inner = os.path.relpath(root, base).replace(os.sep, "/")
                inner = "" if inner == "." else inner
                folder = "/".join(p for p in (label, inner) if p)
                found.append({"id": file_id, "kind": "music" if ext in AUDIO_EXT else "video",
                              "folder": folder, "section": section})
    found.sort(key=lambda f: f["id"].lower())
    return found


def nice_title(rel):
    base = os.path.splitext(rel.rsplit("/", 1)[-1])[0]
    return " ".join(base.replace("_", " ").split())


def track_label(t):
    if not t:
        return ""
    hint = beq.audio_hint(t)
    parts = [hint or t["codec"].upper()]
    if t.get("language"):
        parts.append(t["language"])
    if t.get("title"):
        parts.append(t["title"])
    return " · ".join(parts)


def analysis_view(file_id):
    a = analysis.get(file_id)
    if not a:
        return {"status": "pending"}
    if a.get("status") != "ok":
        return {"status": a.get("status") or "error", "error": a.get("error") or ""}
    track = next((t for t in a.get("tracks") or [] if t["index"] == a.get("track")), None)
    return {"status": "ok", "lufs": a.get("lufs"), "lra": a.get("lra"), "method": a.get("method"),
            "dialnorm": a.get("dialnorm"), "effective": film_lufs(a),
            "track": track_label(track), "tracks": [track_label(t) for t in a.get("tracks") or []],
            "audioHint": beq.audio_hint(track)}


def film_lufs(a):
    if not a or a.get("status") != "ok":
        return None
    return loudness.effective_lufs(a, settings().get("dialnorm", True))


def volume_model():
    """Bezugswert für Vorschläge: Lautstärke + Dialogpegel ist für alle Filme gleich."""
    lufs = {}
    for f in files:
        if f["section"] != "film":
            continue
        value = film_lufs(analysis.get(f["id"]))
        if value is not None:
            lufs[f["id"]] = value
    if not lufs:
        return None, 0
    manual = [library["meta"][i]["volume"] + l for i, l in lufs.items()
              if library["meta"].get(i, {}).get("volume") is not None]
    if manual:
        return statistics.median(manual), len(manual)
    return float(settings()["baseVolume"]) + statistics.median(lufs.values()), 0


def suggest(file_id, model):
    if model is None:
        return None
    lufs = film_lufs(analysis.get(file_id))
    if lufs is None:
        return None
    value = round((model - lufs) * 2) / 2
    return max(-70.0, min(0.0, value))


def max_volume():
    return min(float(settings().get("maxVolume", STORM_MAX_VOLUME)), STORM_MAX_VOLUME)


def effective_volume(demo):
    """Lautstärke, die beim Start an die Storm geht: eigene oder Vorschlag, plus Ausgleich, begrenzt."""
    if demo.get("volume") is not None:
        value = float(demo["volume"])
    elif demo.get("section") == "film" and settings()["autoVolume"] and demo.get("volumeSuggested") is not None:
        value = float(demo["volumeSuggested"])
    else:
        return None
    value += float(settings().get("volumeOffset") or 0)
    return max(-100.0, min(max_volume(), round(value * 2) / 2))


def beq_choice(file_id):
    """Wirksame BEQ-Wahl eines Titels: (Digest | "none" | None, von Hand gewählt?).

    Eine Wahl im Bearbeiten-Dialog (auch „Kein BEQ“) gilt vor der automatischen Zuordnung.
    """
    if not catalogue:
        return None, False
    m = library["meta"].get(file_id, {})
    if m.get("beq"):
        return m["beq"], True
    return (beq_auto.get(file_id) or {}).get("digest"), False


def beq_auto_view(f):
    a = beq_auto.get(f["id"])
    if not a:
        return {"pending": True}
    return {"digest": a.get("digest"), "title": a.get("title") or "", "reason": a.get("reason") or ""}


def demo_view(f, model=None):
    m = library["meta"].get(f["id"], {})
    default_cat = "Musik" if f["kind"] == "music" else "Film"
    beq_digest, beq_manual = beq_choice(f["id"])
    beq_info = None
    if beq_digest and beq_digest != "none" and catalogue:
        entry = catalogue.get(beq_digest)
        beq_info = beq.public(entry) if entry else {"digest": beq_digest, "missing": True,
                                                    "title": m.get("beqTitle") or ""}
    view = {
        "id": f["id"],
        "title": m.get("title") or nice_title(f["id"]),
        "subtitle": m.get("subtitle") or "",
        "category": m.get("category") or default_cat,
        "folder": f["folder"],
        "kind": f["kind"],
        "section": f["section"],
        "start": float(m.get("start") or 0),
        "end": m.get("end"),
        "volume": m.get("volume"),
        "volumeSuggested": suggest(f["id"], model) if f["section"] == "film" else None,
        "preset": m.get("preset"),
        "beq": "none" if beq_digest == "none" else (beq_info or None),
        "beqManual": beq_manual,
        "beqAuto": beq_auto_view(f) if catalogue and f["section"] == "film" else None,
        "analysis": analysis_view(f["id"]),
    }
    view["volumeEffective"] = effective_volume(view)
    return view


def ordered_demos():
    rank = {rel: i for i, rel in enumerate(library["order"])}
    known = [f for f in files if f["id"] in rank]
    known.sort(key=lambda f: rank[f["id"]])
    rest = [f for f in files if f["id"] not in rank]
    ordered = known + rest
    # Erst die Dateien eines Ordners, dann seine Unterordner alphabetisch (rekursiv);
    # innerhalb eines Ordners gilt die eingestellte Reihenfolge (sort ist stabil).
    ordered.sort(key=lambda f: tuple(c.casefold() for c in f["folder"].split("/") if c))
    model, _ = volume_model()
    return [demo_view(f, model) for f in ordered]


def media_loop():
    global files, media_ok
    signature = None
    while True:
        try:
            # Ist die Freigabe nicht eingehängt, wäre der Ordner nur leer; das soll man sehen.
            ok = os.path.ismount(MEDIA) if REQUIRE_MOUNT else os.path.isdir(MEDIA)
            found = scan_media() if ok else []
        except OSError as e:
            found, ok = [], False
            log(f"Medienordner nicht lesbar: {e}")
        sig = json.dumps(found)
        with state_lock:
            if sig != signature or ok != media_ok:
                signature, files, media_ok = sig, found, ok
                bump()
                analysis_state["wake"].set()
        time.sleep(10)


# ------------------------------------------------------------------- Zidoo

def zidoo_get(path, timeout=2.5):
    if not ZIDOO_HOST:
        raise ZidooError("Für den Zidoo ist keine Adresse eingerichtet (ZIDOO_HOST).")
    try:
        with urlopen(f"http://{ZIDOO_HOST}:{ZIDOO_PORT}/{path}", timeout=timeout) as r:
            raw = r.read()
    except HTTPError as e:
        raise ZidooError(f"Der Zidoo meldet einen Fehler (HTTP {e.code}).")
    except (OSError, URLError):
        raise ZidooError("Der Zidoo antwortet nicht. Ist das Kino eingeschaltet?")
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def file_devices():
    devices = zidoo_get("ZidooFileControl/getDevices", timeout=8).get("devices") or []
    for device in devices:
        device["path"] = decode_zidoo_path(device.get("path"))
    return devices


def file_hosts(path, ftype):
    hosts = zidoo_get(f"ZidooFileControl/getHost?path={quote(path, safe='/')}&type={int(ftype)}",
                      timeout=10).get("hosts") or []
    for host in hosts:
        host["ip"] = decode_zidoo_path(host.get("ip"))
    return hosts


def file_list(path, ftype=0, timeout=10):
    res = zidoo_get(f"ZidooFileControl/getFileList?path={quote(str(path), safe='/')}&type={int(ftype)}",
                    timeout)
    for entry in res.get("filelist") or []:
        entry["path"] = decode_zidoo_path(entry.get("path"))
    return res


def playing_path(value):
    if value and value.lower().startswith(("file://", "smb://", "nfs://")):
        return unquote(value)
    return decode_zidoo_path(value)


def now_playing():
    """Was läuft gerade? None = nichts. Wirft ZidooError, wenn der Zidoo aus ist."""
    v = zidoo_get("ZidooVideoPlay/getPlayStatus")
    if v.get("status") == 804:          # Zidoo wechselt gerade die Datei
        raise PlaybackChanged("Der Zidoo wechselt gerade den Titel.")
    video = v.get("video")
    if v.get("status") == 200 and isinstance(video, dict):
        def chosen(key):
            value = v.get(key)
            return value.get("index") if isinstance(value, dict) and type(value.get("index")) is int else None
        return {"kind": "video", "state": "playing" if video.get("status") == 1 else "paused",
                "title": video.get("title") or "", "path": playing_path(video.get("path")),
                "position": int(video.get("currentPosition") or 0),
                "duration": int(video.get("duration") or 0),
                "audio": chosen("audio"), "subtitle": chosen("subtitle")}
    try:
        m = zidoo_get("ZidooMusicControl/v2/getState")
    except ZidooError:
        return None
    music = m.get("playingMusic")
    if m.get("state") and isinstance(music, dict):
        return {"kind": "music", "state": "playing" if m.get("state") == 3 else "paused",
                "title": music.get("title") or "", "path": playing_path(music.get("uri")),
                "position": int(m.get("position") or 0), "duration": int(m.get("duration") or 0)}
    return None


def zidoo_key(key):
    zidoo_get("ZidooControlCenter/RemoteControl/sendkey?key=" + quote(key))


# Tasten, die Luma und andere Fernbedienungen senden dürfen (Name → Taste des Zidoo).
REMOTE_KEYS = {"up": "Key.Up", "down": "Key.Down", "left": "Key.Left", "right": "Key.Right",
               "ok": "Key.Ok", "back": "Key.Back", "info": "Key.Info", "menu": "Key.PopMenu",
               "rewind": "Key.MediaBackward", "forward": "Key.MediaForward"}
TRACK_KINDS = {"audio": ("getAudioList", "setAudio"), "subtitle": ("getSubtitleList", "setSubtitle")}


def track_list(kind):
    """Ton- oder Untertitelspuren des laufenden Videos: [{"index", "title"}]."""
    res = zidoo_get("ZidooVideoPlay/" + TRACK_KINDS[kind][0], timeout=4)
    if res.get("status") != 200:
        raise ZidooError("Der Zidoo hat die Spuren nicht geliefert.")
    found = []
    for entry in res.get("subtitles") or []:     # auch die Tonspuren stehen unter "subtitles"
        if not isinstance(entry, dict) or type(entry.get("index")) is not int:
            continue
        title = "Aus" if entry.get("isClose") else str(entry.get("title") or "").strip()
        found.append({"index": entry["index"], "title": title[:200] or f"Spur {entry['index'] + 1}"})
    return found[:64]


def load_tracks(np):
    """Liest die Spurlisten einmal je Titel; schlägt das fehl, frühestens 10 s später erneut."""
    path = np["path"] if np and np["kind"] == "video" else None
    with state_lock:
        if tracks["path"] == path and (tracks["ok"] or time.time() - tracks["at"] < 10):
            return
    found, ok = {"audio": [], "subtitle": []}, bool(path)
    if path:
        try:
            for kind in TRACK_KINDS:
                found[kind] = track_list(kind)
        except ZidooError:
            ok = False
    with state_lock:
        tracks.update(path=path, ok=ok, at=time.time(), **found)


def zidoo_seek(kind, ms):
    if kind == "music":
        res = zidoo_get(f"ZidooMusicControl/seekTo?time={int(ms)}")
    else:
        # "positon" ist kein Tippfehler von uns: so heißt der Parameter beim Zidoo.
        res = zidoo_get(f"ZidooVideoPlay/seekTo?positon={int(ms)}")
    if res.get("status") != 200:
        raise ZidooError("Der Zidoo hat den Sprung nicht bestätigt.")


def norm(path):
    return (path or "").replace("\\", "/").rstrip("/").lower()


def same_file(playing, wanted):
    a, b = norm(playing), norm(wanted)
    if not a or not b:
        return False
    return a == b or a.endswith("/" + b.rsplit("/", 1)[-1]) or a.rsplit("/", 1)[-1] == b.rsplit("/", 1)[-1]


def zidoo_path(rel):
    return library["zidooFolder"].rstrip("/") + "/" + rel


def file_for_path(path):
    """Welche Datei der Bibliothek spielt der Zidoo gerade? None, wenn keine."""
    p = norm(unquote(path or ""))
    if not p:
        return None
    with state_lock:
        candidates = list(files)
    for f in candidates:
        if p.endswith("/" + f["id"].lower()):
            return f
    name = p.rsplit("/", 1)[-1]
    same = [f for f in candidates if f["id"].rsplit("/", 1)[-1].lower() == name]
    return same[0] if len(same) == 1 else None


# ------------------------------------------- Medienordner auf dem Zidoo

def folder_matches(path):
    """Ist `path` auf dem Zidoo derselbe Ordner wie unser Medienordner?"""
    try:
        res = file_list(path)
    except ZidooError:
        return False
    if res.get("status") != 200 or res.get("isExists") is False:
        return False
    theirs = {(e.get("name") or "").lower() for e in res.get("filelist") or []}
    with state_lock:
        ours = {f["id"].split("/", 1)[0].lower() for f in files}
    if not ours:
        return "filelist" in res
    return len(ours & theirs) >= max(1, min(3, len(ours)) // 2 + 1) or ours <= theirs


def is_unas(text):
    text = (text or "").lower()
    return any(h in text for h in UNAS_HOSTS)


def find_folder():
    sub = UNAS_SUBPATH

    def below(base):
        return f"{base}/{sub}" if sub else base

    candidates = []
    for dev in file_devices():
        path, dtype = dev["path"], dev.get("type")
        if not path:
            continue
        if dtype in (1004, 1005) or is_unas(path) or UNAS_SHARE.lower() in path.lower():
            candidates += [below(f"{path}/{UNAS_SHARE}"), below(path)]
        if dtype in (1004, 1005):
            for host in file_hosts(path, dtype):
                host_path = host["ip"]
                if not (is_unas(host_path) or is_unas(host.get("name"))):
                    continue
                shares = file_list(host_path, host.get("type") or dtype).get("filelist") or []
                for share in shares:
                    name = (share.get("name") or "").rsplit("/", 1)[-1].lower()
                    spath = share["path"]
                    if spath and (name == UNAS_SHARE.lower() or norm(spath).endswith(UNAS_SHARE.lower())):
                        candidates.insert(0, below(spath))
    seen_paths = set()
    for c in candidates:
        if c not in seen_paths:
            seen_paths.add(c)
            if folder_matches(c):
                return c
    return ""


def search_folder(reason):
    with state_lock:
        if folder_search["running"]:
            return
        folder_search["running"] = True
    try:
        found = find_folder()
        with state_lock:
            folder_search["result"] = "found" if found else "missing"
            if found and found != library["zidooFolder"]:
                library["zidooFolder"] = found
                save_library()
                bump()
                log(f"Medienordner auf dem Zidoo: {found}")
        if not found and reason == "manual":
            set_notice(f"{APP_NAME} hat den Medienordner auf dem Zidoo nicht gefunden.")
    except ZidooError as e:
        if reason == "manual":
            set_notice(str(e))
    finally:
        with state_lock:
            folder_search["running"] = False
            folder_search["last"] = time.time()


def browse(path, via, ftype):
    if not path:
        return {"path": "", "entries": [
            {"name": d.get("name") or d["path"], "path": d["path"], "dir": True,
             "via": "host" if d.get("type") in (1004, 1005) else "list", "type": d.get("type") or 0}
            for d in file_devices() if d["path"]]}
    if via == "host":
        return {"path": path, "entries": [
            {"name": h.get("name") or h["ip"], "path": h["ip"], "dir": True,
             "via": "share", "type": h.get("type") or ftype}
            for h in file_hosts(path, ftype) if h["ip"]]}
    res = file_list(path, ftype if via == "share" else 0)
    entries = [{"name": f.get("name"), "path": f["path"], "dir": True, "via": "list", "type": 0}
               for f in res.get("filelist") or []
               if f.get("type") == 0 and f.get("path") and not (f.get("isBDMV") or f.get("isBluray"))]
    entries.sort(key=lambda e: (e["name"] or "").lower())
    return {"path": path, "entries": entries}


# -------------------------------------------------------------- StormAudio

class Job(threading.Thread):
    """Führt `fn` nebenher aus; `get()` wartet und liefert das Ergebnis oder wirft StormError."""

    def __init__(self, fn):
        super().__init__(daemon=True)
        self.fn, self.result, self.error = fn, None, None
        self.start()

    def run(self):
        try:
            self.result = self.fn()
        except storm.StormError as e:
            self.error = e
        except Exception as e:  # unerwartete Antworten der Storm dürfen den Start nicht abbrechen
            self.error = storm.StormError(f"Unerwarteter Fehler an der Storm ({e.__class__.__name__}: {e}).")

    def get(self):
        self.join()
        if self.error:
            raise self.error
        return self.result


def beq_web():
    return bool(catalogue) and bool(STORM_WEB_PASSWORD)


def storm_web(writer=False):
    """Meldet sich an der Weboberfläche an und prüft die BEQ-Profile (schaltet nichts um).

    Mit `writer` öffnet sie zusätzlich die EQ-Seite des aktiven Profils für das „Copy to“.
    Liefert {"ui", "layout", "profiles", "writer", "writerError"}.
    """
    s = settings()
    ui = storm.WebUI(STORM_WEB_URL, STORM_WEB_PASSWORD)
    layout = storm.Layout(ui.state())
    profiles = layout.beq_profiles(s["beqProfiles"], s["beqProfile"], s["basePreset"])
    with state_lock:
        storm_state["beq"] = {"profiles": profiles, "error": "", "checked": time.time()}
    out = {"ui": ui, "layout": layout, "profiles": profiles, "writer": None, "writerError": None}
    if writer:
        zones = sorted({p["zone"] for p in profiles.values() if not p["error"]})
        try:
            if len(zones) != 1:
                raise storm.StormError("Die BEQ-Profile liegen nicht in genau einer Zone der Storm.")
            out["writer"] = storm.BeqWriter(ui, layout, zones[0])
        except storm.StormError as e:
            out["writerError"] = e
    return out


def storm_refresh():
    """Liest die Presets der Storm (und die BEQ-Profile). Fehler landen im Zustand, nicht als Ausnahme."""
    if not STORM_HOST:
        return
    with storm_lock:
        web = Job(storm_web) if beq_web() else None
        try:
            plist, current = storm.presets(STORM_HOST, STORM_PORT)
            if web:
                try:
                    # Die TCP-API meldet nach manchen Wechseln ein altes Preset; die Weboberfläche nicht.
                    current = web.get()["layout"].active_preset() or current
                except storm.StormError as e:
                    with state_lock:
                        storm_state["beq"]["error"] = str(e)
            with state_lock:
                changed = plist != storm_state["presets"] or current != storm_state["current"]
                storm_state.update(presets=plist, current=current, error="", checked=time.time())
        except storm.StormError as e:
            with state_lock:
                changed = storm_state["error"] != str(e)
                storm_state.update(error=str(e), checked=time.time())
    if changed:
        with state_lock:
            bump()
    elif web:
        with state_lock:
            bump()


def set_preparing(text):
    with state_lock:
        preparing["text"] = text


def _named(mapping, name):
    """Groß-/Kleinschreibung egal: Wert zu `name` in `mapping` oder None."""
    for k, v in mapping.items():
        if k.casefold() == (name or "").casefold():
            return v
    return None


def beq_profile_for(s, profiles, film_preset, current_name, on_beq):
    """Welches BEQ-Profil ein Film mit BEQ bekommt.

    Vorrang: das Preset des Films, sonst das gerade aktive BEQ-Profil, sonst das
    aktive Preset (bzw. das zuletzt benutzte), jeweils über die Zuordnung; was dort
    nicht steht, bekommt das allgemeine BEQ-Profil.
    """
    by_preset = {p["preset"].casefold(): n for n, p in profiles.items() if p["preset"] and not p["error"]}
    if film_preset:
        if film_preset.casefold() in by_preset:
            return by_preset[film_preset.casefold()]
        return _named(s["beqProfiles"], film_preset) or s["beqProfile"]
    if on_beq:
        return on_beq
    if current_name:
        return _named(s["beqProfiles"], current_name) or s["beqProfile"]
    return s["beqProfile"]


def base_preset_for(s, profile, ids, beq_ids, prefer_level):
    """Preset ohne BEQ zum BEQ-Profil `profile` (ID) oder None.

    `prefer_level`: zuerst das Preset mit demselben LFE-Pegel (für ein kurzes Wegschalten),
    sonst zuerst das eingestellte Preset ohne BEQ.
    """
    def ok(pid):
        return pid if pid is not None and pid in ids.values() and pid not in beq_ids else None
    fixed = ok(ids.get(s["basePreset"].casefold())) if s["basePreset"] else None
    prev = ok(library.get("stormPrevPreset"))
    level = [ok(ids.get(base.casefold())) for base, prof in s["beqProfiles"].items() if prof == profile]
    level = [pid for pid in level if pid is not None]
    if prev in level:
        level = [prev]
    order = level + [fixed, prev] if prefer_level else [fixed] + level + [prev]
    return next((pid for pid in order if pid is not None), None)


def beq_copy_later(web, bands, round_no, title):
    """Nach dem Start: dieselben Filter in die übrigen BEQ-Profile (läuft parallel zum Film).

    So passt jedes BEQ-Preset zum laufenden Film, falls von Hand ein anderer LFE-Pegel
    gewählt wird. Die Profile sind dabei nicht aktiv; umgeschaltet wird nichts.
    """
    with storm_lock:
        if beq_round[0] != round_no:
            return      # inzwischen wurde ein anderer Film eingestellt
        try:
            # Was ist jetzt aktiv? Die Startseite liest das, ohne etwas umzuschalten.
            page, _ = web["ui"]._open("main-speakers.php")
            web["ui"].main_page = page
            layout = storm.Layout(web["ui"].state())
            writer = web["writer"]
            zone_active = layout.active_in_zone(next(p["zone"] for p in web["profiles"].values() if p["id"]))
            todo = [p["id"] for p in web["profiles"].values() if not p["error"] and p["id"] != zone_active]
            skipped = [n for n, p in web["profiles"].items() if not p["error"] and p["id"] == zone_active
                       and p["id"] != writer.target]
            todo = [pid for pid in dict.fromkeys(todo) if pid != writer.target]
            if zone_active is None or not todo:
                return
            writer.active = zone_active
            writer.write(bands, todo)
            log(f"BEQ „{title}“ auch in {len(todo)} weitere BEQ-Profile kopiert.")
            if skipped:
                set_notice(f"BEQ „{title}“: Das Profil „{skipped[0]}“ war gerade aktiv und hat die Filter "
                           "nicht bekommen.")
        except (storm.StormError, StopIteration) as e:
            set_notice(f"BEQ „{title}“ ist nur im gewählten BEQ-Profil: {e}")


def apply_storm(demo):
    """Stellt die Storm für einen Titel ein: BEQ oder Preset, dann Lautstärke.

    Ablauf mit möglichst wenig Wartezeit: TCP-Verbindung und Anmeldung an der
    Weboberfläche laufen gleichzeitig. Vor dem Start bekommt nur das BEQ-Profil,
    dessen Preset gewählt wird, die Filter des Films; die übrigen BEQ-Profile folgen
    im Hintergrund, während der Film schon startet. Läuft ein Titel ohne BEQ, während
    ein BEQ-Preset aktiv ist, geht es zurück auf ein Preset ohne BEQ. Fehler werden
    als Hinweis gemeldet; der Film startet trotzdem.
    """
    if not STORM_HOST:
        return
    s = settings()
    meta = library["meta"].get(demo["id"], {}) if demo.get("id") else {}
    digest = beq_choice(demo["id"])[0] if demo.get("id") else None
    film_preset = meta.get("preset") or ""
    volume = effective_volume(demo)
    entry = catalogue.get(digest) if catalogue and digest and digest != "none" else None
    if digest and digest != "none" and not entry:
        set_notice(f"„{demo['title']}“: Der BEQ-Eintrag steht nicht mehr im Katalog; ohne BEQ gestartet.")
    bands = None
    if entry:
        try:
            bands = storm.eq_bands(entry)
            if not STORM_WEB_PASSWORD:
                raise storm.StormError("Für BEQ fehlt das Expert-Passwort der Storm (STORM_WEB_PASSWORD).")
        except storm.StormError as e:
            set_notice(f"„{demo['title']}“ ohne BEQ gestartet: {e}")
            entry = None
    later = None
    with storm_lock:
        beq_round[0] += 1
        round_no = beq_round[0]
        web_job = Job(lambda: storm_web(writer=bool(entry))) if beq_web() else None
        try:
            with storm.Session(STORM_HOST, STORM_PORT) as tcp:
                storm.check_on(tcp)
                plist, current = storm.read_presets(tcp)
                ids = {p["name"].casefold(): p["id"] for p in plist}
                names = {p["id"]: p["name"] for p in plist}
                web, profiles = None, {}
                if web_job:
                    try:
                        web = web_job.get()
                        profiles = web["profiles"]
                        current = web["layout"].active_preset() or current
                    except storm.StormError as e:
                        if entry:
                            set_notice(f"„{demo['title']}“ ohne BEQ gestartet: {e}")
                            entry = None
                        with state_lock:
                            storm_state["beq"]["error"] = str(e)
                            profiles = storm_state["beq"]["profiles"]   # zuletzt gelesen
                valid = {n: p for n, p in profiles.items() if not p["error"] and p["preset_id"] in names}
                beq_ids = {p["preset_id"]: n for n, p in valid.items()}
                on_beq = beq_ids.get(current)
                if current in names and not on_beq and current != library.get("stormPrevPreset"):
                    with state_lock:
                        library["stormPrevPreset"] = current
                        save_library()
                target, beq_title = None, ""
                if entry:
                    name = beq_profile_for(s, profiles, film_preset, names.get(current, ""), on_beq)
                    info = profiles.get(name)
                    try:
                        if not info:
                            raise storm.StormError(f"Das BEQ-Profil „{name}“ ist der Storm nicht bekannt.")
                        if info["error"]:
                            raise storm.StormError(info["error"])
                        if info["preset_id"] not in names:
                            raise storm.StormError(f"Das Preset „{info['preset']}“ meldet die Storm nicht.")
                        if web["writerError"]:
                            raise web["writerError"]
                        writer = web["writer"]
                        if writer.active == info["id"]:
                            # Ein aktives Profil schreibt die Startzentrale nicht: kurz auf das Preset
                            # ohne BEQ mit demselben LFE-Pegel, nach dem Schreiben zurück.
                            away = base_preset_for(s, name, ids, beq_ids, prefer_level=True)
                            if away is None:
                                raise storm.StormError(f"Das BEQ-Profil „{name}“ ist aktiv und es gibt kein "
                                                       "Preset ohne BEQ, auf das vorher gewechselt werden kann.")
                            set_preparing("StormAudio wechselt kurz das Preset …")
                            current = storm.select(tcp, away)
                            writer.active = web["layout"].profile_of(away)
                        set_preparing("BEQ-Filter werden in die Storm geladen …")
                        writer.write(bands, [info["id"]])
                        writer.target = info["id"]
                        target, beq_title = info["preset_id"], entry["title"]
                    except storm.StormError as e:
                        # Das BEQ-Profil kann noch die Filter eines anderen Films enthalten: nicht wählen.
                        set_notice(f"„{demo['title']}“ ohne BEQ gestartet: {e}")
                        entry = None
                        on_beq = beq_ids.get(current)
                if not entry:
                    if film_preset and film_preset.casefold() not in {names[i].casefold() for i in beq_ids}:
                        target = ids.get(film_preset.casefold())
                        if target is None:
                            set_notice(f"In der Storm gibt es kein Preset „{film_preset}“ mehr.")
                    elif on_beq:
                        target = base_preset_for(s, on_beq, ids, beq_ids, prefer_level=False)
                        if target is None:
                            set_notice("Ein BEQ-Preset ist noch aktiv; unter Einstellungen ein Preset ohne BEQ "
                                       "wählen.")
                if target is not None or volume is not None:
                    set_preparing("StormAudio wird eingestellt …")
                    now = storm.select(tcp, preset_id=target, volume=volume)
                    with state_lock:
                        storm_state.update(current=now, presets=plist, error="", checked=time.time(), last={
                            "title": demo.get("title") or "", "preset": names.get(now, ""), "beq": beq_title,
                            "volume": volume, "at": time.time()})
                        bump()
                if entry and target is not None:
                    later = (web, bands, round_no, entry["title"])
        except storm.StormError as e:
            set_notice(str(e))
            with state_lock:
                storm_state["error"] = str(e)
        finally:
            set_preparing("")
    if later:
        threading.Thread(target=beq_copy_later, args=later, daemon=True).start()


def beq_preset_view():
    """Für die Anzeige: welches BEQ-Preset ein Film mit BEQ jetzt bekäme (und je Preset des Films)."""
    s = settings()
    profiles = storm_state["beq"]["profiles"]
    names = {p["id"]: p["name"] for p in storm_state["presets"]}
    current = storm_state["current"]
    beq_ids = {p["preset_id"]: n for n, p in profiles.items() if not p["error"]}
    def preset(name):
        p = profiles.get(name)
        return p["preset"] if p and not p["error"] else ""
    now = preset(beq_profile_for(s, profiles, "", names.get(current, ""), beq_ids.get(current)))
    by_film = {p["name"].casefold(): preset(beq_profile_for(s, profiles, p["name"], "", None))
               for p in storm_state["presets"]}
    return now, by_film


# -------------------------------------------------------------- Wiedergabe

def snapshot(demo):
    if not library["zidooFolder"]:
        raise ValueError("Der Medienordner auf dem Zidoo ist noch nicht gefunden. "
                         "Schalte das Kino ein und warte einen Moment.")
    return {**demo, "path": zidoo_path(demo["id"])}


def start_demo(demo, queue=None, index=0, resume_ms=None):
    """`resume_ms`: Fortsetzposition (Weiterschauen), getrennt von Start/Ende der Szene."""
    global active, generation
    with command_lock:
        # Erst prüfen, ob der Zidoo antwortet: sonst stellte die Storm für einen Film um, der
        # nie startet. Noch ist nichts geändert, also eine eindeutige Absage.
        try:
            zidoo_get("ZidooVideoPlay/getPlayStatus")
        except ZidooError as e:
            raise NotStarted(str(e))
        with state_lock:
            active = None
            generation += 1
            seen.update(path=demo["path"], at=time.time())
        apply_storm(demo)
        res = zidoo_get("ZidooFileControl/openFile?path=" + quote(demo["path"], safe="/")
                        + "&videoplaymode=0", timeout=8)
        if res.get("status") != 200:
            raise ZidooError(f"Der Zidoo konnte „{demo['title']}“ nicht öffnen "
                             f"(Antwort: {res.get('status', 'keine')}).")
        with state_lock:
            seen.update(path=demo["path"], at=time.time())
            active = {"demo": demo, "phase": "starting", "since": time.time(), "seeks": 0,
                      "seekAt": 0.0, "lastPos": 0, "lastDur": 0, "idle": 0, "offline": 0,
                      "queue": queue or [], "index": index, "resumeMs": resume_ms,
                      "userSeek": False}


def stop_playback():
    global active, generation
    with command_lock:
        with state_lock:
            active = None
            generation += 1
        zidoo_key("Key.MediaStop")


def pause_playback(want=None):
    """Pause/Weiter. Mit `want` ("paused"/"playing") nur, wenn der frisch gelesene Zustand anders
    ist: so heben sich ein Doppelklick oder ein veralteter Zustand nicht gegenseitig auf."""
    if want not in (None, "paused", "playing"):
        raise ValueError("Unbekannter Wiedergabezustand.")
    with command_lock:
        if want:
            np = now_playing()
            if not np:
                raise PlaybackChanged("Gerade läuft nichts.")
            if np["state"] == want:
                return
        zidoo_key("Key.MediaPlay.Pause")


def publish_playing(np, online):
    """Unter state_lock. Ein neuer Titel oder Neustart derselben Demo entwertet alte Gesten."""
    prev = status["np"]
    if not np:
        status["token"] = None
    elif (not prev or (np["kind"], np["path"]) != (prev["kind"], prev["path"])
          or status["generation"] != generation):
        status["token"] = uuid.uuid4().hex
    if online and not status["online"]:
        bump()
    status.update(np=np, online=online, generation=generation)


def seek_window():
    np = status["np"]
    if not np or not np["path"] or np["duration"] <= 0 or status["generation"] != generation:
        return None
    start, end = 0, np["duration"]
    if active:
        if active["phase"] != "running" or active.get("playingPath") != np["path"]:
            return None
        demo = active["demo"]
        start = int(demo["start"] * 1000)
        if demo["end"] is not None:
            end = min(end, int(float(demo["end"]) * 1000))
    if start >= end:
        return None
    token = status["token"] + (".demo" if active else ".player")
    return {"token": token, "startMs": start, "endMs": end}


def api_seek(body):
    relative = "offsetMs" in body
    value = body.get("offsetMs" if relative else "positionMs")
    if (relative and "positionMs" in body) or type(value) is not int:
        raise ValueError("Eine Spulposition oder einen Zeitsprung in Millisekunden angeben.")
    if relative and (value == 0 or abs(value) > 6 * 3600 * 1000):
        raise ValueError("Ein Zeitsprung liegt zwischen 1 ms und 6 Stunden.")
    with command_lock:
        # Auch vor dem nächsten Takt kann die Fernbedienung schon einen anderen Titel spielen.
        with state_lock:
            previous = seek_window()
            if not previous or previous["token"] != body.get("token"):
                raise PlaybackChanged("Die Wiedergabe hat sich geändert. Bitte erneut spulen.")
        try:
            np = now_playing()
        except PlaybackChanged:
            with state_lock:
                publish_playing(None, True)
            raise
        except ZidooError:
            with state_lock:
                publish_playing(None, False)
            raise
        with state_lock:
            publish_playing(np, True)
            window = seek_window()
            if not window or window["token"] != body["token"]:
                raise PlaybackChanged("Die Wiedergabe hat sich geändert. Bitte erneut spulen.")
            target = np["position"] + value if relative else value
            target = min(window["endMs"], max(window["startMs"], target))
        zidoo_seek(np["kind"], target)
        with state_lock:
            status["np"] = {**np, "position": target}
            if active:
                active["lastPos"], active["lastDur"] = target, np["duration"]
                # Ein eigener Sprung (auch zurück vor die Fortsetzposition) wird nie zurückgeholt.
                active["userSeek"] = True
        return {"positionMs": target}


def current_video(token):
    """Liest frisch, was läuft; nur das Video mit genau diesem Zeichen darf gesteuert werden."""
    try:
        np = now_playing()
    except PlaybackChanged:
        with state_lock:
            publish_playing(None, True)
        raise
    except ZidooError:
        with state_lock:
            publish_playing(None, False)
        raise
    with state_lock:
        publish_playing(np, True)
        if not np or np["kind"] != "video" or status["generation"] != generation or status["token"] != token:
            raise PlaybackChanged("Die Wiedergabe hat sich geändert. Bitte erneut wählen.")
    return np


def api_track(body):
    kind, index = body.get("kind"), body.get("index")
    if kind not in TRACK_KINDS or type(index) is not int or type(body.get("token")) is not str:
        raise ValueError("Spurart, Spurnummer und Zeichen der Wiedergabe angeben.")
    with command_lock:
        np = current_video(body["token"])
        load_tracks(np)
        with state_lock:
            known = tracks["path"] == np["path"] and any(t["index"] == index for t in tracks[kind])
        if not known:
            raise ValueError("Diese Spur gibt es im laufenden Titel nicht.")
        res = zidoo_get(f"ZidooVideoPlay/{TRACK_KINDS[kind][1]}?index={index}", timeout=4)
        if res.get("status") != 200:
            raise ZidooError("Der Zidoo hat die " + ("Tonspur" if kind == "audio" else "Untertitel") + " nicht übernommen.")
        with state_lock:
            if status["np"] and status["np"]["path"] == np["path"]:
                status["np"] = {**status["np"], kind: index}
        return {"kind": kind, "index": index}


def api_key(body):
    key = REMOTE_KEYS.get(body.get("key")) if isinstance(body.get("key"), str) else None
    if not key:
        raise ValueError("Diese Taste gibt es nicht.")
    with command_lock:
        zidoo_key(key)
    return {"key": body["key"]}


def storm_level(step=None, mute=None):
    if not STORM_HOST:
        raise ValueError("Für die StormAudio ist keine Adresse eingerichtet.")
    with storm_lock:
        try:
            volume, muted = storm.level(STORM_HOST, STORM_PORT, step=step, mute=mute, maximum=max_volume())
        except storm.StormError as e:
            raise ZidooError(str(e))
    return {"volume": volume, "muted": muted, "max": max_volume()}


def api_volume(body):
    step, mute = body.get("step"), body.get("mute")
    if (step is None) == (mute is None) or (step is not None and (type(step) is not int or step not in (-1, 1))) \
            or (mute is not None and type(mute) is not bool):
        raise ValueError("Entweder einen Schritt von 1 dB oder die Stummschaltung angeben.")
    return storm_level(step=step, mute=mute)


def _advance(a, stop):
    """Demo ist zu Ende: nächste aus der Reihe starten oder anhalten."""
    global active
    active = None
    q, i = a["queue"], a["index"]
    if q and i + 1 < len(q):
        return ("play", generation, q[i + 1], q, i + 1)
    return ("stop", generation) if stop else None


def remote_start(np, now):
    """Unter state_lock: Hat jemand am Zidoo selbst einen neuen Titel gestartet?"""
    if not seen.get("primed"):
        # Erster Blick nach dem Dienststart: was schon läuft, bleibt unangetastet.
        seen["primed"] = True
        if np and np["path"]:
            seen.update(path=np["path"], at=now)
        return None
    if not np or not np["path"]:
        return None
    fresh = not same_file(np["path"], seen["path"]) or now - seen["at"] > 90
    seen.update(path=np["path"], at=now)
    if not fresh or active or not settings()["applyOnRemote"] or not STORM_HOST:
        return None
    return ("remote", generation, np["path"])


def engine_step():
    global active
    try:
        np, online = now_playing(), True
        load_tracks(np)
    except PlaybackChanged:
        with state_lock:
            publish_playing(None, True)
            if active:
                # Auch ein dauerhaft gemeldeter Dateiwechsel darf die Leiste nicht blockieren.
                active["idle"] += 1
                if active["idle"] >= 60:
                    active = None
                    set_notice("Der Zidoo hat den Titelwechsel nicht abgeschlossen.")
        return None
    except ZidooError:
        np, online = None, False
    with state_lock:
        publish_playing(np, online)
        now = time.time()
        remote = remote_start(np, now) if online else None
        a = active
        if not a:
            return remote
        if not online:
            a["offline"] += 1
            if a["offline"] > 8:
                active = None
                set_notice("Der Zidoo ist nicht mehr erreichbar.")
            return None
        a["offline"] = 0
        demo = a["demo"]
        start_ms = int(float(demo.get("start") or 0) * 1000)
        end_ms = int(float(demo["end"]) * 1000) if demo.get("end") else 0
        mine = np is not None and (np["path"] == a["playingPath"] if "playingPath" in a
                                   else same_file(np["path"], demo["path"]))

        resume_ms = a.get("resumeMs")
        # Ziel des ersten Sprungs: die Fortsetzposition, sonst die Startzeit der Szene. Die
        # Spulgrenzen (seek_window) bleiben in beiden Fällen Start und Ende der Szene.
        target_ms = resume_ms or start_ms

        def seek():
            a["seeks"] += 1
            a["seekAt"] = now
            return ("seek", generation, np["kind"], target_ms)

        if a["phase"] == "starting":
            if mine and np["duration"] > 0:
                a["playingPath"] = np["path"]
                if resume_ms and resume_ms > np["duration"] - 10_000:
                    # Erst jetzt ist die Länge bekannt: am Dateiende fortzusetzen hieße sofort Schluss.
                    a["resumeMs"] = resume_ms = None
                    target_ms = start_ms
                    begins = "bei der Startzeit" if start_ms else "von vorn"
                    set_notice(f"„{demo['title']}“ beginnt {begins}: Die Fortsetzposition liegt am Ende der Datei.")
                if target_ms > 0:
                    a["phase"] = "seeking"
                    return seek()
                a["phase"] = "running"
            elif now - a["since"] > 30:
                active = None
                set_notice(f"„{demo['title']}“ ist nicht gestartet. Zeigt der Zidoo eine Rückfrage?")
            return None

        if a["phase"] == "seeking":
            if not mine:
                if np is not None or now - a["seekAt"] > 5:
                    active = None
                return None
            if np["position"] >= target_ms - 3000:
                a["phase"] = "running"
            elif now - a["seekAt"] > 3:
                if a["seeks"] >= 4:
                    a["phase"] = "running"
                    goal = "Fortsetzposition" if resume_ms else "Startzeit"
                    set_notice(f"„{demo['title']}“: Sprung zur {goal} hat nicht geklappt.")
                else:
                    return seek()
            return None

        if mine:
            a["idle"] = 0
            # Zidoo hat die Datei nach unserem Sprung noch einmal von vorn begonnen. Beim
            # Fortsetzen zählt nur ein Neubeginn nahe der Startzeit als solcher, und ein
            # eigener Sprung über /api/seek wird nie zurückgeholt.
            restart_below = min(target_ms - 5000, start_ms + 15_000) if resume_ms else start_ms - 5000
            if (target_ms and not a["userSeek"] and np["position"] < restart_below
                    and now - a["since"] < 40 and a["seeks"] < 4):
                return seek()
            a["lastPos"], a["lastDur"] = np["position"], np["duration"]
            if end_ms and np["position"] >= end_ms and np["state"] == "playing":
                return _advance(a, stop=True)
            return None
        a["idle"] += 1
        if np is None and a["idle"] < 3:
            return None                  # kurze Lücke, noch abwarten
        if a["lastDur"] > 0 and a["lastPos"] >= a["lastDur"] - 6000:
            # Datei lief bis zum Schluss; spielt der Zidoo von selbst weiter, anhalten
            return _advance(a, stop=np is not None)
        active = None                    # jemand hat mit der Fernbedienung übernommen
        return None


def run_action(action):
    kind, gen = action[0], action[1]
    with state_lock:
        if gen != generation:
            return
    try:
        if kind == "seek":
            zidoo_seek(action[2], action[3])
        elif kind == "stop":
            zidoo_key("Key.MediaStop")
        elif kind == "play":
            start_demo(action[2], action[3], action[4])
        elif kind == "remote":
            f = file_for_path(action[2])
            demo = None
            if f:
                model, _ = volume_model()
                demo = demo_view(f, model)
            apply_storm(demo or {"id": None, "title": action[2].rsplit("/", 1)[-1]})
    except ZidooError as e:
        set_notice(str(e))


def resilient(loop):
    """Hält einen Hintergrund-Thread am Leben: Nach einem unerwarteten Fehler läuft er weiter,
    statt still zu enden, und seine Anzeige bleibt nicht auf „läuft“ stehen."""
    def run():
        while True:
            try:
                loop()
            except Exception as e:
                log(f"Fehler in {loop.__name__}: {e!r}")
                with state_lock:
                    beq_auto_state["running"] = False
                    analysis_state["current"] = None
                    folder_search["running"] = False
                    bump()
                time.sleep(10)
    run.__name__ = loop.__name__
    return run


def engine_loop():
    while True:
        try:
            with command_lock:
                action = engine_step()
                if action:
                    run_action(action)
        except Exception as e:  # der Taktgeber darf nie sterben
            log(f"Fehler im Taktgeber: {e!r}")
        with state_lock:
            busy = active is not None
        time.sleep(0.5 if busy else 1.5)


def folder_loop():
    """Sucht den Medienordner auf dem Zidoo, sobald der erreichbar ist und ihn noch nicht kennt."""
    last_storm = 0.0
    while True:
        time.sleep(5)
        with state_lock:
            due = (status["online"] and not library["zidooFolder"]
                   and time.time() - folder_search["last"] > 60)
        if due:
            search_folder("auto")
        if status["online"] and not status["model"]:
            try:
                status["model"] = zidoo_get("ZidooControlCenter/getModel").get("model") or ""
                bump()
            except ZidooError:
                pass
        # Presets der Storm aktuell halten, solange das Kino an ist.
        if STORM_HOST and status["online"] and time.time() - last_storm > 300:
            last_storm = time.time()
            storm_refresh()


# ----------------------------------------------------------- Pegelmessung

def file_signature(file_id):
    st = os.stat(os.path.join(MEDIA, *file_id.split("/")))
    return st.st_size, int(st.st_mtime)


def analysis_due():
    with state_lock:
        candidates = [f for f in files if f["kind"] == "video" or f["section"] == "film"]
    for f in candidates:
        a = analysis.get(f["id"])
        try:
            size, mtime = file_signature(f["id"])
        except OSError:
            continue
        if not a or a.get("size") != size or a.get("mtime") != mtime:
            return f, size, mtime
    return None


def analysis_loop():
    """Misst Datei für Datei, aber nie während der Zidoo etwas abspielt (gleiche UNAS)."""
    wake = analysis_state["wake"]
    while True:
        wake.wait(30)
        wake.clear()
        while True:
            with state_lock:
                busy = status["np"] is not None or active is not None or not media_ok
            if busy:
                break
            due = analysis_due()
            if not due:
                break
            f, size, mtime = due
            with state_lock:
                analysis_state["current"] = f["id"]
                bump()
            started = time.time()
            try:
                result = loudness.analyse(FFPROBE, FFMPEG, os.path.join(MEDIA, *f["id"].split("/")))
                result["status"] = "ok"
            except loudness.AnalyseError as e:
                result = {"status": "error", "error": str(e)}
            except (OSError, ValueError) as e:
                result = {"status": "error", "error": f"Messung fehlgeschlagen: {e}"}
            result.update(size=size, mtime=mtime, at=int(time.time()), seconds=round(time.time() - started, 1))
            with state_lock:
                analysis[f["id"]] = result
                analysis_state["current"] = None
                save_json(ANALYSIS_FILE, analysis)
                bump()
            log(f"Pegel gemessen: {f['id']} → {result.get('lufs', result.get('error'))}")
            time.sleep(2)


def beq_loop():
    time.sleep(5)
    while True:
        retry = 24 * 3600
        try:
            if catalogue.refresh(force=beq_wake.is_set()):
                log(f"BEQ-Katalog geladen: {catalogue.status}")
            with state_lock:
                bump()
        except Exception as e:  # noqa: BLE001 – Netz, JSON, Speicher
            catalogue.status = f"Katalog nicht geladen ({e})"
            log(catalogue.status)
            retry = 3600
            with state_lock:
                bump()
        try:
            if catalogue.refresh_names():
                log(f"BEQ: {catalogue.names_status}")
        except Exception as e:  # noqa: BLE001 – Netz, JSON
            catalogue.names_status = f"deutsche Titel nicht geladen ({e})"
            log(catalogue.names_status)
            retry = min(retry, 3600)
        beq_auto_state["wake"].set()
        beq_wake.clear()
        beq_wake.wait(retry)


def beq_auto_loop():
    """Ordnet jedem Film automatisch einen BEQ-Eintrag zu: neue Filme, geänderte Dateien, neuer Katalog."""
    wake = beq_auto_state["wake"]
    while True:
        wake.wait(60)
        wake.clear()
        if not catalogue.entries:
            continue
        key = [beqmatch.VERSION, catalogue.version, catalogue.names_stamp]
        with state_lock:
            films = [f for f in files if f["section"] == "film" and f["kind"] == "video"]
        known = {f["id"] for f in films}
        changed = False
        for f in films:
            with state_lock:
                busy = status["np"] is not None or active is not None or not media_ok
            if busy:
                break
            try:
                sig = list(file_signature(f["id"]))
            except OSError:
                continue
            old = beq_auto.get(f["id"]) or {}
            if old.get("sig") == sig and old.get("key") == key:
                continue
            with state_lock:
                beq_auto_state["running"] = True
            info = old.get("probe") if old.get("sig") == sig else None
            if info is None:
                try:
                    info = loudness.probe_info(FFPROBE, os.path.join(MEDIA, *f["id"].split("/")))
                except (loudness.AnalyseError, OSError, ValueError) as e:
                    info = {"error": str(e)}
            if info.get("error"):
                result = {"digest": None, "reason": f"Datei nicht lesbar ({info['error']})"}
            else:
                result = beqmatch.match(
                    {"id": f["id"], "duration": info["duration"], "tracks": info["tracks"],
                     "containerTitle": info["title"]},
                    catalogue.films, catalogue.names, beq.audio_hint, beq_valid, catalogue.families)
            result.update(sig=sig, key=key, probe=info)
            if (old.get("digest"), old.get("reason")) != (result.get("digest"), result.get("reason")):
                log(f"BEQ automatisch: {f['id']} → {result.get('title') or '–'}: {result['reason']}")
            with state_lock:
                beq_auto[f["id"]] = result
                bump()
            changed = True
            time.sleep(0.05)
        for gone in [k for k in beq_auto if k not in known and media_ok and known]:
            with state_lock:
                beq_auto.pop(gone, None)
            changed = True
        with state_lock:
            beq_auto_state["running"] = False
            if changed:
                save_json(BEQ_AUTO_FILE, beq_auto)
                bump()


def beq_valid(entry):
    try:
        storm.eq_bands(entry)
        return True
    except storm.StormError:
        return False


# ------------------------------------------------------------------ API

def find_demo(demo_id):
    for d in ordered_demos():
        if d["id"] == demo_id:
            return d
    raise ValueError("Diese Datei liegt nicht mehr im Medienordner.")


def api_save_demo(body):
    def number(key):
        v = body.get(key)
        if v in (None, ""):
            return None
        f = float(v)
        # NaN, Unendlich oder Riesenwerte brächen später jede Zustandsabfrage dieses Titels.
        if not math.isfinite(f) or abs(f) > 48 * 3600:
            raise ValueError("Bitte eine gültige Zeit bzw. Lautstärke angeben.")
        return f

    demo = find_demo(str(body.get("id") or ""))
    title = str(body.get("title") or "").strip()
    start, end, volume = number("start") or 0.0, number("end"), number("volume")
    if start < 0:
        raise ValueError("Die Startzeit darf nicht negativ sein.")
    if end is not None and end <= start:
        raise ValueError("Das Ende muss nach dem Start liegen.")
    # Gespeichert wird der Wert ohne persönlichen Ausgleich; die Seite rechnet ihn heraus.
    if volume is not None and not -100 <= volume + float(settings().get("volumeOffset") or 0) <= 0:
        raise ValueError("Die Lautstärke muss zwischen -100 und 0 dB liegen.")
    preset = str(body.get("preset") or "").strip() or None
    digest = body.get("beq")
    if digest in ("", "auto"):
        digest = None              # automatische Zuordnung
    beq_title = None
    if digest not in (None, "none"):
        digest = str(digest)
        entry = catalogue.get(digest) if catalogue else None
        if not entry:
            raise ValueError("Diesen BEQ-Eintrag gibt es im Katalog nicht.")
        beq_title = f"{entry['title']} ({entry['year']})"
    meta = {"title": title if title and title != nice_title(demo["id"]) else None,
            "subtitle": str(body.get("subtitle") or "").strip() or None,
            "category": str(body.get("category") or "").strip() or None,
            "start": start or None, "end": end, "volume": volume,
            "preset": preset, "beq": digest or None, "beqTitle": beq_title}
    meta = {k: v for k, v in meta.items() if v is not None}
    with state_lock:
        if meta:
            library["meta"][demo["id"]] = meta
        else:
            library["meta"].pop(demo["id"], None)
        save_library()
        bump()


def api_settings(body):
    s = dict(settings())
    if "autoVolume" in body:
        s["autoVolume"] = bool(body["autoVolume"])
    if "applyOnRemote" in body:
        s["applyOnRemote"] = bool(body["applyOnRemote"])
    if "dialnorm" in body:
        s["dialnorm"] = bool(body["dialnorm"])
    if "baseVolume" in body:
        v = float(body["baseVolume"])
        if not -70 <= v <= 0:
            raise ValueError("Die Grundlautstärke muss zwischen -70 und 0 dB liegen.")
        s["baseVolume"] = v
    if "volumeOffset" in body:
        v = round(float(body["volumeOffset"]) * 2) / 2
        if not -30 <= v <= 10:
            raise ValueError("Der persönliche Ausgleich muss zwischen -30 und +10 dB liegen.")
        s["volumeOffset"] = v
    if "maxVolume" in body:
        v = round(float(body["maxVolume"]) * 2) / 2
        if not -70 <= v <= STORM_MAX_VOLUME:
            raise ValueError(f"Die höchste Lautstärke muss zwischen -70 und {STORM_MAX_VOLUME:g} dB liegen.")
        s["maxVolume"] = v
    for key in ("basePreset", "beqProfile"):
        if key in body:
            s[key] = str(body[key] or "").strip()[:60]
    if "beqProfiles" in body:
        s["beqProfiles"] = parse_beq_profiles(body["beqProfiles"])
    if not s["beqProfile"]:
        raise ValueError("Der Name des BEQ-Profils darf nicht leer sein.")
    with state_lock:
        beq_presets = {p["preset"].casefold() for p in storm_state["beq"]["profiles"].values()
                       if p["preset"] and not p["error"]}
    if s["basePreset"] and s["basePreset"].casefold() in beq_presets:
        raise ValueError(f"„{s['basePreset']}“ ist ein BEQ-Preset; als Preset ohne BEQ ein anderes wählen.")
    if any(base.casefold() in beq_presets for base in s["beqProfiles"]):
        raise ValueError("In der Zuordnung steht links ein BEQ-Preset; dort gehören die Presets ohne BEQ hin.")
    s.pop("subCount", None)
    with state_lock:
        library["settings"] = s
        save_library()
        bump()
    if STORM_HOST and beq_web() and any(k in body for k in ("beqProfiles", "beqProfile", "basePreset")):
        # Die Prüfung der BEQ-Profile hängt an der Zuordnung: neu lesen (schaltet nichts um).
        threading.Thread(target=storm_refresh, daemon=True).start()


def parse_beq_profiles(value):
    """„Pure = BEQ“ je Zeile (oder ein Objekt) → {Preset ohne BEQ: BEQ-Profil}."""
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, str):
        pairs = []
        for n, line in enumerate(value.splitlines(), 1):
            if not line.strip():
                continue
            base, sep, prof = line.partition("=")
            if not sep:
                raise ValueError(f"Zeile {n}: bitte „Preset = BEQ-Profil“ schreiben.")
            pairs.append((base, prof))
    else:
        raise ValueError("Die BEQ-Profile fehlen.")
    out = {}
    for base, prof in pairs:
        base, prof = str(base or "").strip()[:60], str(prof or "").strip()[:60]
        if not base or not prof:
            raise ValueError("In der Zuordnung fehlt ein Preset- oder Profilname.")
        if _named(out, base) is not None:
            raise ValueError(f"Das Preset „{base}“ steht zweimal in der Zuordnung.")
        out[base] = prof
    if len(out) > 12:
        raise ValueError("Höchstens 12 Zeilen in der Zuordnung.")
    return out


def api_beq_search(query):
    if not catalogue:
        raise ValueError("BEQ ist nicht eingerichtet.")
    q = (query.get("q") or [""])[0][:120]
    file_id = (query.get("id") or [""])[0]
    hint = analysis_view(file_id).get("audioHint", "") if file_id else ""
    return {"results": catalogue.search(q, hint), "audioHint": hint, "catalogue": catalogue.status}


def api_analyse(body):
    file_id = str(body.get("id") or "")
    find_demo(file_id)
    with state_lock:
        analysis.pop(file_id, None)
        save_json(ANALYSIS_FILE, analysis)
        bump()
    analysis_state["wake"].set()


def api_storm_refresh(body):
    if not STORM_HOST:
        raise ValueError("Für die StormAudio ist keine Adresse eingerichtet.")
    storm_refresh()


def api_beq_refresh(body):
    if not catalogue:
        raise ValueError("BEQ ist nicht eingerichtet.")
    beq_wake.set()


def in_folder(demo, folder):
    """Liegt die Demo im Ordner `folder` oder einem seiner Unterordner? ("" = alles)"""
    return not folder or demo["folder"] == folder or demo["folder"].startswith(folder + "/")


def api_move(body):
    """Verschiebt eine Demo um eine Stelle, aber nur innerhalb ihres eigenen Ordners."""
    with state_lock:
        demos = ordered_demos()
        ids = [d["id"] for d in demos]
        demo = find_demo(str(body.get("id")))
        i = ids.index(demo["id"])
        step = 1 if int(body.get("dir", 1)) > 0 else -1
        j = i + step
        while 0 <= j < len(ids) and demos[j]["folder"] != demo["folder"]:
            j += step
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            library["order"] = ids
            save_library()
            bump()


def resume_position(body, demo):
    """Optionale Fortsetzposition in ms (Weiterschauen). None: ab der Startzeit der Szene.

    Sie verschiebt nur den ersten Sprung; Start und Ende der Szene bleiben die Spulgrenzen.
    Ungültige Werte werden abgelehnt, bevor irgendetwas geändert wird (400)."""
    value = body.get("resumeMs")
    if value is None:
        return None
    if type(value) is not int or value < 0 or value > 48 * 3600 * 1000:
        raise ValueError("Die Fortsetzposition ist eine ganze Zahl von Millisekunden (höchstens 48 Stunden).")
    if demo["end"] is not None and value >= float(demo["end"]) * 1000:
        raise ValueError("Die Fortsetzposition liegt hinter dem Ende der Szene.")
    return value if value > int(demo["start"] * 1000) else None


def api_play(body):
    demo = find_demo(str(body.get("id")))
    resume_ms = resume_position(body, demo)
    start_demo(snapshot(demo), resume_ms=resume_ms)


def api_play_all(body):
    category = body.get("category")
    folder = str(body.get("folder") or "").strip("/")
    with state_lock:
        queue = [snapshot(d) for d in ordered_demos()
                 if d["section"] == "demo" and in_folder(d, folder)
                 and (not category or d["category"] == category)]
    if not queue:
        raise ValueError("Hier gibt es noch keine Demos.")
    start_demo(queue[0], queue, 0)


def api_next(body):
    with command_lock:
        with state_lock:
            a = active
        if not a or a["index"] + 1 >= len(a["queue"]):
            raise ValueError("Es gibt keine nächste Demo.")
        start_demo(a["queue"][a["index"] + 1], a["queue"], a["index"] + 1)


def api_folder(body):
    if body.get("path"):
        path = str(body["path"]).rstrip("/")
        if not folder_matches(path):
            raise ValueError("In diesem Ordner liegen nicht die Dateien aus dem Medienordner.")
        with state_lock:
            library["zidooFolder"] = path
            save_library()
            bump()
        return {"folder": path}
    search_folder("manual")
    return {"folder": library["zidooFolder"]}


def beq_auto_summary():
    if not catalogue:
        return None
    films = [f["id"] for f in files if f["section"] == "film" and f["kind"] == "video"]
    done = [beq_auto[i] for i in films if i in beq_auto]
    return {"films": len(films), "checked": len(done), "matched": sum(1 for a in done if a.get("digest")),
            "running": beq_auto_state["running"]}


def playing_view():
    """Unter state_lock: das laufende Medium samt Zeichen und, bei Videos, seinen Spuren."""
    np = status["np"]
    if not np:
        return None
    view = dict(np)
    if status["generation"] == generation and status["token"]:
        view["token"] = status["token"]
    if np["kind"] == "video" and tracks["path"] == np["path"]:
        view["tracks"] = {"audio": list(tracks["audio"]), "subtitle": list(tracks["subtitle"])}
    return view


def settings_view():
    """Einstellungen für die Oberfläche; `beqPreset` ist abgeleitet (das BEQ-Preset, das ein Film
    mit BEQ jetzt bekäme), `beqPresetFor` dasselbe je Preset, das ein Film fest eingestellt hat."""
    out = json.loads(json.dumps(settings()))
    out["beqPreset"], out["beqPresetFor"] = beq_preset_view()
    return out


def public_state():
    with state_lock:
        a = active
        measured = sum(1 for f in files if analysis.get(f["id"], {}).get("status") == "ok")
        failed = sum(1 for f in files if analysis.get(f["id"], {}).get("status") == "error")
        model, calibrated = volume_model()
        return {
            "name": APP_NAME,
            "zidoo": {"configured": bool(ZIDOO_HOST), "online": status["online"],
                      "model": status["model"], "folder": library["zidooFolder"],
                      "searching": folder_search["running"]},
            "storm": {"configured": bool(STORM_HOST), "maxVolume": max_volume(), "hardMax": STORM_MAX_VOLUME,
                      "presets": storm_state["presets"], "current": storm_state["current"],
                      "error": storm_state["error"], "checked": storm_state["checked"],
                      "last": storm_state["last"], "beq": storm_state["beq"]},
            "beq": {"enabled": bool(catalogue),
                    "status": catalogue.status if catalogue else "",
                    "loadedAt": catalogue.loaded_at if catalogue else 0,
                    "names": catalogue.names_status if catalogue else "",
                    "auto": beq_auto_summary()},
            "analysis": {"enabled": ANALYSE_ENABLED, "measured": measured, "failed": failed,
                         "total": sum(1 for f in files if f["kind"] == "video" or f["section"] == "film"),
                         "current": analysis_state["current"], "calibration": calibrated,
                         "reference": None if model is None else round(model, 1)},
            "settings": settings_view(),
            "sections": [{"label": l, "kind": k} for l, _, k in SECTIONS],
            "media": {"ok": media_ok, "label": FOLDER_LABEL},
            "haUrl": HA_URL,
            "playing": playing_view(),
            "seek": seek_window(),
            "preparing": preparing["text"],
            "active": None if not a else {
                "id": a["demo"]["id"], "phase": a["phase"], "start": a["demo"]["start"],
                "end": a["demo"]["end"], "resumeMs": a["resumeMs"], "index": a["index"],
                "count": len(a["queue"])},
            "notice": dict(notice),
            "version": version,
        }


ROUTES = {
    "/api/demos": api_save_demo,
    "/api/demos/move": api_move,
    "/api/play": api_play,
    "/api/playall": api_play_all,
    "/api/next": api_next,
    "/api/seek": api_seek,
    "/api/stop": lambda body: stop_playback(),
    "/api/pause": lambda body: pause_playback(body.get("state")),
    "/api/track": api_track,
    "/api/key": api_key,
    "/api/volume": api_volume,
    "/api/folder": api_folder,
    "/api/settings": api_settings,
    "/api/analyse": api_analyse,
    "/api/storm/refresh": api_storm_refresh,
    "/api/beq/refresh": api_beq_refresh,
}

STATIC_FILES = {"/": ("index.html", "text/html; charset=utf-8"),
                "/index.html": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/style.css": ("style.css", "text/css; charset=utf-8"),
                "/icon.svg": ("icon.svg", "image/svg+xml")}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                               "base-uri 'self'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "eclipse-kino"
    sys_version = ""

    def log_message(self, *args):
        pass

    def send_body(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, code=200):
        self.send_body(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

    def handle_api(self, fn):
        try:
            self.send_json(fn())
        except PlaybackChanged as e:
            self.send_json({"error": str(e)}, 409)
        except NotStarted as e:
            self.send_json({"error": str(e)}, 503)
        except ZidooError as e:
            self.send_json({"error": str(e)}, 502)
        except storm.StormError as e:
            self.send_json({"error": str(e)}, 502)
        except KeyError as e:
            self.send_json({"error": f"Angabe fehlt: {e}"}, 400)
        except (ValueError, TypeError, OverflowError) as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:      # nie eine Anfrage ohne Antwort lassen
            log(f"Fehler in {self.path}: {e.__class__.__name__}: {e}")
            self.send_json({"error": "Interner Fehler im Kino. Details stehen im Protokoll."}, 500)

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in STATIC_FILES:
            name, ctype = STATIC_FILES[url.path]
            with open(os.path.join(STATIC, name), "rb") as f:
                return self.send_body(200, f.read(), ctype)
        if url.path == "/api/health":
            return self.send_json({"ok": True, "media": media_ok})
        if url.path == "/api/state":
            return self.handle_api(public_state)
        if url.path == "/api/demos":
            return self.handle_api(ordered_demos)
        if url.path == "/api/volume":
            return self.handle_api(storm_level)
        if url.path == "/api/beq/search":
            return self.handle_api(lambda: api_beq_search(query))
        if url.path == "/api/browse":
            q = lambda k, d="": query.get(k, [d])[0]
            return self.handle_api(lambda: browse(q("path"), q("via", "list"), int(q("type", "0"))))
        self.send_json({"error": "Nicht gefunden"}, 404)

    def do_POST(self):
        # Nur JSON: fremde Webseiten können ohne CORS-Freigabe keine solchen Anfragen senden.
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return self.send_json({"error": "Nur JSON-Anfragen"}, 415)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return self.send_json({"error": "Ungültige Anfrage"}, 400)
        if length > 65536:
            return self.send_json({"error": "Anfrage zu groß"}, 413)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.send_json({"error": "Ungültige Anfrage"}, 400)
        route = ROUTES.get(urlparse(self.path).path)
        if not route:
            return self.send_json({"error": "Nicht gefunden"}, 404)
        self.handle_api(lambda: route(body) or {"ok": True})


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    os.makedirs(DATA, exist_ok=True)
    if library_migrated:
        save_library()
        log(f"Bibliothek auf die ganze Freigabe umgestellt (Präfix {MIGRATE_PREFIX}).")
    loops = [media_loop, engine_loop, folder_loop]
    if ANALYSE_ENABLED:
        loops.append(analysis_loop)
    if catalogue:
        loops.append(beq_loop)
        loops.append(beq_auto_loop)
    for target in loops:
        threading.Thread(target=resilient(target), daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} ist belegt.")
    server.daemon_threads = True
    log(f"{APP_NAME} läuft auf Port {PORT}; Medien {MEDIA}, Zidoo {ZIDOO_HOST or '-'}, "
        f"Storm {STORM_HOST or '-'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

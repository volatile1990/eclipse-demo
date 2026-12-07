"""Simulierter Zidoo für die Tests.

Bildet die Aufrufe nach, die Eclipse Demo benutzt, einschließlich des Wegs zu
einer SMB-Freigabe (getDevices → getHost → Freigaben → Ordner). Die Dateien im
Demo-Ordner spiegelt er aus einem lokalen Verzeichnis.

Aufruf: python mock_zidoo.py <port> <demo-verzeichnis> [unterpfad in der Freigabe]
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

PORT, MEDIA = int(sys.argv[1]), sys.argv[2]
SUBPATH = sys.argv[3].strip("/") if len(sys.argv) > 3 else "Demos/Preview"
SMB_DEVICE = "/tmp/ramfs/mnt/"
SMB_HOST = "/mnt/smb/192.168.1.88"
SHARE = SMB_HOST + "#Cinema"
FOLDER = SHARE + ("/" + SUBPATH if SUBPATH else "")
DURATION = 120_000   # jede Datei dauert 2 Minuten
SPEED = 10           # Zeitraffer: 10 s Film pro echter Sekunde

lock = threading.Lock()
player = {"path": None, "pos": 0.0, "playing": False, "switching": False, "t": time.time(), "audio": 0, "subtitle": 1}
# Wie der Z3000 PRO: beide Listen stehen unter "subtitles", Untertitel 0 ist "Off".
AUDIO = [{"title": "Deutsch Dolby Digital Plus 7.1 48,0KHz", "isClose": False, "index": 0},
         {"title": "Englisch Dolby TrueHD 7.1 48,0KHz", "isClose": False, "index": 1}]
SUBTITLES = [{"title": "Off", "isClose": True, "index": 0},
             {"title": "German(Deutsch Forced)-Forced  Internal SRT", "isClose": False, "index": 1},
             {"title": "English(English SDH) PGS", "isClose": False, "index": 2}]
calls = []


def tick():
    now = time.time()
    if player["path"] and player["playing"]:
        player["pos"] += (now - player["t"]) * 1000 * SPEED
        if player["pos"] >= DURATION:
            player["path"] = None
    player["t"] = now


def local(path):
    """Zidoo-Pfad im Demo-Ordner → lokaler Pfad, sonst None."""
    if path == FOLDER:
        return MEDIA
    if path.startswith(FOLDER + "/"):
        return os.path.join(MEDIA, *path[len(FOLDER) + 1:].split("/"))
    return None


def listing(path):
    # Der Z3000 PRO liefert absolute Pfade URL-kodiert in den JSON-Feldern.
    if FOLDER.startswith(path + "/") and path.startswith(SHARE):
        name = FOLDER[len(path) + 1:].split("/")[0]
        return {"status": 200, "isExists": True, "filelist": [
            {"name": name, "path": quote(path + "/" + name, safe=""), "type": 0}]}
    target = local(path)
    if target is None or not os.path.isdir(target):
        return {"status": 200, "isExists": False, "filelist": []}
    entries = []
    for name in sorted(os.listdir(target)):
        full = os.path.join(target, name)
        entries.append({"name": name, "path": quote(path + "/" + name, safe=""),
                        "type": 0 if os.path.isdir(full) else 2})
    return {"status": 200, "isExists": True, "perentPath": path.rsplit("/", 1)[0], "filelist": entries}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        p = url.path
        with lock:
            tick()
            music = bool(player["path"] and player["path"].endswith(".flac"))
            if p not in ("/ZidooVideoPlay/getPlayStatus", "/ZidooMusicControl/v2/getState", "/calls"):
                calls.append({"path": p, "query": q})
            out = {"status": 200}
            if p == "/ZidooControlCenter/getModel":
                out.update(model="Z3000 Pro (Test)")
            elif p == "/ZidooVideoPlay/getPlayStatus":
                if player["switching"]:
                    out = {"status": 804}
                elif player["path"] and not music:
                    out["video"] = {"status": 1 if player["playing"] else 2,
                                    "title": player["path"].rsplit("/", 1)[-1], "path": player["path"],
                                    "duration": DURATION, "currentPosition": int(player["pos"])}
                    out["audio"] = {"index": player["audio"], "information": AUDIO[player["audio"]]["title"]}
                    out["subtitle"] = {"index": player["subtitle"], "information": SUBTITLES[player["subtitle"]]["title"]}
                else:
                    out = {"status": 806}
            elif p == "/ZidooMusicControl/v2/getState":
                if music:
                    out = {"state": 3 if player["playing"] else 2,
                           "playingMusic": {"title": player["path"].rsplit("/", 1)[-1],
                                            "uri": quote(player["path"], safe="")},
                           "position": int(player["pos"]), "duration": DURATION}
                else:
                    out = {"state": 0}
            elif p in ("/ZidooVideoPlay/getAudioList", "/ZidooVideoPlay/getSubtitleList"):
                if player["path"] and not music:
                    rows = AUDIO if p.endswith("AudioList") else SUBTITLES
                    out.update(size=len(rows), subtitles=rows)
                else:
                    out = {"status": 806}
            elif p in ("/ZidooVideoPlay/setAudio", "/ZidooVideoPlay/setSubtitle"):
                rows, kind = (AUDIO, "audio") if p.endswith("Audio") else (SUBTITLES, "subtitle")
                if player["path"] and not music and 0 <= int(q["index"]) < len(rows):
                    player[kind] = int(q["index"])
                else:
                    out = {"status": 806}
            elif p == "/ZidooFileControl/getDevices":
                out["devices"] = [{"name": "Intern", "path": "/storage/emulated/0", "type": 1000},
                                  {"name": "SMB", "path": SMB_DEVICE, "type": 1005}]
            elif p == "/ZidooFileControl/getHost":
                out["hosts"] = ([{"ip": quote(SMB_HOST, safe=""), "type": 1007, "name": SMB_HOST}]
                                if q.get("path") == SMB_DEVICE and q.get("type") == "1005" else [])
            elif p == "/ZidooFileControl/getFileList":
                if q.get("path") == SMB_HOST and q.get("type") == "1007":
                    out["filelist"] = [{"name": "Cinema", "path": quote(SHARE, safe=""), "type": 0}]
                else:
                    out = listing(q.get("path", ""))
            elif p == "/ZidooFileControl/openFile":
                target = local(q.get("path", ""))
                if target and os.path.isfile(target):
                    player.update(path=q["path"], pos=0.0, playing=True, switching=False)
                else:
                    out = {"status": 404}
            elif p in ("/ZidooVideoPlay/seekTo", "/ZidooMusicControl/seekTo"):
                if player["path"] and music == (p == "/ZidooMusicControl/seekTo"):
                    player["pos"] = float(q["time" if music else "positon"])
                else:
                    out = {"status": 806}
            elif p == "/ZidooControlCenter/RemoteControl/sendkey":
                if q["key"] == "Key.MediaStop":
                    player.update(path=None, switching=False)
                elif q["key"] == "Key.MediaPlay.Pause":
                    player["playing"] = not player["playing"]
            elif p == "/calls":
                out = {"calls": list(calls)}
            elif p == "/remote-open":           # Test: jemand startet etwas mit der Fernbedienung
                player.update(path=q["path"], pos=0.0, playing=True, switching=False)
            elif p == "/remote-loading":
                player["switching"] = True
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

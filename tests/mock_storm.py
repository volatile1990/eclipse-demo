"""Simulierte StormAudio für die Tests: TCP-API, Weboberfläche (EQ-Bänder) und ein kleiner BEQ-Katalog.

Aufruf: python mock_storm.py <tcp-port> <http-port>
"""
import json
import re
import socket
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TCP_PORT, HTTP_PORT = int(sys.argv[1]), int(sys.argv[2])
# Wie im Kino: Presets ohne BEQ (Pure, LFE +5) und je ein BEQ-Profil dazu, dessen Preset
# einen beliebigen Namen trägt („Preset 4“, „Preset 1“).
PRESETS = {1: "Pure", 2: "Preset 4", 3: "Musik", 4: "LFE +5", 5: "Preset 1"}
state = {"preset": 1, "vol": -30.0, "mute": False, "profile": 583}
lock = threading.Lock()
calls = []   # {"tcp": "..."} oder {"web": "...", ...}

# Weboberfläche wie Firmware 4.7r3p1: Profile ("EqList") gehören zu Presets ("PresetList",
# Feld "eq"); je Profil und Kanal 20 EQ-Bänder; ein gemeinsamer Bearbeitungspuffer.
# Wie die echte Storm schaltet das Öffnen der EQ-Seite eines Profils dieses Profil aktiv.
PASSWORD = "geheim"
PRESET_PROFILE = {1: 583, 2: 594, 3: 590, 4: 584, 5: 591}
PROFILES = {583: "Pure v4", 594: "BEQ", 590: "Musik", 584: "LFE +5", 591: "BEQ +5"}
CHANNELS = {1: "Left Front", 4: "Main Sub / LFE channel", 5: "Main Sub / LFE channel 2"}
EQS = {}
_next = [1000]
for _pid in PROFILES:
    for _ch in CHANNELS:
        EQS[(_pid, _ch)] = []
        for _n in range(20):
            _next[0] += 1
            EQS[(_pid, _ch)].append({"id": _next[0], "type": 0, "frequency": 1000, "gain": 960, "q": 0.25,
                                     "bypass": 0, "filternumber": _n, "channel": _ch, "zone_id": 2,
                                     "zone_profiles_id": _pid})
web = {"sessions": set(), "buffer": None, "shared_profile": False}

CATALOGUE = [
    {"title": "Testfilm", "year": "2020", "audioTypes": ["Atmos"], "content_type": "film", "author": "aron7awol",
     "catalogue_url": "https://example.invalid/testfilm", "filters": [
         {"type": "LowShelf", "freq": 22.0, "gain": 5.0, "q": 0.9, "count": 1},
         {"type": "PeakingEQ", "freq": 60.0, "gain": -1.5, "q": 1.0}],
     "warning": "", "mv": "2.5", "edition": "", "note": "", "theMovieDB": "1", "altTitle": "", "runtime": "1",
     "digest": "d-testfilm"},
    {"title": "Testfilm 2", "year": "2022", "audioTypes": ["DTS-HD MA 5.1"], "content_type": "film",
     "author": "mobe1969", "catalogue_url": "", "filters": [{"type": "LowShelf", "freq": 18, "gain": 3, "q": 0.7}],
     "warning": "", "mv": "0", "edition": "", "note": "", "theMovieDB": "2", "altTitle": "", "runtime": "1", "digest": "d-tf2"},
    {"title": "Eine Serie", "year": "2021", "audioTypes": ["DD+ Atmos"], "content_type": "TV", "author": "x",
     "catalogue_url": "", "filters": [{"type": "LowShelf", "freq": 20, "gain": 4, "q": 0.7}],
     "warning": "", "mv": "0", "digest": "d-tv"},
]


def tcp_preset():
    # Wie die echte Storm nach Änderungen über die Weboberfläche: ein gelöschtes Preset.
    return 428 if state.get("stale") else state["preset"]


def answer(line):
    """Antwortzeilen auf einen Befehl."""
    if line == "ssp.procstate":
        return ["ssp.procstate.[2]"]
    if line == "ssp.preset":
        return [f"ssp.preset.[{tcp_preset()}]"]
    if line == "ssp.preset.list":
        return (["ssp.preset.start"]
                + [f'ssp.preset.list.["{n}", {i}, "[1]", 0, 0, 0, 0, 0]' for i, n in PRESETS.items()]
                + ["ssp.preset.end"])
    if line.startswith("ssp.preset.[") and line.endswith("]"):
        wanted = int(line[len("ssp.preset.["):-1])
        if wanted in PRESETS:
            state.update(preset=wanted, profile=PRESET_PROFILE[wanted], stale=False)
        return [f"ssp.preset.[{state['preset']}]"]
    if line.startswith("ssp.vol.[") and line.endswith("]"):
        state["vol"] = float(line[len("ssp.vol.["):-1])
        return [f"ssp.vol.[{state['vol']:.1f}]"]
    if line == "ssp.vol":
        return [f"ssp.vol.[{state['vol']:.1f}]"]
    if line in ("ssp.mute.on", "ssp.mute.off"):
        state["mute"] = line == "ssp.mute.on"
        return [line]
    return ["error"]


def client(conn):
    with conn:
        with lock:
            initial = ["ssp.power.on", "ssp.procstate.[2]", f"ssp.preset.[{tcp_preset()}]",
                       f"ssp.vol.[{state['vol']:.1f}]", "ssp.mute." + ("on" if state["mute"] else "off")]
        conn.sendall(("\n".join(initial) + "\n").encode())
        buf = b""
        while True:
            try:
                data = conn.recv(4096)
            except OSError:
                return
            if not data:
                return
            buf += data
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                line = raw.decode().strip()
                if not line:
                    continue
                if line == "ssp.close":
                    return
                with lock:
                    calls.append({"tcp": line})
                    out = answer(line)
                conn.sendall(("\n".join(out) + "\n").encode())


def tcp_server():
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", TCP_PORT))
    srv.listen()
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=client, args=(conn,), daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, ctype="application/json", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def logged_in(self):
        m = re.search(r"PHPSESSID=(\w+)", self.headers.get("Cookie") or "")
        return bool(m and m.group(1) in web["sessions"])

    def g_state(self):
        active = state["profile"]
        # "active" heißt in der echten Presetliste nur „verfügbar“: steht bei allen auf 1.
        plist = [{"id": i, "name": n, "eq": PRESET_PROFILE[i], "active": 1} for i, n in PRESETS.items()]
        if web["shared_profile"]:
            plist[2]["eq"] = 594
        # Wie die echte Storm: "Preset" kann veraltet sein (gelöschtes Preset 428).
        return {"Preset": 428, "ActiveProfile": active,
                "EqList": [{"id": 1, "name": "Downmix", "zone_id": 1, "active": 1}]
                + [{"id": i, "name": n, "zone_id": 2, "active": int(i == active)} for i, n in PROFILES.items()],
                "PresetList": plist}

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/index.php":
            return self.reply(200, b"<html>StormAudio</html>", "text/html")
        if url.path == "/login.php":
            return self.reply(200, b'<form action="./login.php" method="post"><input type="password" name="password">'
                                   b'<input type="submit" name="connexion"></form>', "text/html")
        if url.path in ("/main-speakers.php", "/equalizer.php"):
            if not self.logged_in():
                return self.reply(302, b"", "text/html", {"Location": "/login.php"})
            with lock:
                if url.path == "/main-speakers.php":
                    body = "<script>\n    g_state = " + json.dumps(self.g_state()) + ";\n</script>"
                    return self.reply(200, body.encode(), "text/html")
                pid, ch = int(q["profile"]), int(q["canal"])
                if pid != state["profile"]:
                    state["profile"] = pid          # hörbares Umschalten, das die Startzentrale vermeiden muss
                    calls.append({"web": "switch", "profile": pid})
                if ch:
                    web["buffer"] = [dict(r) for r in EQS[(pid, ch)]]
                opts = "".join(f'<option value="{c}">{c} :: {n}</option>' for c, n in CHANNELS.items())
                copy = "".join(f'<optgroup label="{name}">' + "".join(
                    f'<option value="{p}-{c}"> {c} : {n} </option>' for c, n in CHANNELS.items()) + "</optgroup>"
                    for p, name in PROFILES.items())
                return self.reply(200, f'<select>{opts}</select><select name="copy" multiple="multiple">{copy}'
                                       f'</select>'.encode(), "text/html")
        if self.path == "/calls":
            with lock:
                return self.reply(200, json.dumps({"calls": calls, "state": state,
                                                   "eqs": {f"{k[0]}/{k[1]}": v for k, v in EQS.items()}}).encode())
        if url.path == "/set-preset":     # jemand wählt an der Storm ein Preset
            with lock:
                state.update(preset=int(q["id"]), profile=PRESET_PROFILE[int(q["id"])], stale=q.get("stale") == "1")
            return self.reply(200, b"{}")
        if url.path == "/share-profile":
            web["shared_profile"] = q.get("on") == "1"
            return self.reply(200, b"{}")
        if self.path == "/beq/version.txt":
            return self.reply(200, b"v1\n", "text/plain")
        if self.path == "/beq/database.json":
            return self.reply(200, json.dumps(CATALOGUE).encode())
        self.reply(404, b"{}")

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        if self.path == "/login.php":
            if form.get("password") == PASSWORD and "connexion" in form:
                sid = uuid.uuid4().hex
                web["sessions"].add(sid)
                return self.reply(302, b"", "text/html", {"Location": "/index.php",
                                                         "Set-Cookie": f"PHPSESSID={sid}; path=/"})
            return self.reply(200, b'<input type="password" name="password">', "text/html")
        if self.path == "/sparql":          # Wikidata: deutsche Titel zu TMDB-Nummern
            asked = re.findall(r'"(\d+)"', form.get("query", ""))
            with lock:
                calls.append({"wikidata": asked})
            rows = [{"tmdb": {"value": "2"}, "l": {"value": "Der Probefilm"}},
                    {"tmdb": {"value": "2"}, "a": {"value": "Probefilm Zwei"}}]
            return self.reply(200, json.dumps({"results": {"bindings": [r for r in rows
                                                                        if r["tmdb"]["value"] in asked]}}).encode())
        if self.path != "/scripts/ajaxMYSQL.php":
            return self.reply(404, b"{}")
        with lock:
            if form.get("submit") == "getAllEQsTmpPerChannel":
                return self.reply(200, json.dumps(web["buffer"] or []).encode())
            if form.get("submit") == "saveEqsTmp" and form.get("temp") == "0":
                rows = {}
                for k, v in form.items():
                    m = re.match(r"data\[(\d+)\]\[(\w+)\]$", k)
                    if m:
                        rows.setdefault(int(m.group(1)), {})[m.group(2)] = v
                for r in rows.values():
                    pid, ch = int(r["zone_profiles_id"]), int(r["channel"])
                    for row in EQS[(pid, ch)]:
                        if row["id"] == int(r["id"]):
                            row.update(type=int(r["type"]), frequency=int(round(float(r["frequency"]))),
                                       gain=int(r["gain"]), q=round(round(float(r["q"]) / 0.05) * 0.05, 2),
                                       bypass=int(r["bypass"]))
                for pid, ch in sorted({(int(r["zone_profiles_id"]), int(r["channel"])) for r in rows.values()}):
                    calls.append({"web": "saveEqsTmp", "profile": pid, "channel": ch})
                return self.reply(200, b"0")
            if form.get("submit") == "copyequalizer":
                data = {}
                for k, v in form.items():
                    m = re.match(r"data\[(\d+)\]\[(\w+)\]$", k)
                    if m:
                        data.setdefault(int(m.group(1)), {})[m.group(2)] = v
                for target in parse_qs(raw).get("copy[]", []):
                    pid, ch = (int(x) for x in target.split("-"))
                    for row in EQS[(pid, ch)]:
                        b = data[row["filternumber"]]
                        row.update(type=int(b["type"]), frequency=int(b["frequency"]), gain=int(b["gain"]),
                                   q=round(float(b["q"]), 2), bypass=int(b["bypass"]))
                    calls.append({"web": "copy", "profile": pid, "channel": ch,
                                  "active": pid == state["profile"]})
                return self.reply(200, b"1")
        return self.reply(200, b"0")


threading.Thread(target=tcp_server, daemon=True).start()
ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler).serve_forever()

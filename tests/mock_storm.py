"""Simulierte StormAudio für die Tests: TCP-API, MSO-Import und ein kleiner BEQ-Katalog.

Aufruf: python mock_storm.py <tcp-port> <http-port>
"""
import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TCP_PORT, HTTP_PORT = int(sys.argv[1]), int(sys.argv[2])
PRESETS = {1: "Film", 2: "BEQ", 3: "Musik"}
state = {"preset": 1, "vol": -30.0}
lock = threading.Lock()
calls = []   # {"tcp": "..."} oder {"mso": {...}}

CATALOGUE = [
    {"title": "Testfilm", "year": "2020", "audioTypes": ["Atmos"], "content_type": "film", "author": "aron7awol",
     "catalogue_url": "https://example.invalid/testfilm", "filters": [
         {"type": "LowShelf", "freq": 22.0, "gain": 5.0, "q": 0.9, "count": 1},
         {"type": "PeakingEQ", "freq": 60.0, "gain": -1.5, "q": 1.0}],
     "warning": "", "mv": "2.5", "edition": "", "note": "", "theMovieDB": "1", "altTitle": "",
     "digest": "d-testfilm"},
    {"title": "Testfilm 2", "year": "2022", "audioTypes": ["DTS-HD MA 5.1"], "content_type": "film",
     "author": "mobe1969", "catalogue_url": "", "filters": [{"type": "LowShelf", "freq": 18, "gain": 3, "q": 0.7}],
     "warning": "", "mv": "0", "edition": "", "note": "", "theMovieDB": "2", "altTitle": "", "digest": "d-tf2"},
    {"title": "Eine Serie", "year": "2021", "audioTypes": ["DD+ Atmos"], "content_type": "TV", "author": "x",
     "catalogue_url": "", "filters": [{"type": "LowShelf", "freq": 20, "gain": 4, "q": 0.7}],
     "warning": "", "mv": "0", "digest": "d-tv"},
]


def answer(line):
    """Antwortzeilen auf einen Befehl."""
    if line == "ssp.procstate":
        return ["ssp.procstate.[2]"]
    if line == "ssp.preset":
        return [f"ssp.preset.[{state['preset']}]"]
    if line == "ssp.preset.list":
        return (["ssp.preset.start"]
                + [f'ssp.preset.list.["{n}", {i}, "[1]", 0, 0, 0, 0, 0]' for i, n in PRESETS.items()]
                + ["ssp.preset.end"])
    if line.startswith("ssp.preset.[") and line.endswith("]"):
        wanted = int(line[len("ssp.preset.["):-1])
        if wanted in PRESETS:
            state["preset"] = wanted
        return [f"ssp.preset.[{state['preset']}]"]
    if line.startswith("ssp.vol.[") and line.endswith("]"):
        state["vol"] = float(line[len("ssp.vol.["):-1])
        return [f"ssp.vol.[{state['vol']:.1f}]"]
    return ["error"]


def client(conn):
    with conn:
        with lock:
            initial = ["ssp.power.on", "ssp.procstate.[2]", f"ssp.preset.[{state['preset']}]",
                       f"ssp.vol.[{state['vol']:.1f}]", "ssp.mute.off"]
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

    def do_GET(self):
        if self.path == "/calls":
            with lock:
                return self.reply(200, json.dumps({"calls": calls, "state": state}).encode())
        if self.path == "/beq/version.txt":
            return self.reply(200, b"v1\n", "text/plain")
        if self.path == "/beq/database.json":
            return self.reply(200, json.dumps(CATALOGUE).encode())
        self.reply(404, b"{}")

    def do_POST(self):
        if self.path == "/redirect/mso.php":     # wie die Storm: http → https
            return self.reply(301, b"", "text/plain", {"Location": "/mso.php"})
        if self.path != "/mso.php":
            return self.reply(404, b"{}")
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with lock:
            calls.append({"mso": json.loads(raw)})
        self.reply(200, json.dumps({"ok": False, "parser": {"stdout": "Modifications have been committed"}}).encode())


threading.Thread(target=tcp_server, daemon=True).start()
ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler).serve_forever()

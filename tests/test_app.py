"""Ende-zu-Ende-Tests: Eclipse Demo gegen einen simulierten Zidoo.

python -m unittest discover -s tests -v
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDER = "/mnt/smb/192.168.1.88#Cinema/Demos/Preview"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("node"), "Node.js fehlt")
class ScriptTest(unittest.TestCase):
    def test_app_js_parses(self):
        # Ein Syntaxfehler legt die ganze Seite lahm, ohne dass ein API-Test es merkt.
        result = subprocess.run(["node", "--check", os.path.join(ROOT, "app", "static", "app.js")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class EclipseDemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        media = os.path.join(cls.tmp.name, "media")
        os.makedirs(os.path.join(media, "Musik", "Atmos"))
        os.makedirs(os.path.join(media, "100%2F + Grüße", "Details"))
        os.makedirs(os.path.join(media, ".intern"))
        for name in ("01 Größter Film & Co %2F.mkv", "02_Zweite_Szene.mp4", "Musik/Lied.flac",
                     "Musik/Atmos/Tief.flac", "notizen.txt", ".versteckt.mkv", ".intern/geheim.mkv"):
            open(os.path.join(media, *name.split("/")), "wb").close()
        cls.media = media
        cls.zport, cls.port = free_port(), free_port()
        env = dict(os.environ, EDEMO_DATA=os.path.join(cls.tmp.name, "data"), EDEMO_MEDIA=media,
                   EDEMO_PORT=str(cls.port), ZIDOO_HOST="127.0.0.1", ZIDOO_PORT=str(cls.zport),
                   PYTHONIOENCODING="utf-8")
        cls.procs = [
            subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_zidoo.py"), str(cls.zport), media]),
            subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py")], env=env,
                             stdout=subprocess.DEVNULL),
        ]
        cls.wait(lambda s: s["zidoo"]["folder"] == FOLDER, 30, "Ordnersuche")

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            p.terminate()
            p.wait()
        cls.tmp.cleanup()

    # ---------------------------------------------------------- Helfer
    @classmethod
    def call(cls, path, body=None, base=None, ctype="application/json"):
        url = (base or f"http://127.0.0.1:{cls.port}") + path
        req = Request(url, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": ctype})
        for attempt in range(40):
            try:
                with urlopen(req, timeout=15) as r:
                    return r.status, json.loads(r.read()), dict(r.headers)
            except HTTPError as e:
                return e.code, json.loads(e.read()), dict(e.headers)
            except OSError:
                time.sleep(0.25)
        raise AssertionError("Server nicht erreichbar")

    @classmethod
    def state(cls):
        return cls.call("/api/state")[1]

    @classmethod
    def wait(cls, cond, timeout=20, what=""):
        end = time.time() + timeout
        while time.time() < end:
            s = cls.state()
            if cond(s):
                return s
            time.sleep(0.2)
        raise AssertionError(f"Zeitüberschreitung: {what} | {json.dumps(cls.state(), ensure_ascii=False)}")

    def zcalls(self):
        return self.call("/calls", base=f"http://127.0.0.1:{self.zport}")[1]["calls"]

    def demos(self):
        return self.call("/api/demos")[1]

    def demo(self, title):
        return next(d for d in self.demos() if d["title"] == title)

    def stop(self):
        self.call("/api/stop", {})
        self.wait(lambda s: s["playing"] is None and s["active"] is None, what="Stopp")

    def remote_open(self, path):
        self.call("/remote-open?" + urlencode({"path": path}), base=f"http://127.0.0.1:{self.zport}")

    def seek(self, token, **command):
        code, result, _ = self.call("/api/seek", {"token": token, **command})
        self.assertEqual(code, 200, result)
        return result["positionMs"]

    # ----------------------------------------------------------- Tests
    def test_01_folder_scan(self):
        demos = self.demos()
        self.assertEqual([(d["title"], d["category"], d["kind"], d["folder"]) for d in demos], [
            ("01 Größter Film & Co %2F", "Film", "video", ""),
            ("02 Zweite Szene", "Film", "video", ""),
            ("Lied", "Musik", "music", "Musik"),
            ("Tief", "Musik", "music", "Musik/Atmos")])

    def test_02_scene_with_start_and_end(self):
        a = self.demo("01 Größter Film & Co %2F")
        code, body, _ = self.call("/api/demos", {"id": a["id"], "title": "Szene A", "start": 30, "end": 60})
        self.assertEqual(code, 200, body)
        self.wait(lambda s: any(d["title"] == "Szene A" for d in self.demos()), what="Titel")
        n = len(self.zcalls())
        self.assertEqual(self.call("/api/play", {"id": a["id"]})[0], 200)
        s = self.wait(lambda s: s["active"] and s["active"]["phase"] == "running", what="läuft")
        self.assertGreaterEqual(s["playing"]["position"], 27000)
        self.assertEqual(s["playing"]["path"], FOLDER + "/01 Größter Film & Co %2F.mkv")
        self.wait(lambda s: s["active"] is None and s["playing"] is None, what="Ende")
        new = [c["path"] + json.dumps(c["query"], ensure_ascii=False) for c in self.zcalls()[n:]]
        self.assertTrue(any('seekTo{"positon": "30000"}' in c for c in new), new)
        self.assertIn("Key.MediaStop", new[-1])

    def test_03_play_all_in_order(self):
        ids = [d["id"] for d in self.demos()]
        self.call("/api/playall", {})
        seen, end = [], time.time() + 80
        while time.time() < end:
            s = self.state()
            if s["active"] and (not seen or seen[-1] != s["active"]["id"]):
                seen.append(s["active"]["id"])
                self.assertEqual(s["active"]["count"], 4)
            if seen == ids and s["active"] is None:
                break
            time.sleep(0.2)
        self.assertEqual(seen, ids)

    def test_04_remote_takes_over(self):
        self.call("/api/playall", {"folder": "Musik/Atmos"})
        s = self.wait(lambda s: s["active"] and s["active"]["phase"] == "running", what="Atmos-Ordner")
        self.assertEqual(s["active"]["count"], 1)
        self.assertEqual(s["playing"]["path"], FOLDER + "/Musik/Atmos/Tief.flac")
        other = FOLDER + "/02_Zweite_Szene.mp4"
        self.remote_open(other)
        self.wait(lambda s: s["active"] is None, what="gibt ab")
        time.sleep(2)
        self.assertEqual(self.state()["playing"]["path"], other)
        self.stop()

    def test_05_pause_next_stop(self):
        self.call("/api/playall", {"category": "Film"})
        first = self.demos()[0]["id"]
        self.wait(lambda s: s["active"] and s["active"]["id"] == first, what="erste")
        self.call("/api/pause", {})
        self.wait(lambda s: s["playing"] and s["playing"]["state"] == "paused", what="Pause")
        # Mit Zielzustand: schon pausiert, also keine Taste; ein Doppelklick hebt sich nicht auf.
        keys = lambda: sum(1 for c in self.zcalls() if c["query"].get("key") == "Key.MediaPlay.Pause")
        before = keys()
        self.assertEqual(self.call("/api/pause", {"state": "paused"})[0], 200)
        self.assertEqual(keys(), before)
        self.assertEqual(self.call("/api/pause", {"state": "playing"})[0], 200)
        self.assertEqual(self.call("/api/pause", {"state": "playing"})[0], 200)
        self.assertEqual(keys(), before + 1)
        self.wait(lambda s: s["playing"] and s["playing"]["state"] == "playing", what="Weiter")
        self.assertEqual(self.call("/api/pause", {"state": "laut"})[0], 400)
        self.assertEqual(self.call("/api/next", {})[0], 200)
        self.wait(lambda s: s["active"] and s["active"]["index"] == 1 and s["active"]["phase"] == "running",
                  what="nächste")
        self.assertEqual(self.call("/api/next", {})[0], 400)
        self.stop()

    def test_06_reorder_and_new_file(self):
        before = [d["title"] for d in self.demos()]
        # Einziger Eintrag in seinem Ordner: Verschieben ändert nichts
        self.call("/api/demos/move", {"id": self.demo("Tief")["id"], "dir": 1})
        self.assertEqual([d["title"] for d in self.demos()], before)
        # Innerhalb der obersten Ebene tauschen die beiden Filme
        self.call("/api/demos/move", {"id": self.demo("02 Zweite Szene")["id"], "dir": -1})
        self.assertEqual([d["id"] for d in self.demos()][:2], ["02_Zweite_Szene.mp4", "01 Größter Film & Co %2F.mkv"])
        self.call("/api/demos/move", {"id": self.demo("02 Zweite Szene")["id"], "dir": 1})
        open(os.path.join(self.media, "03 Neu.mkv"), "wb").close()
        self.wait(lambda s: any(d["title"] == "03 Neu" for d in self.demos()), 15, "neue Datei")
        root = [d["title"] for d in self.demos() if d["folder"] == ""]
        self.assertEqual(root[-1], "03 Neu")   # neue Datei: ans Ende ihres Ordners
        os.remove(os.path.join(self.media, "03 Neu.mkv"))
        self.wait(lambda s: not any(d["title"] == "03 Neu" for d in self.demos()), 15, "Datei weg")
        code, body, _ = self.call("/api/play", {"id": "03 Neu.mkv"})
        self.assertEqual(code, 400, body)

    def test_07_validation_and_headers(self):
        a = self.demos()[0]
        self.assertEqual(self.call("/api/demos", {"id": a["id"], "start": 50, "end": 40})[0], 400)
        self.assertEqual(self.call("/api/demos", {"id": a["id"], "volume": 5})[0], 400)
        # NaN, Unendlich und Riesenwerte brächen sonst jede Zustandsabfrage dieses Titels.
        for bad in ("NaN", "Infinity", 1e308):
            self.assertEqual(self.call("/api/demos", {"id": a["id"], "end": bad})[0], 400, bad)
        self.assertEqual(self.call("/api/state")[0], 200)
        # Eine kaputte Content-Length bekommt eine Antwort statt eines Abbruchs.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/api/stop")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", "-5")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()
        self.assertEqual(self.call("/api/play", {"id": a["id"]}, ctype="text/plain")[0], 415)
        self.assertEqual(self.call("/api/folder", {"path": "/tmp/ramfs/smb"})[0], 400)
        with urlopen(f"http://127.0.0.1:{self.port}/") as r:
            self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
            self.assertIn(b"Eclipse Kino", r.read())

    def test_09_play_folder_recursive(self):
        self.call("/api/playall", {"folder": "Musik"})
        s = self.wait(lambda s: s["active"] and s["active"]["phase"] == "running", what="Musik-Ordner")
        self.assertEqual(s["active"]["count"], 2)
        # Eigene Dateien vor dem Unterordner, obwohl "Atmos/..." alphabetisch vor "Lied" liegt
        self.assertEqual(s["active"]["id"], "Musik/Lied.flac")
        self.stop()
        self.assertEqual(self.call("/api/playall", {"folder": "Gibt/Es/Nicht"})[0], 400)

    def test_08_browse_and_select_folder(self):
        def children(entry):
            query = urlencode({k: entry[k] for k in ("path", "via", "type")})
            code, body, _ = self.call("/api/browse?" + query)
            self.assertEqual(code, 200, body)
            return {item["name"]: item for item in body["entries"]}

        entry = {"path": "", "via": "list", "type": 0}
        for name in ("SMB", "/mnt/smb/192.168.1.88", "Cinema", "Demos", "Preview"):
            entry = children(entry)[name]
        self.assertEqual(entry["path"], FOLDER)
        code, body, _ = self.call("/api/folder", {"path": entry["path"]})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["folder"], FOLDER)

        special = children(entry)["100%2F + Grüße"]
        self.assertEqual(special["path"], FOLDER + "/100%2F + Grüße")
        self.assertIn("Details", children(special))

    def test_10_seek_paused_video_within_scene(self):
        self.addCleanup(self.stop)
        demo_id = "02_Zweite_Szene.mp4"
        self.assertEqual(self.call("/api/demos", {"id": demo_id, "start": 30, "end": 70})[0], 200)
        self.assertEqual(self.call("/api/play", {"id": demo_id})[0], 200)
        s = self.wait(lambda s: s.get("seek") and s["active"] and s["active"]["phase"] == "running")
        window = s["seek"]
        self.assertEqual((window["startMs"], window["endMs"]), (30_000, 70_000))
        token = window["token"]
        self.call("/api/pause", {})
        self.wait(lambda s: s["playing"] and s["playing"]["state"] == "paused")

        self.assertEqual(self.seek(token, positionMs=45_000), 45_000)
        # Schnelle Aufeinanderfolge vor dem nächsten Statuspoll.
        self.assertEqual(self.seek(token, offsetMs=10_000), 55_000)
        self.assertEqual(self.seek(token, offsetMs=10_000), 65_000)
        self.assertEqual(self.seek(token, offsetMs=-10_000), 55_000)
        s = self.wait(lambda s: s["playing"] and s["playing"]["position"] == 55_000)
        self.assertEqual(s["playing"]["state"], "paused")
        self.assertEqual(self.seek(token, positionMs=32_000), 32_000)
        self.assertEqual(self.seek(token, offsetMs=-10_000), 30_000)
        self.assertEqual(self.seek(token, positionMs=100_000), 70_000)
        time.sleep(1.1)   # auch nach dem Takt der Szenensteuerung muss die Pause bestehen
        s = self.state()
        self.assertEqual(s["playing"]["state"], "paused")
        self.assertEqual(s["playing"]["position"], 70_000)
        self.assertEqual(self.seek(token, offsetMs=-10_000), 60_000)
        self.assertEqual(self.seek(token, offsetMs=10_000), 70_000)
        self.assertEqual(self.call("/api/pause", {})[0], 200)
        self.wait(lambda s: s["playing"] is None and s["active"] is None, what="Szenenende")
        self.assertIsNone(self.state()["seek"])

    def test_11_seek_music_started_on_remote(self):
        self.addCleanup(self.stop)
        path = FOLDER + "/Musik/Lied.flac"
        self.remote_open(path)
        s = self.wait(lambda s: s.get("seek") and s["playing"]["kind"] == "music")
        self.assertIsNone(s["active"])
        self.assertEqual((s["seek"]["startMs"], s["seek"]["endMs"]), (0, 120_000))
        token = s["seek"]["token"]
        self.call("/api/pause", {})
        self.wait(lambda s: s["playing"] and s["playing"]["state"] == "paused")
        self.assertEqual(self.seek(token, positionMs=5_000), 5_000)
        self.assertEqual(self.seek(token, offsetMs=-10_000), 0)
        self.assertEqual(self.seek(token, positionMs=140_000), 120_000)
        self.assertIn({"path": "/ZidooMusicControl/seekTo", "query": {"time": "120000"}}, self.zcalls())

    def test_12_seek_rejects_restarted_or_replaced_title(self):
        self.addCleanup(self.stop)
        demo_id = "Musik/Atmos/Tief.flac"
        self.assertEqual(self.call("/api/play", {"id": demo_id})[0], 200)
        s = self.wait(lambda s: s.get("seek") and s["active"] and s["active"]["phase"] == "running")
        old_token = s["seek"]["token"]
        self.assertEqual(self.call("/api/play", {"id": demo_id})[0], 200)
        s = self.wait(lambda s: s.get("seek") and s["seek"]["token"] != old_token)
        token = s["seek"]["token"]
        before = len(self.zcalls())
        self.assertEqual(self.call("/api/seek", {"token": old_token, "positionMs": 40_000})[0], 409)
        for invalid in ({}, {"positionMs": 40_000, "offsetMs": 10_000}, {"positionMs": True}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.call("/api/seek", {"token": token, **invalid})[0], 400)
        # Fernbedienung übernimmt während einer Touch-Geste. Der Dateiname bleibt gleich.
        other = FOLDER + "/Anderer Ordner/Tief.flac"
        self.remote_open(other)
        self.assertEqual(self.call("/api/seek", {"token": token, "positionMs": 40_000})[0], 409)
        self.assertFalse(any(c["path"].endswith("/seekTo") for c in self.zcalls()[before:]))

    def test_13_seek_rejects_loading_video(self):
        self.addCleanup(self.stop)
        path = FOLDER + "/02_Zweite_Szene.mp4"
        self.remote_open(path)
        s = self.wait(lambda s: s.get("seek") and s["playing"]["path"] == path)
        self.call("/remote-loading", base=f"http://127.0.0.1:{self.zport}")
        before = len(self.zcalls())
        self.assertEqual(self.call("/api/seek", {"token": s["seek"]["token"], "offsetMs": 10_000})[0], 409)
        self.assertFalse(any(c["path"].endswith("/seekTo") for c in self.zcalls()[before:]))


    def test_14_tracks_keys_and_long_jumps(self):
        self.addCleanup(self.stop)
        path = FOLDER + "/02_Zweite_Szene.mp4"
        self.remote_open(path)
        s = self.wait(lambda s: s["playing"] and s["playing"].get("tracks") and s.get("seek"))
        playing = s["playing"]
        self.assertEqual((playing["audio"], playing["subtitle"]), (0, 1))
        self.assertEqual(playing["tracks"]["subtitle"][0], {"index": 0, "title": "Aus"})
        self.assertEqual([t["index"] for t in playing["tracks"]["audio"]], [0, 1])
        token = playing["token"]
        self.call("/api/pause", {})
        self.wait(lambda s: s["playing"] and s["playing"]["state"] == "paused")

        code, body, _ = self.call("/api/track", {"kind": "audio", "index": 1, "token": token})
        self.assertEqual((code, body), (200, {"kind": "audio", "index": 1}))
        self.assertEqual(self.call("/api/track", {"kind": "subtitle", "index": 0, "token": token})[0], 200)
        self.wait(lambda s: s["playing"]["audio"] == 1 and s["playing"]["subtitle"] == 0, what="Spurwechsel")
        before = len(self.zcalls())
        for invalid in ({"kind": "audio", "index": 7, "token": token}, {"kind": "video", "index": 0, "token": token},
                        {"kind": "audio", "index": True, "token": token}, {"kind": "audio", "index": 0}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.call("/api/track", invalid)[0], 400)
        self.assertEqual(self.call("/api/track", {"kind": "audio", "index": 0, "token": "alt"})[0], 409)
        self.assertFalse(any(c["path"].startswith("/ZidooVideoPlay/set") for c in self.zcalls()[before:]))

        self.assertEqual(self.call("/api/key", {"key": "ok"})[0], 200)
        self.assertEqual(self.call("/api/key", {"key": "rewind"})[0], 200)
        self.assertEqual(self.call("/api/key", {"key": "home"})[0], 400)
        keys = [c["query"]["key"] for c in self.zcalls()[before:] if c["path"].endswith("/sendkey")]
        self.assertEqual(keys, ["Key.Ok", "Key.MediaBackward"])

        seek = s["seek"]["token"]
        self.assertEqual(self.seek(seek, positionMs=10_000), 10_000)
        self.assertEqual(self.seek(seek, offsetMs=30_000), 40_000)
        self.assertEqual(self.seek(seek, offsetMs=300_000), 120_000)
        self.assertEqual(self.seek(seek, offsetMs=-15_000), 105_000)
        self.assertEqual(self.call("/api/seek", {"token": seek, "offsetMs": 0})[0], 400)
        self.assertEqual(self.call("/api/seek", {"token": seek, "offsetMs": 7 * 3600 * 1000})[0], 400)

    def test_15_resume_position_separate_from_scene(self):
        self.addCleanup(self.stop)
        demo_id = "02_Zweite_Szene.mp4"
        path = FOLDER + "/" + demo_id
        self.assertEqual(self.call("/api/demos", {"id": demo_id, "start": 10, "end": ""})[0], 200)
        before = len(self.zcalls())
        for bad in (-1, 1.5, True, "60000", 48 * 3600 * 1000 + 1):
            with self.subTest(resumeMs=bad):
                self.assertEqual(self.call("/api/play", {"id": demo_id, "resumeMs": bad})[0], 400)
        # Abgelehnt, bevor irgendetwas an den Zidoo ging.
        self.assertFalse(any(c["path"].endswith("/openFile") for c in self.zcalls()[before:]))

        self.assertEqual(self.call("/api/play", {"id": demo_id, "resumeMs": 60_000})[0], 200)
        s = self.wait(lambda s: s.get("seek") and s["active"] and s["active"]["phase"] == "running",
                      what="fortgesetzt")
        self.call("/api/pause", {"state": "paused"})
        self.assertEqual((s["active"]["resumeMs"], s["active"]["start"]), (60_000, 10))
        self.assertGreaterEqual(s["playing"]["position"], 57_000)
        # Die Szene bleibt die Spulgrenze; nur der erste Sprung geht zur Fortsetzposition.
        self.assertEqual((s["seek"]["startMs"], s["seek"]["endMs"]), (10_000, 120_000))
        seeks = [c["query"] for c in self.zcalls()[before:] if c["path"].endswith("/seekTo")]
        self.assertEqual(seeks, [{"positon": "60000"}])

        # Der Zidoo beginnt die Datei kurz nach dem Sprung von vorn: zurück zur Fortsetzposition.
        self.remote_open(path)
        self.wait(lambda s: s["playing"] and s["playing"]["position"] >= 57_000 and s["active"],
                  what="erneut fortgesetzt")
        self.call("/api/pause", {"state": "paused"})
        token = self.wait(lambda s: s.get("seek") and s["playing"]["state"] == "paused")["seek"]["token"]

        # Ein eigener Sprung zurück vor die Fortsetzposition bleibt stehen.
        n = len(self.zcalls())
        self.assertEqual(self.seek(token, positionMs=12_000), 12_000)
        time.sleep(1.6)
        s = self.state()
        self.assertEqual((s["playing"]["position"], s["active"]["phase"]), (12_000, "running"))
        seeks = [c["query"] for c in self.zcalls()[n:] if c["path"].endswith("/seekTo")]
        self.assertEqual(seeks, [{"positon": "12000"}])

    def test_16_resume_outside_scene_or_file(self):
        self.addCleanup(self.stop)
        scene = "01 Größter Film & Co %2F.mkv"
        self.assertEqual(self.call("/api/demos", {"id": scene, "start": 30, "end": 60})[0], 200)
        before = len(self.zcalls())
        code, body, _ = self.call("/api/play", {"id": scene, "resumeMs": 60_000})
        self.assertEqual(code, 400, body)
        self.assertFalse(any(c["path"].endswith("/openFile") for c in self.zcalls()[before:]))

        # Vor dem Szenenstart: ab der Startzeit, ohne Fortsetzposition.
        self.assertEqual(self.call("/api/play", {"id": scene, "resumeMs": 5_000})[0], 200)
        s = self.wait(lambda s: s["active"] and s["active"]["phase"] == "running", what="Szenenstart")
        self.assertIsNone(s["active"]["resumeMs"])
        seeks = [c["query"] for c in self.zcalls()[before:] if c["path"].endswith("/seekTo")]
        self.assertEqual(seeks, [{"positon": "30000"}])
        self.stop()

        # In den letzten zehn Sekunden der Datei: von vorn, mit Hinweis.
        notice = self.state()["notice"]["id"]
        n = len(self.zcalls())
        self.assertEqual(self.call("/api/play", {"id": "Musik/Lied.flac", "resumeMs": 115_000})[0], 200)
        s = self.wait(lambda s: s["notice"]["id"] != notice, what="Hinweis")
        self.assertIn("von vorn", s["notice"]["text"])
        self.assertFalse(any(c["path"].endswith("/seekTo") for c in self.zcalls()[n:]))


if __name__ == "__main__":
    unittest.main()

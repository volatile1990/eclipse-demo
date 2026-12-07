"""Ende-zu-Ende-Tests der Startzentrale: Bereiche, Pegelmessung, Storm-Presets und BEQ.

Läuft gegen einen simulierten Zidoo und eine simulierte StormAudio. Die Testfilme
erzeugt ffmpeg; ohne ffmpeg werden die Tests übersprungen.

python -m unittest discover -s tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARE = "/mnt/smb/192.168.1.88#Cinema"
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_film(path, gain_db):
    """60 s 5.1 mit Ton im Center (Dialog) und leisem Rauschen auf den anderen Kanälen."""
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=1000:duration=60:sample_rate=48000",
        "-f", "lavfi", "-i", "anoisesrc=d=60:c=pink:r=48000:a=0.02",
        "-filter_complex",
        f"[0]volume={gain_db}dB[c];[1]asplit=5[l][r][lfe][ls][rs];"
        "[l][r][c][lfe][ls][rs]join=inputs=6:channel_layout=5.1:"
        "map=0.0-FL|1.0-FR|2.0-FC|3.0-LFE|4.0-BL|5.0-BR[a]",
        "-map", "[a]", "-c:a", "flac", path], check=True)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg fehlt")
class KinoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        media = os.path.join(cls.tmp.name, "share")
        for folder in ("Movies", os.path.join("Demos", "Preview"), "Series"):
            os.makedirs(os.path.join(media, folder))
        make_film(os.path.join(media, "Movies", "Testfilm.mkv"), -20)
        make_film(os.path.join(media, "Movies", "Leiser Film.mkv"), -26)
        open(os.path.join(media, "Demos", "Preview", "Szene.mkv"), "wb").close()
        open(os.path.join(media, "Series", "Folge.mkv"), "wb").close()
        data = os.path.join(cls.tmp.name, "data")
        os.makedirs(data)
        # Stand vor dem Umbau: nur der Demo-Ordner, IDs relativ dazu.
        with open(os.path.join(data, "library.json"), "w", encoding="utf-8") as f:
            json.dump({"order": ["Szene.mkv"], "meta": {"Szene.mkv": {"title": "Alte Szene", "volume": -30}},
                       "zidooFolder": SHARE + "/Demos/Preview"}, f)
        cls.media, cls.data = media, data
        cls.zport, cls.port, cls.tport, cls.hport = free_port(), free_port(), free_port(), free_port()
        env = dict(os.environ, EDEMO_DATA=data, EDEMO_MEDIA=media, EDEMO_PORT=str(cls.port),
                   ZIDOO_HOST="127.0.0.1", ZIDOO_PORT=str(cls.zport), PYTHONIOENCODING="utf-8",
                   EDEMO_SECTIONS="Filme=Movies:film;Demos=Demos/Preview:demo", UNAS_SUBPATH="",
                   EDEMO_MIGRATE_PREFIX="Demos/Preview",
                   STORM_HOST="127.0.0.1", STORM_PORT=str(cls.tport), STORM_MAX_VOLUME="-12",
                   STORM_WEB_URL=f"http://127.0.0.1:{cls.hport}/", STORM_WEB_PASSWORD="geheim",
                   BEQ_CATALOGUE_URL=f"http://127.0.0.1:{cls.hport}/beq/",
                   BEQ_NAMES_URL=f"http://127.0.0.1:{cls.hport}/sparql", BEQ_MIN_MINUTES="0")
        cls.procs = [
            subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_zidoo.py"), str(cls.zport),
                              media, ""]),
            subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_storm.py"), str(cls.tport),
                              str(cls.hport)]),
            subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py")], env=env,
                             stdout=subprocess.DEVNULL),
        ]
        cls.wait(lambda s: s["zidoo"]["folder"] == SHARE, 30, "Medienordner")

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            p.terminate()
            p.wait()
        cls.tmp.cleanup()

    # ---------------------------------------------------------- Helfer
    @classmethod
    def call(cls, path, body=None, base=None):
        url = (base or f"http://127.0.0.1:{cls.port}") + path
        req = Request(url, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
        for _ in range(40):
            try:
                with urlopen(req, timeout=40) as r:
                    return r.status, json.loads(r.read())
            except HTTPError as e:
                return e.code, json.loads(e.read())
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
        raise AssertionError(f"Zeitüberschreitung: {what} | {json.dumps(cls.state(), ensure_ascii=False)[:2000]}")

    def demos(self):
        return {d["id"]: d for d in self.call("/api/demos")[1]}

    def storm_calls(self):
        return self.call("/calls", base=f"http://127.0.0.1:{self.hport}")[1]

    def stop(self):
        self.call("/api/stop", {})
        self.wait(lambda s: s["playing"] is None and s["active"] is None, what="Stopp")

    def remote_open(self, rel):
        self.call("/remote-open?" + urlencode({"path": SHARE + "/" + rel}), base=f"http://127.0.0.1:{self.zport}")

    def measured(self):
        return self.wait(lambda s: s["analysis"]["measured"] >= 2 and not s["analysis"]["current"], 120, "Messung")

    # ----------------------------------------------------------- Tests
    def test_01_sections_and_migration(self):
        demos = self.demos()
        self.assertEqual(set(demos), {"Movies/Testfilm.mkv", "Movies/Leiser Film.mkv", "Demos/Preview/Szene.mkv"})
        self.assertEqual((demos["Movies/Testfilm.mkv"]["folder"], demos["Movies/Testfilm.mkv"]["section"]),
                         ("Filme", "film"))
        scene = demos["Demos/Preview/Szene.mkv"]
        self.assertEqual((scene["folder"], scene["section"], scene["title"], scene["volume"]),
                         ("Demos", "demo", "Alte Szene", -30))
        with open(os.path.join(self.data, "library.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["layout"], 2)
        self.assertEqual(saved["zidooFolder"], SHARE)

    def test_02_loudness_suggestions(self):
        self.measured()
        demos = self.demos()
        loud, quiet = demos["Movies/Testfilm.mkv"], demos["Movies/Leiser Film.mkv"]
        self.assertEqual(loud["analysis"]["method"], "center")
        self.assertAlmostEqual(loud["analysis"]["lufs"] - quiet["analysis"]["lufs"], 6.0, delta=0.3)
        # Ohne eigene Lautstärke: Grundlautstärke −17 für den Median, ±3 dB für die beiden Filme.
        self.assertAlmostEqual(quiet["volumeSuggested"] - loud["volumeSuggested"], 6.0, delta=0.5)
        self.assertAlmostEqual((quiet["volumeSuggested"] + loud["volumeSuggested"]) / 2, -17.0, delta=0.5)
        # Eine eigene Lautstärke wird zum Bezug für die anderen Filme.
        self.assertEqual(self.call("/api/demos", {"id": loud["id"], "volume": -25})[0], 200)
        quiet = self.demos()["Movies/Leiser Film.mkv"]
        self.assertAlmostEqual(quiet["volumeSuggested"], -19.0, delta=0.5)
        self.assertEqual(self.state()["analysis"]["calibration"], 1)
        self.assertEqual(self.call("/api/demos", {"id": loud["id"]})[0], 200)

    def test_03_beq_search_and_assignment(self):
        self.wait(lambda s: s["beq"]["status"].startswith("2 Filme"), 30, "BEQ-Katalog")
        code, res = self.call("/api/beq/search?" + urlencode({"q": "testfilm 2020", "id": "Movies/Testfilm.mkv"}))
        self.assertEqual(code, 200, res)
        self.assertEqual(res["results"][0]["digest"], "d-testfilm")
        self.assertNotIn("d-tv", [r["digest"] for r in res["results"]])   # Serien bleiben draußen
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "gibt-es-nicht"})[0], 400)
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "d-testfilm"})[0], 200)
        film = self.demos()["Movies/Testfilm.mkv"]
        self.assertEqual(film["beq"]["title"], "Testfilm")

    def beq_bands_in(self, eqs, profile):
        for ch in (4, 5):
            bands = eqs[f"{profile}/{ch}"]
            self.assertEqual([(b["type"], b["frequency"], b["gain"], b["q"]) for b in bands[:2]],
                             [(21, 22, 1010, 0.9), (23, 60, 945, 1.0)])
            self.assertTrue(all(b["type"] == 0 for b in bands[2:]))

    def wait_copies(self, before, count):
        end = time.time() + 10
        while time.time() < end:
            copies = [c for c in self.storm_calls()["calls"][before:] if c.get("web") == "copy"]
            if len(copies) >= count:
                return copies
            time.sleep(0.1)
        self.fail(f"nur {len(copies)} von {count} Kopien")

    def test_04_start_loads_beq_then_switches_back(self):
        self.addCleanup(self.stop)
        self.measured()
        self.wait(lambda s: s["beq"]["status"].startswith("2 Filme"), 30, "BEQ-Katalog")
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "d-testfilm"})[0], 200)
        before = len(self.storm_calls()["calls"])
        self.assertEqual(self.call("/api/play", {"id": "Movies/Testfilm.mkv"})[0], 200)
        calls = self.storm_calls()["calls"][before:]
        # Vor dem Start: nur das BEQ-Profil des gewählten Presets („BEQ“ zu „Pure“), dann Preset und Lautstärke.
        steps = [(c["web"], c["profile"], c["channel"]) if "web" in c else c["tcp"] for c in calls
                 if "web" in c or c.get("tcp", "").startswith(("ssp.preset.[", "ssp.vol.["))]
        self.assertEqual(steps[:3], [("copy", 594, 4), ("copy", 594, 5), "ssp.preset.[2]"], steps)
        self.assertTrue(steps[3].startswith("ssp.vol.["), steps)
        # Die übrigen BEQ-Profile folgen im Hintergrund, während der Film startet.
        copies = self.wait_copies(before, 4)
        self.assertEqual(sorted((c["profile"], c["channel"]) for c in copies), [(591, 4), (591, 5), (594, 4), (594, 5)])
        calls = self.storm_calls()["calls"][before:]
        self.assertFalse([c for c in calls if c.get("web") == "switch"], "fremde EQ-Seite geöffnet")
        self.assertFalse([c for c in calls if c.get("active")], "in ein aktives Profil kopiert")
        storm_now = self.storm_calls()
        for pid in (594, 591):
            self.beq_bands_in(storm_now["eqs"], pid)
        self.assertTrue(all(b["type"] == 0 for k, v in storm_now["eqs"].items()
                            if k.split("/")[0] not in ("594", "591") for b in v))
        self.assertLessEqual(storm_now["state"]["vol"], -12)
        self.assertEqual(storm_now["state"]["preset"], 2)
        self.wait(lambda s: s["active"] and s["active"]["phase"] == "running", what="Film läuft")
        self.assertEqual(self.state()["settings"]["beqPreset"], "Preset 4")

        # Ein Film ohne BEQ schaltet zurück auf das Preset ohne BEQ desselben Pegels.
        before = len(self.storm_calls()["calls"])
        self.assertEqual(self.call("/api/play", {"id": "Movies/Leiser Film.mkv"})[0], 200)
        calls = self.storm_calls()["calls"][before:]
        self.assertFalse(any(c.get("web") in ("copy", "switch") for c in calls))
        self.assertEqual(self.storm_calls()["state"]["preset"], 1)

    def test_04b_beq_follows_lfe_level(self):
        hp = f"http://127.0.0.1:{self.hport}"
        self.addCleanup(self.call, "/set-preset?id=1", None, hp)
        self.addCleanup(self.stop)
        self.wait(lambda s: s["beq"]["status"].startswith("2 Filme"), 30, "BEQ-Katalog")
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "d-testfilm"})[0], 200)
        self.call("/set-preset?id=4&stale=1", base=hp)          # von Hand: LFE +5; TCP meldet ein altes Preset
        before = len(self.storm_calls()["calls"])
        self.assertEqual(self.call("/api/play", {"id": "Movies/Testfilm.mkv"})[0], 200)
        steps = [(c["web"], c["profile"]) if "web" in c else c["tcp"] for c in self.storm_calls()["calls"][before:]
                 if "web" in c or c.get("tcp", "").startswith("ssp.preset.[")]
        self.assertEqual(steps[:3], [("copy", 591), ("copy", 591), "ssp.preset.[5]"], steps)   # BEQ +5
        self.wait_copies(before, 4)
        self.assertEqual(self.storm_calls()["state"]["preset"], 5)

        # Nächster Film mit BEQ, während „BEQ +5“ aktiv ist: kurz auf LFE +5, schreiben, zurück.
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Leiser Film.mkv", "beq": "d-tf2"})[0], 200)
        self.addCleanup(self.call, "/api/demos", {"id": "Movies/Leiser Film.mkv", "beq": "auto"})
        before = len(self.storm_calls()["calls"])
        self.assertEqual(self.call("/api/play", {"id": "Movies/Leiser Film.mkv"})[0], 200)
        steps = [(c["web"], c["profile"]) if "web" in c else c["tcp"] for c in self.storm_calls()["calls"][before:]
                 if "web" in c or c.get("tcp", "").startswith("ssp.preset.[")]
        self.assertEqual(steps[:4], ["ssp.preset.[4]", ("copy", 591), ("copy", 591), "ssp.preset.[5]"], steps)
        copies = self.wait_copies(before, 4)
        self.assertEqual(sorted({c["profile"] for c in copies}), [591, 594])
        calls = self.storm_calls()["calls"][before:]
        self.assertFalse([c for c in calls if c.get("web") == "switch" or c.get("active")], calls)
        self.assertEqual(self.storm_calls()["eqs"]["594/4"][0]["frequency"], 18)    # Filter von „Testfilm 2“

        # Ohne BEQ zurück auf LFE +5, nicht auf Pure.
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Leiser Film.mkv", "beq": "auto"})[0], 200)
        self.assertEqual(self.call("/api/play", {"id": "Movies/Leiser Film.mkv"})[0], 200)
        self.assertEqual(self.storm_calls()["state"]["preset"], 4)

    def test_05_remote_start_applies_settings(self):
        self.addCleanup(self.stop)
        self.wait(lambda s: s["beq"]["status"].startswith("2 Filme"), 30, "BEQ-Katalog")
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "d-testfilm"})[0], 200)
        self.stop()
        before = len(self.storm_calls()["calls"])
        self.remote_open("Movies/Testfilm.mkv")
        end = time.time() + 15
        while time.time() < end and not any("web" in c for c in self.storm_calls()["calls"][before:]):
            time.sleep(0.3)
        self.assertTrue(any("web" in c for c in self.storm_calls()["calls"][before:]), "kein BEQ geschrieben")
        self.wait(lambda s: s["storm"]["last"] and s["storm"]["last"]["beq"] == "Testfilm", 10, "Storm gesetzt")
        self.assertEqual(self.storm_calls()["state"]["preset"], 2)
        # Unbekannter Titel (Serie) über die Fernbedienung: zurück vom BEQ-Preset.
        self.remote_open("Series/Folge.mkv")
        end = time.time() + 15
        while time.time() < end and self.storm_calls()["state"]["preset"] != 1:
            time.sleep(0.3)
        self.assertEqual(self.storm_calls()["state"]["preset"], 1)
        # Derselbe Titel läuft weiter: nichts wird erneut gesetzt.
        def changes():
            return [c for c in self.storm_calls()["calls"]
                    if "web" in c or c.get("tcp", "").startswith(("ssp.preset.[", "ssp.vol.["))]
        count = len(changes())
        time.sleep(4)
        self.assertEqual(len(changes()), count)

    def test_06_settings_validation_and_presets(self):
        s = self.state()
        names = ["Pure", "Preset 4", "Musik", "LFE +5", "Preset 1"]
        self.assertEqual([p["name"] for p in s["storm"]["presets"]] or names, names)
        self.assertEqual(self.call("/api/storm/refresh", {})[0], 200)
        s = self.state()
        self.assertEqual([p["name"] for p in s["storm"]["presets"]], names)
        beq = s["storm"]["beq"]["profiles"]
        self.assertEqual((beq["BEQ"]["preset"], beq["BEQ +5"]["preset"]), ("Preset 4", "Preset 1"))
        self.assertIn("kein Profil „BEQ +10“", beq["BEQ +10"]["error"])        # fehlt in der Storm: nur gemeldet
        self.assertEqual((s["settings"]["beqPreset"], s["settings"]["beqPresetFor"]["lfe +5"]), ("Preset 4", "Preset 1"))
        self.assertEqual(self.call("/api/settings", {"basePreset": "Preset 4"})[0], 400)     # ein BEQ-Preset
        self.assertEqual(self.call("/api/settings", {"baseVolume": 3})[0], 400)
        self.assertEqual(self.call("/api/settings", {"beqProfiles": "Pure BEQ"})[0], 400)
        self.assertEqual(self.call("/api/settings", {"beqProfiles": "Preset 1 = BEQ"})[0], 400)
        self.assertEqual(self.call("/api/settings", {"beqProfiles": "Pure = BEQ\npure = BEQ +5"})[0], 400)
        self.assertEqual(self.call("/api/settings", {"beqProfiles": "Pure = BEQ\n\n LFE +5 = BEQ +5 "})[0], 200)
        self.assertEqual(self.state()["settings"]["beqProfiles"], {"Pure": "BEQ", "LFE +5": "BEQ +5"})
        self.assertEqual(self.call("/api/settings", {"basePreset": "Pure"})[0], 200)
        self.assertEqual(self.state()["settings"]["basePreset"], "Pure")

    def test_08_beq_safety_checks(self):
        self.addCleanup(self.stop)
        hp = f"http://127.0.0.1:{self.hport}"
        self.wait(lambda s: s["beq"]["status"].startswith("2 Filme"), 30, "BEQ-Katalog")
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "d-testfilm"})[0], 200)

        def start_expect_refusal(text):
            self.assertEqual(self.call("/api/play", {"id": "Movies/Leiser Film.mkv"})[0], 200)   # weg vom BEQ
            before = len(self.storm_calls()["calls"])
            self.assertEqual(self.call("/api/play", {"id": "Movies/Testfilm.mkv"})[0], 200)
            calls = self.storm_calls()["calls"][before:]
            self.assertFalse(any(c.get("web") in ("copy", "switch") for c in calls), calls)   # nichts geschrieben
            self.assertNotEqual(self.storm_calls()["state"]["preset"], 2)           # BEQ-Preset nicht gewählt
            self.assertIn(text, self.state()["notice"]["text"])

        # Ein zweites Preset benutzt das BEQ-Profil: nichts schreiben.
        self.call("/share-profile?on=1", base=hp)
        try:
            start_expect_refusal("gehört nicht genau einem Preset")
        finally:
            self.call("/share-profile?on=0", base=hp)

    def test_09_beq_automatic(self):
        self.addCleanup(self.stop)
        s = self.wait(lambda s: (s["beq"]["auto"] or {}).get("checked") == 2 and not s["beq"]["auto"]["running"],
                      60, "automatische BEQ-Zuordnung")
        self.assertIn("deutsche Titel für 1 von 2 Filmen", s["beq"]["names"])
        asked = [c["wikidata"] for c in self.storm_calls()["calls"] if "wikidata" in c]
        self.assertEqual(sorted(sum(asked, [])), ["1", "2"])        # nur TMDB-Nummern, keine Dateinamen
        self.assertEqual(self.call("/api/demos", {"id": "Movies/Testfilm.mkv", "beq": "auto"})[0], 200)
        demos = self.demos()
        film, quiet = demos["Movies/Testfilm.mkv"], demos["Movies/Leiser Film.mkv"]
        self.assertEqual((film["beq"]["digest"], film["beqManual"], film["beqAuto"]["digest"]),
                         ("d-testfilm", False, "d-testfilm"))
        self.assertIsNone(quiet["beq"])
        self.assertIn("kein passender Film", quiet["beqAuto"]["reason"])
        # „Kein BEQ“ von Hand gilt vor der Automatik, „Automatisch“ hebt es wieder auf.
        self.assertEqual(self.call("/api/demos", {"id": film["id"], "beq": "none"})[0], 200)
        self.assertEqual((self.demos()[film["id"]]["beq"], self.demos()[film["id"]]["beqManual"]), ("none", True))
        self.assertEqual(self.call("/api/demos", {"id": film["id"], "beq": "auto"})[0], 200)
        self.assertEqual(self.demos()[film["id"]]["beq"]["digest"], "d-testfilm")
        # Start mit automatisch zugeordnetem BEQ: Filter in die Storm, dann BEQ-Preset.
        self.assertEqual(self.call("/api/play", {"id": "Movies/Leiser Film.mkv"})[0], 200)
        self.assertEqual(self.call("/api/play", {"id": film["id"]})[0], 200)
        self.wait(lambda s: s["storm"]["last"] and s["storm"]["last"]["beq"] == "Testfilm"
                  and s["storm"]["last"]["title"] == film["title"], 20, "BEQ automatisch geladen")
        self.assertEqual(self.storm_calls()["state"]["preset"], 2)

    def test_10_personal_offset_and_max_volume(self):
        self.addCleanup(self.stop)
        self.addCleanup(self.call, "/api/settings", {"volumeOffset": 0, "maxVolume": -15})
        self.measured()
        before = self.demos()
        self.assertEqual(self.call("/api/settings", {"volumeOffset": -5})[0], 200)
        demos = self.demos()
        for name in ("Movies/Testfilm.mkv", "Movies/Leiser Film.mkv"):
            # Der Vorschlag selbst bleibt, beim Start kommt der Ausgleich dazu.
            self.assertEqual(demos[name]["volumeSuggested"], before[name]["volumeSuggested"])
            self.assertEqual(demos[name]["volumeEffective"], min(demos[name]["volumeSuggested"] - 5, -15))
        # Eigene Lautstärken bekommen den Ausgleich genauso (−30 aus der alten Bibliothek).
        self.assertEqual(demos["Demos/Preview/Szene.mkv"]["volumeEffective"], -35)
        # Höchste Lautstärke: einstellbar, aber nie über der Grenze des Servers (hier −12).
        self.assertEqual(self.call("/api/settings", {"maxVolume": -10})[0], 400)
        self.assertEqual(self.call("/api/settings", {"volumeOffset": 20})[0], 400)
        self.assertEqual(self.call("/api/settings", {"maxVolume": -21})[0], 200)
        quiet = self.demos()["Movies/Leiser Film.mkv"]
        self.assertEqual(quiet["volumeEffective"], -21)
        self.assertEqual(self.call("/api/play", {"id": quiet["id"]})[0], 200)
        self.assertEqual(self.storm_calls()["state"]["vol"], -21)

    def test_07_play_all_only_demos(self):
        self.addCleanup(self.stop)
        self.assertEqual(self.call("/api/playall", {"folder": "Filme"})[0], 400)
        code, body = self.call("/api/playall", {})
        self.assertEqual(code, 200, body)
        s = self.wait(lambda s: s["active"] is not None, what="Demo")
        self.assertEqual((s["active"]["id"], s["active"]["count"]), ("Demos/Preview/Szene.mkv", 1))


    def test_11_volume_steps_and_mute(self):
        self.addCleanup(self.stop)
        self.addCleanup(self.call, "/api/settings", {"volumeOffset": 0, "maxVolume": -15})
        self.assertEqual(self.call("/api/settings", {"volumeOffset": 0, "maxVolume": -29})[0], 200)
        self.assertEqual(self.call("/api/play", {"id": "Demos/Preview/Szene.mkv"})[0], 200)
        self.assertEqual(self.storm_calls()["state"]["vol"], -30)
        self.assertEqual(self.call("/api/volume"), (200, {"volume": -30.0, "muted": False, "max": -29.0}))
        self.assertEqual(self.call("/api/volume", {"step": 1})[1]["volume"], -29.0)
        # Nie über die höchste Lautstärke; leiser geht immer.
        self.assertEqual(self.call("/api/volume", {"step": 1})[1]["volume"], -29.0)
        self.assertEqual(self.call("/api/volume", {"step": -1})[1]["volume"], -30.0)
        self.assertEqual(self.call("/api/volume", {"mute": True})[1], {"volume": -30.0, "muted": True, "max": -29.0})
        self.assertTrue(self.storm_calls()["state"]["mute"])
        self.assertEqual(self.call("/api/volume", {"mute": False})[1]["muted"], False)
        for invalid in ({}, {"step": 2}, {"step": True}, {"mute": 1}, {"step": 1, "mute": True}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.call("/api/volume", invalid)[0], 400)
        self.assertEqual(self.storm_calls()["state"]["vol"], -30)


if __name__ == "__main__":
    unittest.main()

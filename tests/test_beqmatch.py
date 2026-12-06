"""Regeln der automatischen BEQ-Zuordnung (ohne Server, ohne Netz)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
import beq  # noqa: E402
import beqmatch  # noqa: E402


def entry(digest, title, year, runtime, audio=("Atmos",), edition="", warning="", updated=0, gain=5.0):
    return {"digest": digest, "title": title, "alt": "", "year": year, "runtime": str(runtime),
            "audioTypes": list(audio), "edition": edition, "note": "", "warning": warning, "updated": updated,
            "filters": [{"type": "LowShelf", "freq": 20, "gain": gain, "q": 0.7}]}


FILMS = {
    "1": [entry("d-iron", "Iron Man", "2008", 126, ("DTS-HD MA 5.1",))],
    "2": [entry("d-iron2", "Iron Man 2", "2010", 124, ("DTS-HD MA 5.1",))],
    "3": [entry("d-hp4", "Harry Potter and the Goblet of Fire", "2005", 157, ("DTS:X",)),
          entry("d-hp4b", "Harry Potter and the Goblet of Fire", "2005", 157, ("DTS-HD MA 5.1",))],
    "4": [entry("d-dune84", "Dune", "1984", 137, ("DTS-HD MA 5.1",))],
    "5": [entry("d-dune21", "Dune", "2021", 155)],
    "6": [entry("d-ww", "Wonder Woman", "2017", 141)],
    "7": [entry("d-ww84", "Wonder Woman 1984", "2020", 151)],
    "8": [entry("d-tdk", "The Dark Knight", "2008", 152, ("DTS-HD MA 5.1",))],
    "9": [entry("d-tdkr", "Batman: The Dark Knight Returns", "2012", 148)],
    "10": [entry("d-pirates5", "Pirates of the Caribbean: Dead Men Tell No Tales", "2017", 129)],
    "11": [entry("d-big", "Loud Film", "2019", 120, gain=25.0)],
    "13": [entry("d-gh", "Gretel & Hansel", "2020", 87)],
    "14": [entry("d-antman", "Ant-Man", "2015", 117)],
    "15": [entry("d-tdkr2", "Batman: The Dark Knight Returns, Part 2", "2013", 76)],
    "12": [entry("d-lotr", "The Lord of the Rings: The Two Towers", "2002", 179, ("DTS-HD MA 6.1",)),
           entry("d-lotr-ext", "The Lord of the Rings: The Two Towers", "2002", 179, ("DTS-HD MA 6.1",),
                 edition="Extended")],
}
GERMAN = {"3": ["Harry Potter und der Feuerkelch"],
          "10": ["Pirates of the Caribbean: Salazars Rache", "Fluch der Karibik 5"],
          "12": ["Der Herr der Ringe: Die zwei Türme"]}
NAMES = {t: beqmatch.title_names([e["title"] for e in es] + GERMAN.get(t, [])) for t, es in FILMS.items()}
FAMILIES = beqmatch.families(FILMS, NAMES)


def valid(e):
    return all(abs(f["gain"]) <= 18 for f in e["filters"])


def run(name, minutes, tracks=None, container=""):
    tracks = tracks or [{"codec": "truehd", "profile": "Dolby TrueHD + Dolby Atmos", "channels": 8, "default": True}]
    return beqmatch.match({"id": "Movies/" + name, "duration": minutes * 60, "tracks": tracks,
                           "containerTitle": container}, FILMS, NAMES, beq.audio_hint, valid, FAMILIES)


DTS_MA = [{"codec": "dts", "profile": "DTS-HD MA", "channels": 6, "default": True}]


class MatchTest(unittest.TestCase):
    def test_sequel_number_must_match(self):
        self.assertEqual(run("Iron Man.mkv", 126, DTS_MA)["digest"], "d-iron")
        self.assertEqual(run("Iron Man 2.mkv", 124, DTS_MA)["digest"], "d-iron2")

    def test_german_title_and_track(self):
        r = run("Harry Potter und der Feuerkelch.mkv", 157, DTS_MA)
        self.assertEqual(r["digest"], "d-hp4b")               # Eintrag für die DTS-HD-MA-Spur
        self.assertIn("Tonspur passt", r["reason"])

    def test_runtime_separates_remakes(self):
        self.assertEqual(run("Dune.mkv", 155)["digest"], "d-dune21")
        self.assertEqual(run("Dune.mkv", 137, DTS_MA)["digest"], "d-dune84")

    def test_year_in_name(self):
        self.assertEqual(run("Wonder Woman 2017.mkv", 141)["digest"], "d-ww")
        self.assertEqual(run("Wonder Woman 1984.mkv", 151)["digest"], "d-ww84")
        self.assertEqual(run("Dune.2021.German.Atmos.DL.2160p.UHD.BluRay.Remux-GRP.mkv", 155)["digest"], "d-dune21")

    def test_prefix_and_subtitle(self):
        self.assertEqual(run("Batman The Dark Knight.mkv", 152, DTS_MA)["digest"], "d-tdk")
        self.assertEqual(run("Fluch der Karibik Salazars Rache.mkv", 129)["digest"], "d-pirates5")

    def test_extended_cut_prefers_extended_entry(self):
        self.assertEqual(run("Der Herr der Ringe die zwei Türme.mkv", 235)["digest"], "d-lotr-ext")
        self.assertEqual(run("Der Herr der Ringe die zwei Türme.mkv", 179)["digest"], "d-lotr")

    def test_no_near_misses(self):
        # Andere Reihenfolge, überzählige Wörter, nur ein falscher Containertitel: kein Treffer.
        self.assertIsNone(run("Hänsel und Gretel Hexenjäger.mkv", 88)["digest"])
        self.assertIsNone(run("Ant man and the Wasp.mkv", 118)["digest"])
        self.assertIsNone(run("Unbekannt.mkv", 117, container="Ant-Man")["digest"])
        self.assertIsNone(run("Fluch der Karibik 6.mkv", 129)["digest"])
        self.assertIsNone(run("Dune.mkv", 175)["digest"])                  # passt zu keiner Laufzeit

    def test_refusals(self):
        self.assertIn("Clip", run("Dolby Atmos Trailer.mp4", 2)["reason"])
        self.assertIsNone(run("Unbekannter Heimfilm.mkv", 90)["digest"])
        r = run("Harry Potter und der Feuerkelch.mkv", 45)
        self.assertIsNone(r["digest"])
        self.assertIn("Laufzeit", r["reason"])
        self.assertIn("±18 dB", run("Loud Film.mkv", 120)["reason"])


if __name__ == "__main__":
    unittest.main()

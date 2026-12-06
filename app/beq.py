"""BEQ-Katalog (beqcatalogue, github.com/3ll3d00d/beqcatalogue): laden, verkleinern, durchsuchen.

Der vollständige Katalog ist rund 40 MB groß. Gespeichert und im Speicher gehalten
werden nur Filme mit den Feldern, die die Startzentrale braucht.

Für die automatische Zuordnung deutscher Dateinamen holt die Startzentrale die
deutschen Titel der Katalogfilme aus Wikidata, abgefragt nur über die
TMDB-Nummern des Katalogs (`beq-names.json`).
"""
import difflib
import json
import os
import re
import time
import unicodedata
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import beqmatch

KEEP_TYPES = {"film"}


def _norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    words = [w for w in text.split() if w not in ("the", "a", "an", "der", "die", "das")]
    return " ".join(words)


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def compact(entry):
    return {
        "digest": entry.get("digest") or "",
        "title": entry.get("title") or "",
        "alt": entry.get("altTitle") or "",
        "year": str(entry.get("year") or ""),
        "audioTypes": list(entry.get("audioTypes") or []),
        "author": entry.get("author") or "",
        "edition": entry.get("edition") or "",
        "note": entry.get("note") or "",
        "warning": entry.get("warning") or "",
        "mv": _float(entry.get("mv")),
        "tmdb": str(entry.get("theMovieDB") or ""),
        "runtime": str(entry.get("runtime") or ""),
        "collection": str((entry.get("collection") or {}).get("id") or "")
        if isinstance(entry.get("collection"), dict) else str(entry.get("collection") or ""),
        "updated": int(_float(entry.get("updated_at"))),
        "url": entry.get("catalogue_url") or "",
        "filters": [{"type": f.get("type"), "freq": f.get("freq"), "gain": f.get("gain"), "q": f.get("q")}
                    for f in entry.get("filters") or []],
    }


def iter_array(text):
    """Geht ein großes JSON-Array Element für Element durch, ohne alles auf einmal zu bauen."""
    decoder = json.JSONDecoder()
    i = text.index("[") + 1
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n,":
            i += 1
        if i >= n or text[i] == "]":
            return
        item, i = decoder.raw_decode(text, i)
        yield item


class Catalogue:
    def __init__(self, data_dir, base_url, names_url=""):
        self.path = os.path.join(data_dir, "beq.json")
        self.names_path = os.path.join(data_dir, "beq-names.json")
        self.base_url = base_url.rstrip("/") + "/"
        self.names_url = names_url
        self.entries = []
        self.by_digest = {}
        self.films = {}            # TMDB-Nummer -> Katalogeinträge
        self.names = {}            # TMDB-Nummer -> Vergleichsformen der Titel (englisch, deutsch)
        self.wikidata = {}         # TMDB-Nummer -> deutsche Titel und Aliasse aus Wikidata
        self.version = ""
        self.loaded_at = 0.0
        self.status = "noch nicht geladen"
        self.names_status = ""
        try:
            with open(self.names_path, "r", encoding="utf-8") as f:
                self.wikidata = json.load(f).get("names") or {}
        except (FileNotFoundError, ValueError):
            pass
        self._load_local()

    def _load_local(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError):
            return
        entries = data.get("entries") or []
        version = data.get("version") or ""
        if entries and "collection" not in entries[0]:
            version = ""           # älteres Format ohne Laufzeit: beim nächsten Abgleich neu laden
        self._use(entries, version, data.get("loadedAt") or 0)

    def _use(self, entries, version, loaded_at):
        films = {}
        for e in entries:
            e["_n"] = _norm(e["title"])
            e["_a"] = _norm(e["alt"])
            if e.get("tmdb"):
                films.setdefault(e["tmdb"], []).append(e)
        self.entries = entries
        self.by_digest = {e["digest"]: e for e in entries if e["digest"]}
        self.films = films
        self._build_names()
        self.version = version
        self.loaded_at = loaded_at
        self.status = f"{len(entries)} Filme"

    def _build_names(self):
        self.names = {t: beqmatch.title_names([x for e in es for x in (e["title"], e["alt"]) if x]
                                              + list(self.wikidata.get(t) or []))
                      for t, es in self.films.items()}
        self.families = beqmatch.families(self.films, self.names)

    @staticmethod
    def _sparql(req, attempts=4):
        """Eine Wikidata-Abfrage; bei Drosselung (429/503) warten, wie lange der Dienst verlangt."""
        for i in range(attempts):
            try:
                with urlopen(req, timeout=120) as r:
                    return json.load(r)["results"]["bindings"]
            except HTTPError as e:
                if e.code not in (429, 503) or i == attempts - 1:
                    raise
                try:
                    wait = float(e.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                time.sleep(min(300.0, max(wait, 30.0 * (i + 1))))

    @property
    def names_stamp(self):
        """Ändert sich, wenn neue deutsche Titel dazukommen (dann wird neu zugeordnet)."""
        return sum(1 for t in self.films if self.wikidata.get(t))

    def refresh_names(self, batch=200, pause=5.0):
        """Holt deutsche Titel für Katalogfilme, die noch keine Antwort von Wikidata haben."""
        if not self.names_url:
            return False
        missing = sorted(t for t in self.films if t not in self.wikidata)
        if not missing:
            return False
        try:
            for i in range(0, len(missing), batch):
                chunk = missing[i:i + batch]
                found = {t: set() for t in chunk}
                query = ('SELECT ?tmdb ?l ?a WHERE { VALUES ?tmdb { %s } ?item wdt:P4947 ?tmdb . '
                         'OPTIONAL { ?item rdfs:label ?l FILTER(lang(?l) IN ("de","mul")) } '
                         'OPTIONAL { ?item skos:altLabel ?a FILTER(lang(?a)="de") } }'
                         % " ".join(json.dumps(t) for t in chunk))
                req = Request(self.names_url, data=urlencode({"query": query}).encode(),
                              headers={"Accept": "application/sparql-results+json",
                                       "User-Agent": "eclipse-kino/1.0"})
                rows = self._sparql(req)
                for b in rows:
                    t = b["tmdb"]["value"]
                    for k in ("l", "a"):
                        if k in b:
                            found.setdefault(t, set()).add(b[k]["value"])
                for t, titles in found.items():
                    self.wikidata[t] = sorted(titles)       # leer = bei Wikidata nichts gefunden
                time.sleep(pause)
        finally:
            self.names_status = f"deutsche Titel für {self.names_stamp} von {len(self.films)} Filmen"
            tmp = self.names_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"names": self.wikidata}, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.names_path)
            self._build_names()
        return True

    def _get(self, name, timeout):
        req = Request(self.base_url + name, headers={"User-Agent": "eclipse-kino"})
        with urlopen(req, timeout=timeout) as r:
            return r.read()

    def refresh(self, force=False):
        """Lädt den Katalog neu, wenn es eine neue Version gibt. Gibt True zurück, wenn neu geladen."""
        try:
            version = self._get("version.txt", 20).decode("utf-8", "replace").strip()
        except OSError as e:
            self.status = f"Katalog nicht erreichbar ({e})"
            if not self.entries:
                raise
            return False
        if version and version == self.version and not force:
            self.status = f"{len(self.entries)} Filme"
            return False
        self.status = "wird geladen …"
        text = self._get("database.json", 180).decode("utf-8")
        entries = [compact(e) for e in iter_array(text)
                   if (e.get("content_type") or "film") in KEEP_TYPES and e.get("filters")]
        del text
        now = time.time()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": version, "loadedAt": now, "entries": entries}, f, ensure_ascii=False,
                      separators=(",", ":"))
        os.replace(tmp, self.path)
        self._use(entries, version, now)
        return True

    def get(self, digest):
        return self.by_digest.get(digest)

    def search(self, query, audio_hint="", limit=12):
        q = _norm(query)
        if not q:
            return []
        q_words = set(q.split())
        year = None
        m = re.search(r"\b(19|20)\d\d\b", query or "")
        if m:
            year = m.group(0)
            q = _norm(re.sub(r"\b(19|20)\d\d\b", " ", query))
            q_words = set(q.split())
        scored = []
        for e in self.entries:
            best = 0.0
            for name in (e["_n"], e["_a"]):
                if not name:
                    continue
                if name == q:
                    score = 1.0
                else:
                    words = set(name.split())
                    overlap = len(q_words & words) / max(1, len(q_words | words))
                    if not overlap and q not in name:
                        continue
                    score = max(overlap, difflib.SequenceMatcher(None, q, name).ratio() * 0.95)
                    if q in name or name in q:
                        score = max(score, 0.8)
                best = max(best, score)
            if best < 0.45:
                continue
            if year and e["year"] == year:
                best += 0.3
            if audio_hint and audio_hint in e["audioTypes"]:
                best += 0.15
            scored.append((best, e))
        scored.sort(key=lambda se: (-se[0], se[1]["title"].lower(), -int(se[1]["year"] or 0), se[1]["author"]))
        return [public(e, audio_hint, round(s, 2)) for s, e in scored[:limit]]


def public(entry, audio_hint="", score=None):
    out = {k: entry[k] for k in ("digest", "title", "year", "audioTypes", "author", "edition",
                                 "note", "warning", "mv", "url")}
    out["filters"] = len(entry["filters"])
    out["audioMatch"] = bool(audio_hint and audio_hint in entry["audioTypes"])
    if score is not None:
        out["score"] = score
    return out


def audio_hint(track):
    """Übersetzt eine Tonspur (aus ffprobe) in die Bezeichnung des BEQ-Katalogs."""
    if not track:
        return ""
    codec = (track.get("codec") or "").lower()
    profile = (track.get("profile") or "").lower()
    ch = int(track.get("channels") or 0)
    layout = {8: "7.1", 7: "6.1", 6: "5.1", 2: "2.0"}.get(ch, "")
    if codec == "truehd":
        return "Atmos" if "atmos" in profile else f"TrueHD {layout}".strip()
    if codec == "eac3":
        return "DD+ Atmos" if "atmos" in profile or "joc" in profile else f"DD+ {layout}".strip()
    if codec == "ac3":
        return f"DD {layout}".strip()
    if codec == "dts":
        if "dts:x" in profile or "dtsx" in profile:
            return "DTS:X"
        if "ma" in profile:
            return f"DTS-HD MA {layout}".strip()
        if "hra" in profile or "hi res" in profile:
            return f"DTS-HD HR {layout}".strip()
        return f"DTS {layout}".strip()
    if codec.startswith("pcm"):
        return f"LPCM {layout}".strip()
    if codec == "aac":
        return f"AAC {layout}".strip()
    return ""

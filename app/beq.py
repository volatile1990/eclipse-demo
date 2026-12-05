"""BEQ-Katalog (beqcatalogue, github.com/3ll3d00d/beqcatalogue): laden, verkleinern, durchsuchen.

Der vollständige Katalog ist rund 40 MB groß. Gespeichert und im Speicher gehalten
werden nur Filme mit den Feldern, die die Startzentrale braucht.
"""
import difflib
import json
import os
import re
import time
import unicodedata
from urllib.request import Request, urlopen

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
    def __init__(self, data_dir, base_url):
        self.path = os.path.join(data_dir, "beq.json")
        self.base_url = base_url.rstrip("/") + "/"
        self.entries = []
        self.by_digest = {}
        self.version = ""
        self.loaded_at = 0.0
        self.status = "noch nicht geladen"
        self._load_local()

    def _load_local(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError):
            return
        self._use(data.get("entries") or [], data.get("version") or "", data.get("loadedAt") or 0)

    def _use(self, entries, version, loaded_at):
        for e in entries:
            e["_n"] = _norm(e["title"])
            e["_a"] = _norm(e["alt"])
        self.entries = entries
        self.by_digest = {e["digest"]: e for e in entries if e["digest"]}
        self.version = version
        self.loaded_at = loaded_at
        self.status = f"{len(entries)} Filme"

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

"""Ordnet Filmdateien automatisch einen Eintrag aus dem BEQ-Katalog zu.

Grundlage sind der Dateiname (deutsch oder englisch, auch Szene-Namen wie
`Dune.Part.Two.2024.German.Atmos...`), der Titel im Container, die Laufzeit und
die Tonspuren der Datei. Deutsche Titel kommen aus Wikidata, abgefragt über die
TMDB-Nummern des Katalogs (siehe beq.Catalogue); Dateinamen verlassen den
Heimserver nicht.

Ein Treffer gilt nur, wenn Name und Laufzeit klar zu genau einem Film passen.
Sonst bleibt der Film ohne BEQ, mit Begründung.
"""
import difflib
import re
import unicodedata

VERSION = 4          # steigt, wenn sich die Regeln ändern: dann wird neu zugeordnet
MIN_SCORE = 0.85     # Mindestwert für eine automatische Zuordnung
MIN_GAP = 0.1        # Abstand zum besten anderen Film
MIN_MINUTES = 40     # kürzere Dateien sind Trailer, Demos oder Clips

SCENE = {
    "german", "deutsch", "ger", "dl", "ml", "dubbed", "atmos", "truehd", "dts", "dtshd", "dtsx",
    "dd", "ddp", "dd+", "ac3", "eac3", "aac", "2160p", "1080p", "720p", "uhd", "bluray", "bdrip",
    "web", "webrip", "webdl", "web-dl", "remux", "hdr", "hdr10", "hdr10plus", "dv", "hevc", "h264",
    "h265", "x264", "x265", "avc", "hybrid", "4k", "proper", "repack", "internal", "complete",
}
EXTENDED = re.compile(r"extended|director|ultimate|unrated|uncut|special edition|langfassung", re.I)
WORD_NUMBERS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eins": "1", "zwei": "2", "drei": "3", "vier": "4",
    "funf": "5", "sechs": "6", "sieben": "7", "acht": "8", "neun": "9", "zehn": "10",
}
ROMAN = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}
SYNONYMS = {"teil": "part", "kapitel": "chapter", "versus": "vs", "vol": "volume"}
DROP = {"the", "a", "an", "der", "die", "das", "and", "und", "of", "von"}
GENERIC = {"part", "chapter", "volume", "episode", "film", "movie"}


def norm_tokens(text, keep_articles=False):
    """Wörter eines Titels, vereinheitlicht: ASCII, Zahlwörter als Ziffern, ohne Artikel."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"['’`´]", "", text).replace("&", " and ")
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    out = []
    for i, w in enumerate(words):
        w = SYNONYMS.get(w, w)
        w = WORD_NUMBERS.get(w, w)
        if w in ROMAN:
            w = ROMAN[w]
        elif w == "x" and i == len(words) - 1 and i > 0:
            w = "10"                       # „Fast X“, nicht „X-Men“ oder „X“
        if keep_articles or w not in DROP:
            out.append(w)
    return out


def title_names(titles):
    """Vergleichsformen der Titel eines Films: ganze Titel und Teile.

    Teile sind Untertitel (nach „:“ oder „–“, mindestens zwei Wörter) und Haupttitel
    mit Folgennummer („Conjuring 3“ aus „Conjuring 3: Im Bann des Teufels“).
    """
    out, seen = [], set()
    for t in titles:
        parts = re.split(r"\s*(?::|\s[-–]\s)\s*", t)
        candidates = [(t, False)] + [(part, True) for part in parts[1:]]
        if len(parts) > 1 and _numbers(norm_tokens(parts[0])):
            candidates.append((parts[0], True))
        for text, sub in candidates:
            raw = norm_tokens(text, keep_articles=True)
            tokens = [w for w in raw if w not in DROP]
            words = [w for w in tokens if not w.isdigit() and w not in GENERIC]
            if sub and len(words) < (1 if _numbers(tokens) else 2):
                continue                   # „Teil 2“, „Origins“: zu allgemein
            key = (tuple(raw), sub)
            if tokens and key not in seen:
                seen.add(key)
                out.append({"raw": raw, "t": tokens, "sub": sub,
                            "full": [w for w in norm_tokens(t) if w not in DROP]})
    return out


def families(films, names):
    """Je Film: eigene Titelwörter und Wörter, die mehrere Filme seiner Reihe teilen („Fluch der Karibik“).

    Wörter, die nur einzelne andere Filme der Reihe tragen („Catching Fire“, „Mockingjay“), gehören nicht dazu.
    """
    def coll(entries):
        return next((e.get("collection") for e in entries if e.get("collection")), "")

    own = {t: {w for n in names.get(t) or () if not n["sub"] for w in n["t"]} for t in films}
    count, size = {}, {}
    for t, entries in films.items():
        c = coll(entries)
        if c:
            size[c] = size.get(c, 0) + 1
            for w in own[t]:
                count[(c, w)] = count.get((c, w), 0) + 1
    shared = {}
    for (c, w), n in count.items():
        if n >= max(2, (size[c] + 1) // 2):           # mindestens die Hälfte der Reihe
            shared.setdefault(c, set()).add(w)
    return {t: own[t] | shared.get(coll(entries), set()) for t, entries in films.items()}


def _common_any_order(query, name):
    left, n = list(name), 0
    for w in query:
        for j, v in enumerate(left):
            if _same(w, v):
                n += 1
                del left[j]
                break
    return n


def _numbers(tokens):
    return {t for t in tokens if t.isdigit()}


def _same(a, b):
    if a == b:
        return True
    if len(a) >= 5 and len(b) >= 5 and not a.isdigit() and not b.isdigit():
        return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8     # Tippfehler: „Transfomers“
    return False


def _common(query, name):
    """Gemeinsame Wörter in gleicher Reihenfolge (längste gemeinsame Teilfolge).

    „Hänsel und Gretel“ ist nicht „Gretel & Hansel“.
    """
    prev = [0] * (len(name) + 1)
    for w in query:
        cur = [0]
        for j, v in enumerate(name):
            cur.append(prev[j] + 1 if _same(w, v) else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1]


def name_score(query, name):
    """Ähnlichkeit zweier Titel (0..1) und ob alle Wörter des Titels in der Datei stehen.

    Fehlt der Datei eine Folgennummer des Titels, passt er nicht („Iron Man“ ≠ „Iron Man 2“).
    """
    if not query or not name:
        return 0.0, False
    qn, nn = _numbers(query), _numbers(name)
    if nn - qn:
        return 0.0, False
    common = _common(query, name)
    if common < len(query) and _common_any_order(query, name) == len(query):
        common = len(query)                # alle Wörter der Datei im Titel, nur umgestellt („Harley Quinn Birds of Prey“)
    score = 2 * common / (len(query) + len(name))
    if qn - nn:
        score -= 0.15                      # Nummer nur in der Datei („Transformers 4 Ära …“)
    full = common == len(name)
    if full and len(query) > len(name) and any(not w.isdigit() for w in _tail(query, name)):
        score -= 0.2                       # Wörter hinter dem Titel: eher ein anderer Film („Ant-Man and the Wasp“)
    elif common == len(query) and len(name) > len(query) and any(not w.isdigit() for w in _tail(name, query)):
        score -= 0.15                      # Titel geht weiter als die Datei („… Returns“, „… Quantumania“)
    return score, full


def _tail(query, name):
    """Wörter der Datei hinter dem letzten Wort des Titels."""
    i = 0
    for v in name:
        while i < len(query) and not _same(query[i], v):
            i += 1
        i += 1
    return query[i:]


def parse_name(path):
    """Mögliche (Titel-Wörter, Jahr, Langfassung) aus einem Dateinamen."""
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if " " not in stem.strip() and stem.count(".") >= 2:
        stem = stem.replace(".", " ")
    stem = stem.replace("_", " ")
    extended = bool(EXTENDED.search(stem))
    raw = re.split(r"\s+", stem.strip())
    words, year = [], None
    for i, w in enumerate(raw):
        bare = w.strip("()[]{}").lower()
        rest = [x.strip("()[]{}-").lower() for x in raw[i + 1:]]
        if i > 0 and re.fullmatch(r"(19|20)\d\d", bare) and all(not x or x in SCENE or re.match(r"^\w+-\w+$", x)
                                                                    for x in rest):
            year = bare
            break
        if i > 0 and bare in SCENE and all(not x or x in SCENE or "-" in x or x.isdigit() for x in rest[:3]):
            break
        words.append(w)
    title = " ".join(words)
    out = []
    if year:
        out.append((norm_tokens(title), year, norm_tokens(title, True)))
        if not re.search(r"[()\[\]]", stem):
            out.append((norm_tokens(title + " " + year), None, norm_tokens(title + " " + year, True)))
    else:
        out.append((norm_tokens(title), None, norm_tokens(title, True)))
    return out, extended


def _minutes(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def duration_bonus(file_min, runtime, long_cut_known=False):
    """Passt die Laufzeit der Datei zum Film? long_cut_known: es gibt eine Langfassung."""
    if not file_min or not runtime:
        return -0.2                        # nicht prüfbar: nur mit passender Jahreszahl im Namen
    d = file_min - runtime
    if abs(d) <= max(4.0, runtime * 0.04):
        return 0.1
    if abs(d) <= 12:
        return 0.0
    if 12 < d <= 70 and long_cut_known:
        return -0.05                       # Langfassung
    return -0.4                            # anderer Film


def audio_family(hint):
    h = (hint or "").lower()
    for fam in ("dd+", "truehd", "dts-hd ma", "dts:x", "lpcm", "dts", "dd"):
        if h.startswith(fam):
            return fam
    return "atmos" if h == "atmos" else h


def match(film, films, names, audio_hint, valid, families=None):
    """Sucht den BEQ-Eintrag für eine Datei.

    film:   {"id", "duration" (s), "tracks" [{audio hint, default}], "containerTitle"}
    films:  {tmdb: [Katalogeinträge]}; names: {tmdb: title_names(...)} (englisch, deutsch, Aliasse)
    families: {tmdb: Wörter aller Titel der Filmreihe} (für Treffer über den Untertitel)
    audio_hint(track) -> Katalogbezeichnung; valid(entry) -> bool (Storm kann die Filter setzen)
    Gibt {"digest"|None, "tmdb", "title", "score", "reason"} zurück.
    """
    minutes = (film.get("duration") or 0) / 60
    if minutes and minutes < MIN_MINUTES:
        return {"digest": None, "reason": "kurzer Clip, kein Spielfilm"}
    variants, extended = parse_name(film["id"])
    container = norm_tokens(re.sub(r"\b(4k|uhd|2160p|1080p)\b", " ", film.get("containerTitle") or "", flags=re.I))
    queries = [(q, y, 0.0, raw) for q, y, raw in variants if q]
    if container:
        queries.append((container, None, 0.3, None))       # Containertitel allein reicht nicht (oft falsch)
    if not queries:
        return {"digest": None, "reason": "kein Titel im Dateinamen"}
    scored = []
    for tmdb, entries in films.items():
        years = {e["year"] for e in entries}
        best = (0.0, False, False)
        for q, year, malus, raw in queries:
            for n in names.get(tmdb) or ():
                if n["sub"]:
                    # Untertitel steht vollständig in der Datei, der Rest des Namens gehört zur Filmreihe
                    # („Fluch der Karibik Salazars Rache“). Folgennummern müssen auch hier passen.
                    if _common(q, n["t"]) < len(n["t"]) or _numbers(n["full"]) - _numbers(q):
                        continue
                    rest = [w for w in q if w not in n["t"]]
                    if rest and not set(rest) & (families or {}).get(tmdb, set()):
                        continue
                    s, full, exact = 0.8, True, False
                else:
                    s, full = name_score(q, n["t"])
                    exact = raw == n["raw"]
                s -= malus
                if s <= 0.5:
                    continue
                if year:
                    if year in years:
                        s += 0.1
                    elif not any(y.isdigit() and abs(int(year) - int(y)) <= 1 for y in years):
                        s -= 0.3
                best = max(best, (s, exact, full))
        if best[0] <= 0.5:
            continue
        runtime = _minutes(entries[0].get("runtime"))
        long_cut = extended or any(EXTENDED.search(" ".join((e.get("edition") or "", e.get("note") or "")))
                                   for e in entries)
        bonus = duration_bonus(minutes, runtime, long_cut)
        scored.append({"score": best[0] + bonus, "exact": best[1], "full": best[2], "tmdb": tmdb,
                       "wrong_length": bonus < -0.3, "runtime": runtime})
    if not scored:
        return {"digest": None, "reason": "kein passender Film im Katalog"}
    scored.sort(key=lambda c: c["score"], reverse=True)
    top = scored[0]

    def label(c):
        e = films[c["tmdb"]][0]
        return f"{e['title']} ({e['year']})"

    close = [c for c in scored[1:] if c["score"] > top["score"] - MIN_GAP]
    if close and top["score"] >= MIN_SCORE:
        # Gleichstand: zuerst der wörtlich gleiche Titel, dann der, dessen Wörter alle in der Datei stehen.
        for flag in ("exact", "full"):
            group = [c for c in [top] + close if c[flag]]
            if len(group) == 1:
                top, close = group[0], []
                break
    tmdb, best = top["tmdb"], top["score"]
    entries = films[tmdb]
    base = {"tmdb": tmdb, "title": label(top), "score": round(best, 2)}
    if best < MIN_SCORE:
        if top["wrong_length"]:
            why = f"Laufzeit {minutes:.0f} min passt nicht zu „{label(top)}“ ({top['runtime']:.0f} min)"
        else:
            why = f"unsicher: bester Kandidat „{label(top)}“"
        return dict(base, digest=None, reason=why)
    if close:
        return dict(base, digest=None, reason=f"nicht eindeutig: „{label(top)}“ oder „{label(close[0])}“")
    entry, why = pick_entry(entries, film.get("tracks") or [], minutes, extended, audio_hint, valid)
    return dict(base, digest=entry["digest"] if entry else None, reason=why)


def pick_entry(entries, tracks, minutes, extended, audio_hint, valid):
    usable = [e for e in entries if valid(e)]
    if not usable:
        return None, "Filter des Katalogs zu stark für die Storm (über ±18 dB)"
    played = next((t for t in tracks if t.get("default")), tracks[0] if tracks else None)
    played_hint = audio_hint(played) if played else ""
    all_hints = {audio_hint(t) for t in tracks} - {""}
    runtime = _minutes(entries[0].get("runtime"))
    long_cut = extended or (minutes and runtime and minutes - runtime > 12)

    def key(e):
        types = set(e.get("audioTypes") or [])
        if played_hint and played_hint in types:
            audio = 3
        elif types & all_hints:
            audio = 2
        elif played_hint and audio_family(played_hint) in {audio_family(t) for t in types}:
            audio = 1
        else:
            audio = 0
        ext = bool(EXTENDED.search(" ".join((e.get("edition") or "", e.get("note") or ""))))
        return (audio, ext == bool(long_cut), not e.get("warning"), e.get("updated") or 0)

    usable.sort(key=key, reverse=True)
    e = usable[0]
    audio = key(e)[0]
    types = ", ".join(e.get("audioTypes") or []) or "?"
    why = {3: f"Tonspur passt ({played_hint})",
           2: f"BEQ für eine andere Tonspur der Datei ({types})",
           1: f"gleiches Tonformat ({types})",
           0: f"BEQ für {types}, Tonspur der Datei {played_hint or 'unbekannt'}"}[audio]
    return e, why

"""Pegelmessung eines Films mit ffprobe/ffmpeg.

Gemessen wird der Center-Kanal (dort liegt der Dialog) nach ITU-R BS.1770 mit
Gating, über mehrere über den Film verteilte Ausschnitte. Hat eine Spur keinen
Center, wird die ganze Spur gemessen. Atmos-Objekte dekodiert ffmpeg nicht; für
den Pegel genügt das 7.1-Grundgerüst.
"""
import json
import os
import re
import subprocess
import sys

SEGMENTS = 8          # Ausschnitte je Film
SEGMENT_SECONDS = 30  # Länge eines Ausschnitts
I_RE = re.compile(r"Integrated loudness:\s*\n\s*I:\s*(-?[\d.]+|-inf)\s*LUFS")
LRA_RE = re.compile(r"Loudness range:\s*\n\s*LRA:\s*([\d.]+)\s*LU")


class AnalyseError(Exception):
    pass


def _niceness():
    if hasattr(os, "nice"):
        try:
            os.nice(10)
        except OSError:
            pass


def _run(cmd, timeout):
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "timeout": timeout}
    if sys.platform != "win32":
        kwargs["preexec_fn"] = _niceness
    try:
        return subprocess.run(cmd, **kwargs)
    except FileNotFoundError:
        raise AnalyseError(f"{cmd[0]} ist nicht installiert.")
    except subprocess.TimeoutExpired:
        raise AnalyseError("Die Messung hat zu lange gedauert.")


def probe(ffprobe, path):
    info = probe_info(ffprobe, path)
    return info["tracks"], info["duration"]


def probe_info(ffprobe, path):
    """Tonspuren, Dauer (s) und Titel im Container; liest nur die Kopfdaten."""
    res = _run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                "-select_streams", "a", path], 120)
    if res.returncode != 0:
        msg = res.stderr.decode("utf-8", "replace").strip().splitlines()
        raise AnalyseError("Datei nicht lesbar" + (f": {msg[-1][:160]}" if msg else "."))
    data = json.loads(res.stdout.decode("utf-8", "replace") or "{}")
    tracks = []
    for i, s in enumerate(data.get("streams") or []):
        tags = s.get("tags") or {}
        disp = s.get("disposition") or {}
        tracks.append({
            "index": i,
            "codec": s.get("codec_name") or "",
            "profile": s.get("profile") or "",
            "channels": int(s.get("channels") or 0),
            "layout": s.get("channel_layout") or "",
            "language": tags.get("language") or "",
            "title": tags.get("title") or "",
            "default": bool(disp.get("default")),
        })
    fmt = data.get("format") or {}
    return {"tracks": tracks, "duration": float(fmt.get("duration") or 0),
            "title": (fmt.get("tags") or {}).get("title") or ""}


def pick_track(tracks):
    if not tracks:
        return None
    for t in tracks:
        if t["default"]:
            return t
    return tracks[0]


def has_center(track):
    layout = track.get("layout") or ""
    if layout:
        return layout not in ("mono", "stereo", "2.1", "downmix") and not layout.startswith("2.")
    return track.get("channels", 0) >= 5


def measure(ffmpeg, path, track, duration):
    """Gibt (Dialogpegel in LUFS, Lautheitsbereich LRA in LU, Methode) zurück."""
    if duration <= 0:
        raise AnalyseError("Die Dateilänge ist unbekannt.")
    seg = min(SEGMENT_SECONDS, max(5.0, duration / (SEGMENTS * 2)))
    count = SEGMENTS if duration > SEGMENTS * seg * 1.5 else 1
    if count == 1:
        starts = [0.0]
        seg = min(duration, 600.0)
    else:
        usable = duration * 0.9 - seg
        starts = [duration * 0.05 + usable * i / (count - 1) for i in range(count)]
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-threads", "1"]
    for start in starts:
        cmd += ["-ss", f"{start:.2f}", "-t", f"{seg:.2f}", "-i", path]
    center = has_center(track)
    chain = "pan=mono|c0=FC," if center else ""
    parts = "".join(f"[{i}:a:{track['index']}]aresample=48000,{chain}anull[s{i}];" for i in range(len(starts)))
    joined = "".join(f"[s{i}]" for i in range(len(starts)))
    graph = parts + f"{joined}concat=n={len(starts)}:v=0:a=1,ebur128=framelog=quiet[out]"
    cmd += ["-filter_complex", graph, "-map", "[out]", "-f", "null", "-"]
    res = _run(cmd, 1800)
    err = res.stderr.decode("utf-8", "replace")
    m = I_RE.search(err)
    if res.returncode != 0 or not m:
        tail = [l for l in err.strip().splitlines() if l.strip()][-1:] or ["unbekannter Fehler"]
        raise AnalyseError("Messung fehlgeschlagen: " + tail[0][:160])
    if m.group(1) == "-inf":
        raise AnalyseError("In den Ausschnitten war kein Ton.")
    lra = LRA_RE.search(err)
    return float(m.group(1)), (float(lra.group(1)) if lra else None), ("center" if center else "gesamt")


class _Bits:
    def __init__(self, data, pos):
        self.data, self.pos = data, pos * 8

    def read(self, n):
        value = 0
        for _ in range(n):
            byte = self.data[self.pos // 8]
            value = (value << 1) | ((byte >> (7 - self.pos % 8)) & 1)
            self.pos += 1
        return value


def parse_dialnorm(data):
    """Dialnorm aus dem ersten AC-3/E-AC-3-Rahmen (ATSC A/52), z. B. -27. None, wenn nicht lesbar."""
    start = data.find(b"\x0b\x77")
    if start < 0 or len(data) < start + 16:
        return None
    try:
        b = _Bits(data, start + 2)
        bsid = (data[start + 5] >> 3) & 0x1F
        if bsid <= 10:                      # AC-3
            b.read(16)                      # crc1
            b.read(8)                       # fscod, frmsizecod
            b.read(5)                       # bsid
            b.read(3)                       # bsmod
            acmod = b.read(3)
            if acmod & 1 and acmod != 1:
                b.read(2)                   # cmixlev
            if acmod & 4:
                b.read(2)                   # surmixlev
            if acmod == 2:
                b.read(2)                   # dsurmod
            b.read(1)                       # lfeon
            dn = b.read(5)
        elif bsid == 16:                    # E-AC-3
            b.read(2)                       # strmtyp
            b.read(3)                       # substreamid
            b.read(11)                      # frmsiz
            fscod = b.read(2)
            b.read(2)                       # fscod2 oder numblkscod
            del fscod
            b.read(3)                       # acmod
            b.read(1)                       # lfeon
            b.read(5)                       # bsid
            dn = b.read(5)
        else:
            return None
    except IndexError:
        return None
    return -(dn or 31)


def dialnorm(ffmpeg, path, track):
    if track["codec"] not in ("ac3", "eac3"):
        return None
    res = _run([ffmpeg, "-v", "error", "-i", path, "-map", f"0:a:{track['index']}", "-c:a", "copy",
                "-frames:a", "2", "-f", track["codec"], "-"], 120)
    if res.returncode != 0:
        return None
    return parse_dialnorm(res.stdout)


def analyse(ffprobe, ffmpeg, path):
    tracks, duration = probe(ffprobe, path)
    track = pick_track(tracks)
    result = {"tracks": tracks, "duration": duration}
    if not track:
        raise AnalyseError("Die Datei hat keine Tonspur.")
    lufs, lra, method = measure(ffmpeg, path, track, duration)
    result.update(track=track["index"], lufs=round(lufs, 1), lra=None if lra is None else round(lra, 1),
                  method=method, dialnorm=dialnorm(ffmpeg, path, track))
    return result


def effective_lufs(result, use_dialnorm=True):
    """Dialogpegel, wie er nach dem Decoder ankommt: Dolby-Decoder senken um 31 + Dialnorm ab."""
    lufs = result.get("lufs")
    dn = result.get("dialnorm")
    if lufs is None:
        return None
    if use_dialnorm and dn is not None:
        return lufs - (31 + dn)
    return lufs

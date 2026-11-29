"""ffmpeg finden, Videos untersuchen und Befehle ausführen."""
import os
import shutil
import subprocess
import sys

_FFMPEG = None
_FFPROBE_FALLBACK = None

# Unter Windows kein schwarzes Konsolenfenster für jeden ffmpeg-Aufruf öffnen.
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def ffmpeg_exe():
    """Pfad zu ffmpeg: zuerst das mitgelieferte (imageio-ffmpeg), sonst das im PATH."""
    global _FFMPEG
    if _FFMPEG:
        return _FFMPEG
    try:
        import imageio_ffmpeg
        _FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        _FFMPEG = shutil.which("ffmpeg")
    if not _FFMPEG:
        raise RuntimeError("ffmpeg wurde nicht gefunden.")
    return _FFMPEG


def run(args, **kwargs):
    """ffmpeg mit Argumenten ausführen; bei Fehler mit lesbarer Meldung abbrechen."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args]
    result = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW, **kwargs)
    if result.returncode != 0:
        msg = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("ffmpeg-Fehler: " + (msg[-1] if msg else "unbekannt"))
    return result


def popen(args):
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=_NO_WINDOW, bufsize=10 ** 7)


def probe(path):
    """Breite, Höhe, Bildrate, Dauer und ob eine Tonspur da ist.

    imageio-ffmpeg liefert kein ffprobe mit, deshalb wird die Ausgabe von
    `ffmpeg -i` gelesen."""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    cmd = [ffmpeg_exe(), "-hide_banner", "-i", path]
    out = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW).stderr.decode("utf-8", "replace")
    info = {"width": None, "height": None, "fps": None, "duration": None, "has_audio": False}
    import re
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", out)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in out.splitlines():
        if "Video:" in line and info["width"] is None:
            size = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if size:
                info["width"], info["height"] = int(size.group(1)), int(size.group(2))
            fps = re.search(r"([\d.]+) fps", line) or re.search(r"([\d.]+) tbr", line)
            if fps:
                info["fps"] = float(fps.group(1))
        if "Audio:" in line:
            info["has_audio"] = True
    if not info["width"] or not info["duration"]:
        raise RuntimeError(f"Datei ist kein lesbares Video: {os.path.basename(path)}")
    if not info["fps"] or info["fps"] > 300:
        info["fps"] = 60.0
    return info


_ENCODER = None


def best_encoder(log=print):
    """Schnellsten funktionierenden H.264-Encoder wählen (Grafikkarte, sonst CPU)."""
    global _ENCODER
    if _ENCODER:
        return _ENCODER
    candidates = [
        ("h264_nvenc", ["-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0"]),
        ("h264_amf", ["-quality", "quality", "-rc", "cqp", "-qp_i", "19", "-qp_p", "19"]),
        ("h264_qsv", ["-global_quality", "20"]),
        ("libx264", ["-preset", "veryfast", "-crf", "18"]),
    ]
    for name, opts in candidates:
        try:
            run(["-f", "lavfi", "-i", "testsrc=size=256x144:rate=30", "-frames:v", "5",
                 "-c:v", name, *opts, "-f", "null", "-"])
            _ENCODER = (name, opts)
            log(f"Video-Encoder: {name}")
            return _ENCODER
        except Exception:
            continue
    raise RuntimeError("Kein H.264-Encoder verfügbar.")

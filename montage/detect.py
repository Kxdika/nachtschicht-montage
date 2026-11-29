"""Eigene Kills im Rainbow-Six-Killfeed (oben rechts) finden.

Vorgehen:
1. Die Aufnahme wird mit 2 Bildern pro Sekunde durchsucht. Nur der Killfeed-
   Bereich wird ausgeschnitten und per Texterkennung (OCR) gelesen.
2. Eine Killfeed-Zeile "DEINNAME [Waffe] GEGNER" ist ein eigener Kill,
   "GEGNER [Waffe] DEINNAME" ist ein eigener Tod. Zeilen von Teamkollegen
   werden ignoriert.
3. Für jeden gefundenen Kill wird der genaue Zeitpunkt Bild für Bild gesucht
   (Binärsuche in der Sekunde davor), damit der Kill exakt auf dem Beat sitzt.
"""
import difflib
import hashlib
import json
import os
import re

import numpy as np

from . import ffmpeg as ff

VERSION = 5
# Killfeed-Bereich relativ zur Bildgröße (x0, y0, x1, y1): oben rechts.
REGION = (0.55, 0.20, 0.97, 0.52)
COARSE_FPS = 1.0          # eine Killfeed-Zeile steht mehrere Sekunden: 1 Bild/s reicht
OCR_HEIGHT = 480          # Killfeed-Ausschnitt vor dem Lesen immer auf diese Höhe bringen
NAME_THRESHOLD = 0.8      # wie ähnlich der gelesene Text dem Namen sein muss
VICTIM_SIMILARITY = 0.6   # gleiche Killfeed-Zeile über mehrere Bilder erkennen
SAME_ROW_GAP = 6.0        # so lange darf eine Zeile "verschwinden", ohne neu zu zählen
MIN_HITS = 2              # Zeile muss in mindestens 2 Bildern zu sehen sein
HEADSHOT_THRESHOLD = 0.75 # Übereinstimmung mit dem ⊕-Symbol (echte ⊕: ≥0,9; Waffen/Text: ≤0,6)

_ocr = None
_CONFUSE = str.maketrans({"l": "i", "1": "i", "|": "i", "!": "i", "0": "o"})


def get_ocr():
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        # Standard wäre: jedes Bild auf mind. 736 px kurze Seite vergrößern (für Fotos gedacht).
        # Der Ausschnitt kommt schon in OCR_HEIGHT (480 px) – das ist für Killfeed-Text
        # genauso zuverlässig, aber deutlich schneller (gemessen: 145 statt 251 ms je Bild).
        _ocr = RapidOCR(det_limit_side_len=OCR_HEIGHT, det_limit_type="min")
    return _ocr


def clean_label(text):
    """Gegnernamen für die Anzeige aufräumen (Groß-/Kleinschreibung bleibt)."""
    parts = re.sub(r"[^\w\-. ]", " ", str(text)).split()
    if len(parts) > 1 and len(parts[0]) <= 2:   # z. B. "D MrKocur…": ⊕ als Buchstabe gelesen
        parts = parts[1:]
    return " ".join(parts)[:24]


def norm(text):
    """Kleinbuchstaben, nur a–z/0–9, typische OCR-Verwechslungen (l/I/1) vereinheitlicht."""
    return re.sub(r"[^a-z0-9]", "", str(text).lower().translate(_CONFUSE))


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def find_name(text_n, name_n):
    """Wo steckt der Spielername im (normalisierten) Text? -> (Ähnlichkeit, Start, Ende)."""
    if not text_n or not name_n:
        return 0.0, 0, 0
    i = text_n.find(name_n)
    if i >= 0:
        return 1.0, i, i + len(name_n)
    best = (0.0, 0, 0)
    n = len(name_n)
    for size in (n - 1, n, n + 1):
        if size <= 0:
            continue
        for s in range(0, max(1, len(text_n) - size + 1)):
            r = similar(text_n[s:s + size], name_n)
            if r > best[0]:
                best = (r, s, s + size)
    return best


def parse_rows(result):
    """OCR-Ergebnis in Killfeed-Zeilen gruppieren (je Zeile von links nach rechts)."""
    items = []
    for box, text, _score in result or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        items.append({"text": text, "x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys),
                      "yc": (min(ys) + max(ys)) / 2, "h": max(ys) - min(ys)})
    items.sort(key=lambda it: it["yc"])
    rows = []
    for it in items:
        if rows:
            row = rows[-1]
            yc = sum(r["yc"] for r in row) / len(row)
            h = max(max(r["h"] for r in row), it["h"])
            if abs(it["yc"] - yc) < 0.6 * h:
                row.append(it)
                continue
        rows.append([it])
    for row in rows:
        row.sort(key=lambda it: it["x0"])
    return rows


def classify(rows, name_n):
    """Eigene Kills (Liste der Gegnernamen) und eigene Tode in den Zeilen finden."""
    kills, deaths, _details, _labels = _scan_rows(rows, name_n)
    return kills, deaths


def kill_rows(rows, name_n):
    """Wie classify, aber mit Position: [(Gegner, Suchbereich x0, x1, y0, y1)] je eigenem Kill."""
    return _scan_rows(rows, name_n)[2]


def kill_labels(rows, name_n):
    """(Gegner normalisiert, Anzeigename) je eigenem Kill."""
    kills, _deaths, _details, labels = _scan_rows(rows, name_n)
    return list(zip(kills, labels))


def _scan_rows(rows, name_n):
    kills, deaths, details, labels = [], [], [], []

    def is_self(text_n):
        # Teile des eigenen Namens (z. B. "unnyxo") sind nie ein Gegner.
        return text_n in name_n or similar(text_n, name_n) >= 0.6

    for row in rows:
        for k, it in enumerate(row):
            text_n = norm(it["text"])
            score, s, e = find_name(text_n, name_n)
            if score < NAME_THRESHOLD:
                continue
            after, before = text_n[e:], text_n[:s]
            # Gegner: echte Textfelder RECHTS neben dem Namen (keine überlappenden
            # Doppel-Erkennungen des eigenen Namens).
            right_items = [x for x in row[k + 1:]
                           if x["x0"] >= it["x1"] - 0.3 * it["h"]
                           and len(norm(x["text"])) >= 3 and not is_self(norm(x["text"]))]
            right = [norm(x["text"]) for x in right_items]
            left = [norm(x["text"]) for x in row[:k]]
            left = [x for x in left if len(x) >= 3 and not is_self(x)]
            if len(after) >= 3 and is_self(after):
                after = ""
            y0 = min(x["y0"] for x in row)
            y1 = max(x["y1"] for x in row)
            if len(after) >= 3:          # Name und Gegner in einem Textfeld
                kills.append(after)
                labels.append(after)
                # Ende des Namens im Textfeld grob anteilig schätzen.
                name_end = it["x0"] + (it["x1"] - it["x0"]) * e / max(1, len(text_n))
                details.append((after, name_end, it["x1"], y0, y1))
            elif right:                  # Gegner steht rechts daneben
                kills.append(right[0])
                victim_item = right_items[0]
                labels.append(clean_label(victim_item["text"]))
                # Das ⊕ wird manchmal als Buchstabe in das Gegner-Textfeld gelesen ("D MrKocur…"),
                # deshalb bis in den Anfang des Gegnernamens hinein suchen.
                details.append((right[0], it["x1"], victim_item["x0"] + 3 * (y1 - y0), y0, y1))
            elif len(before) >= 3 or left:
                deaths.append(before if len(before) >= 3 else left[-1])
            break
    return kills, deaths, details, labels


_HS_TEMPLATE = None


def _hs_template():
    global _HS_TEMPLATE
    if _HS_TEMPLATE is None:
        import cv2
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "headshot.png")
        _HS_TEMPLATE = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    return _HS_TEMPLATE


def headshot_score(img, x0, x1, y0, y1):
    """Wie stark ähnelt der Bereich zwischen eigenem Namen und Gegner dem ⊕-Headshot-Symbol?"""
    import cv2
    h = y1 - y0
    xa, xb = int(max(0, x0)), int(min(img.shape[1], x1 + 2))
    ya, yb = int(max(0, y0 - 0.5 * h)), int(min(img.shape[0], y1 + 0.5 * h))
    region = cv2.cvtColor(img[ya:yb, xa:xb], cv2.COLOR_BGR2GRAY)
    tpl = _hs_template()
    best = 0.0
    for scale in np.arange(0.6, 3.6, 0.1):
        t = cv2.resize(tpl, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
        if t.shape[0] > region.shape[0] or t.shape[1] > region.shape[1]:
            continue
        best = max(best, float(cv2.matchTemplate(region, t, cv2.TM_CCOEFF_NORMED).max()))
    return best


def _is_headshot(path, box, ev, name_n):
    """Kurz nach dem Kill (Zeile voll eingeblendet) in 2 Bildern nach dem ⊕ suchen."""
    for delay in (0.4, 1.2):
        frame = next(read_frames(path, box, ev["t"] + delay, 0.05), None)
        if frame is None:
            continue
        for victim, x0, x1, y0, y1 in kill_rows(parse_rows(read_text(frame)), name_n):
            if similar(victim, ev["victim"]) >= VICTIM_SIMILARITY:
                if headshot_score(frame, x0, x1, y0, y1) >= HEADSHOT_THRESHOLD:
                    return True
    return False


def read_text(img):
    result, _ = get_ocr()(img, use_cls=False)
    return result


def crop_box(info):
    w, h = info["width"], info["height"]
    x0, y0, x1, y1 = REGION
    x, y = int(w * x0) // 2 * 2, int(h * y0) // 2 * 2
    cw, ch = int(w * (x1 - x0)) // 2 * 2, int(h * (y1 - y0)) // 2 * 2
    return x, y, cw, ch


def read_frames(path, box, start=0.0, duration=None, fps=None):
    """Ausgeschnittene Bilder (BGR) aus dem Video lesen."""
    x, y, w, h = box
    # Einheitliche Größe für die Texterkennung (1080p wird vergrößert, 4K verkleinert).
    ow = int(round(w * OCR_HEIGHT / h / 2)) * 2
    vf = f"crop={w}:{h}:{x}:{y},scale={ow}:{OCR_HEIGHT}" + (f",fps={fps}" if fps else "")
    args = ["-hwaccel", "auto", "-ss", f"{max(0.0, start):.3f}", "-i", path]
    if duration:
        args += ["-t", f"{duration:.3f}"]
    # passthrough: keine Bilder verdoppeln/verwerfen (sonst verschiebt sich die Bildnummer um 1).
    args += ["-an", "-sn", "-vf", vf, "-fps_mode", "passthrough",
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    proc = ff.popen(args)
    size = ow * OCR_HEIGHT * 3
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(OCR_HEIGHT, ow, 3)
    finally:
        proc.stdout.close()
        proc.kill()
        proc.wait()


class _Tracker:
    """Fasst gleiche Killfeed-Zeilen über mehrere Bilder zu einem Ereignis zusammen."""

    def __init__(self):
        self.events = []

    def update(self, t, kills, deaths, labels=None):
        labels = labels or {}
        for kind, names in (("kill", kills), ("death", deaths)):
            for v in names:
                ev = self._match(kind, v, t)
                if ev:
                    ev["last"] = t
                    ev["hits"] += 1
                else:
                    self.events.append({"kind": kind, "victim": v, "label": labels.get(v, v),
                                        "first": t, "last": t, "hits": 1})

    def _match(self, kind, v, t):
        for ev in reversed(self.events):
            if ev["kind"] != kind or t - ev["last"] > SAME_ROW_GAP:
                continue
            if kind == "death" or similar(ev["victim"], v) >= VICTIM_SIMILARITY:
                return ev
        return None


def _refine(path, info, box, ev, name_n):
    """Genauen Zeitpunkt finden, an dem die Killfeed-Zeile erscheint (bildgenau).

    Gerechnet wird in ganzen Bildnummern: Es wird eine halbe Bilddauer vor
    Bild `first_frame` gesprungen, ffmpeg liefert dann genau ab diesem Bild."""
    fps = info["fps"]
    first_frame = max(0, int((ev["first"] - 1.2) * fps))
    start = first_frame / fps
    seek = max(0.0, (first_frame - 0.5) / fps)
    frames = list(read_frames(path, box, seek, ev["first"] - start + 0.05))
    if len(frames) < 2:
        return ev["first"]

    def present(i):
        kills, deaths = classify(parse_rows(read_text(frames[i])), name_n)
        names = kills if ev["kind"] == "kill" else deaths
        return any(ev["kind"] == "death" or similar(v, ev["victim"]) >= VICTIM_SIMILARITY for v in names)

    cache = {}

    def seen(i):
        if i not in cache:
            cache[i] = present(i)
        return cache[i]

    def stable(i):
        # Gegen einzelne Lesefehler: die Zeile muss auch im nächsten oder übernächsten Bild da sein.
        return seen(i) and any(seen(j) for j in (i + 1, i + 2) if j < len(frames))

    lo, hi = 0, len(frames) - 1
    if not (seen(hi) or seen(hi - 1)):
        return ev["first"]
    if stable(lo):
        return start
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if seen(mid):
            hi = mid
        else:
            lo = mid
    # Fehlgriff (nur kurz gelesen) -> zum nächsten stabil sichtbaren Bild weitergehen.
    while hi < len(frames) - 1 and not stable(hi):
        hi += 1
    # Übersehene Bilder direkt davor prüfen (Zeile war evtl. schon früher da).
    for j in range(hi - 1, max(-1, hi - 4), -1):
        if seen(j):
            hi = j
    return (first_frame + hi) / fps


def _cache_file(path, name_n, cache_dir):
    st = os.stat(path)
    key = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{name_n}|{REGION}|{VERSION}"
    return os.path.join(cache_dir, hashlib.sha1(key.encode()).hexdigest()[:16] + ".json")


def detect(path, player_name, progress=lambda f, msg: None, cancel=lambda: False, cache_dir=None):
    """Alle eigenen Kills (und Tode) einer Aufnahme finden.

    Rückgabe: {"info": {...}, "kills": [{"t", "victim", "hits"}], "deaths": [{"t"}]}"""
    name_n = norm(player_name)
    if len(name_n) < 3:
        raise ValueError("Bitte deinen Ingame-Namen eintragen.")
    cache = None
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        cache = _cache_file(path, name_n, cache_dir)
        if os.path.isfile(cache):
            with open(cache, encoding="utf-8") as f:
                data = json.load(f)
            progress(1.0, f"{len(data['kills'])} Kills (aus Zwischenspeicher)")
            return data

    info = ff.probe(path)
    box = crop_box(info)
    expected = max(1, int(info["duration"] * COARSE_FPS))
    tracker = _Tracker()
    get_ocr()  # Modell vorab laden
    for n, frame in enumerate(read_frames(path, box, fps=COARSE_FPS)):
        if cancel():
            raise InterruptedError("Abgebrochen")
        t = n / COARSE_FPS
        kills, deaths, _details, labels = _scan_rows(parse_rows(read_text(frame)), name_n)
        tracker.update(t, kills, deaths, dict(zip(kills, labels)))
        if n % 5 == 0:
            found = sum(1 for e in tracker.events if e["kind"] == "kill" and e["hits"] >= MIN_HITS)
            progress(min(0.95, 0.95 * n / expected), f"Durchsuche Aufnahme … {int(t // 60)}:{int(t % 60):02d} – {found} Kills")

    events = [e for e in tracker.events if e["hits"] >= MIN_HITS]
    for i, ev in enumerate(events):
        if cancel():
            raise InterruptedError("Abgebrochen")
        ev["t"] = round(_refine(path, info, box, ev, name_n), 3)
        if ev["kind"] == "kill":
            ev["headshot"] = _is_headshot(path, box, ev, name_n)
        progress(0.95 + 0.05 * (i + 1) / max(1, len(events)), "Bestimme Kill-Zeitpunkte und Headshots …")

    data = {
        "video": path,
        "info": info,
        "kills": [{"t": e["t"], "victim": e.get("label") or e["victim"], "hits": e["hits"],
                   "headshot": e.get("headshot", False)}
                  for e in events if e["kind"] == "kill"],
        "deaths": [{"t": e["t"]} for e in events if e["kind"] == "death"],
    }
    if cache:
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(data, f)
    progress(1.0, f"{len(data['kills'])} Kills gefunden")
    return data

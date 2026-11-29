"""Kill-Bibliothek: alle Aufnahmen mit ihren Kills, Hintergrund-Suche und
Überwachung des Aufnahmeordners."""
import json
import os
import queue
import threading
import time

from . import detect
from . import ffmpeg as ff

VIDEO_EXT = (".mp4", ".mkv", ".mov", ".webm", ".avi")
WATCH_INTERVAL = 15  # Sekunden


def data_dir():
    base = os.environ.get("NM_DATA_DIR")
    if not base:
        if os.name == "nt":
            base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Nachtschicht Montage")
        else:
            base = os.path.join(os.path.expanduser("~"), ".nachtschicht-montage")
    os.makedirs(base, exist_ok=True)
    return base


class Library:
    def __init__(self, get_name=lambda: "", log=print):
        self.log = log
        self._player_name = get_name
        self.dir = data_dir()
        self.file = os.path.join(self.dir, "bibliothek.json")
        self.cache = os.path.join(self.dir, "zwischenspeicher")
        self.lock = threading.RLock()
        self.jobs = queue.Queue()
        self.cancel_scan = threading.Event()
        self.scanning = None          # Pfad der gerade durchsuchten Aufnahme
        self.scan_progress = (0.0, "")
        self.scan_started = 0.0
        self.scan_t0 = None           # Zeitpunkt/Fortschritt der ersten Meldung (nach dem Laden)
        self.scan_length = None       # Länge der gerade durchsuchten Aufnahme (Sekunden)
        self.data = {"recordings": {}, "next_id": 1,
                     "watch": {"folder": "", "enabled": False, "since": 0},
                     # Sekunden Rechenzeit pro Sekunde Aufnahme (wird nach jeder Suche angepasst)
                     "speed": 0.6}
        self._load()
        threading.Thread(target=self._scan_worker, daemon=True).start()
        threading.Thread(target=self._watch_worker, daemon=True).start()
        # Neue Erkennungs-Version (z. B. nach einem Update): alles einmal neu durchsuchen.
        if self.data.get("detect_version") != detect.VERSION:
            for rec in self.data["recordings"].values():
                rec["status"] = "wartet"
                rec["error"] = None
            self.data["detect_version"] = detect.VERSION
            self.save()
        # Unterbrochene Suchen nach einem Neustart fortsetzen.
        for rec in self.recordings():
            if rec["status"] in ("wartet", "sucht"):
                rec["status"] = "wartet"
                self.jobs.put(rec["path"])

    # ---------- Speichern ----------
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                stored = json.load(f)
            self.data.update(stored)
        except FileNotFoundError:
            pass
        except Exception as e:
            self.log(f"Bibliothek konnte nicht gelesen werden: {e}")

    def save(self):
        with self.lock:
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.file)

    # ---------- Aufnahmen ----------
    def recordings(self):
        with self.lock:
            return sorted(self.data["recordings"].values(), key=lambda r: r.get("mtime", 0), reverse=True)

    def by_id(self, rec_id):
        with self.lock:
            return next((r for r in self.data["recordings"].values() if r["id"] == rec_id), None)

    def add(self, paths, player_name):
        added = 0
        with self.lock:
            for p in paths:
                p = os.path.abspath(p)
                if p in self.data["recordings"] or not p.lower().endswith(VIDEO_EXT) or not os.path.isfile(p):
                    continue
                st = os.stat(p)
                try:
                    duration = ff.probe(p)["duration"]   # für die Restzeit-Schätzung
                except Exception:
                    duration = None
                self.data["recordings"][p] = {
                    "id": self.data["next_id"], "path": p, "name": os.path.basename(p),
                    "size": st.st_size, "mtime": st.st_mtime, "duration": duration,
                    "status": "wartet", "error": None, "kills": [],
                }
                self.data["next_id"] += 1
                added += 1
                if player_name:
                    self.jobs.put(p)
            self.save()
        return added

    def remove(self, rec_id):
        with self.lock:
            rec = self.by_id(rec_id)
            if rec:
                if self.scanning == rec["path"]:
                    self.cancel_scan.set()
                del self.data["recordings"][rec["path"]]
                self.save()

    def rescan(self, rec_ids=None):
        """Aufnahmen (alle oder bestimmte) erneut durchsuchen, z. B. nach Namensänderung."""
        with self.lock:
            for rec in self.recordings():
                if rec_ids is None or rec["id"] in rec_ids:
                    rec["status"] = "wartet"
                    rec["error"] = None
                    self.jobs.put(rec["path"])
            self.save()

    def _scan_worker(self):
        while True:
            path = self.jobs.get()
            with self.lock:
                rec = self.data["recordings"].get(path)
                if not rec or rec["status"] not in ("wartet",):
                    continue
                rec["status"] = "sucht"
                self.scanning = path
                self.scan_progress = (0.0, "Starte …")
                self.scan_started = time.time()
                self.scan_t0 = None
                self.scan_length = rec.get("duration")
            name = self._player_name()
            self.cancel_scan.clear()
            try:
                if not name:
                    raise ValueError("Bitte zuerst deinen Ingame-Namen eintragen.")
                result = detect.detect(path, name, self._progress, self.cancel_scan.is_set, self.cache)
                with self.lock:
                    rec = self.data["recordings"].get(path)
                    if rec:
                        rec["duration"] = result["info"]["duration"]
                        rec["width"], rec["height"] = result["info"]["width"], result["info"]["height"]
                        rec["kills"] = result["kills"]
                        rec["status"] = "fertig"
                        elapsed = time.time() - self.scan_started
                        # Nur echte Suchen (nicht aus dem Zwischenspeicher) für das Tempo nutzen.
                        if rec["duration"] and elapsed > 10:
                            measured = elapsed / rec["duration"]
                            self.data["speed"] = round(0.5 * self.data.get("speed", 0.6) + 0.5 * measured, 3)
                        self.log(f"{rec['name']}: {len(result['kills'])} Kills")
            except InterruptedError:
                with self.lock:
                    rec = self.data["recordings"].get(path)
                    if rec:
                        rec["status"] = "wartet"
            except Exception as e:
                with self.lock:
                    rec = self.data["recordings"].get(path)
                    if rec:
                        rec["status"] = "fehler"
                        rec["error"] = str(e)
                self.log(f"{os.path.basename(path)}: {e}")
            finally:
                with self.lock:
                    self.scanning = None
                self.save()

    def _progress(self, frac, msg):
        if self.scan_t0 is None:
            self.scan_t0 = (time.time(), frac)
        self.scan_progress = (frac, msg)

    def scan_state(self):
        """Aktueller Stand der Suche inkl. geschätzter Restzeit (Sekunden)."""
        with self.lock:
            speed = self.data.get("speed", 0.6)
            waiting = [r for r in self.data["recordings"].values() if r["status"] == "wartet"]
            eta = None
            if self.scanning:
                p = self.scan_progress[0]
                t0, p0 = self.scan_t0 or (time.time(), p)
                elapsed = time.time() - t0               # ab der ersten Meldung (ohne Ladezeit)
                if p - p0 >= 0.03 and elapsed >= 5:
                    eta = elapsed * (1 - p) / (p - p0)           # aus dem bisherigen Tempo
                elif self.scan_length:
                    eta = self.scan_length * speed * (1 - p)    # aus früheren Suchen
            rest = sum((r.get("duration") or 0) * speed for r in waiting)
            total = (eta or 0) + rest if (eta is not None or rest) else None
            return {"current": os.path.basename(self.scanning) if self.scanning else None,
                    "progress": self.scan_progress[0], "message": self.scan_progress[1],
                    "waiting": len(waiting), "eta": eta, "eta_total": total}

    # ---------- Ordner-Überwachung ----------
    def set_watch(self, folder=None, enabled=None):
        with self.lock:
            w = self.data["watch"]
            if folder is not None:
                w["folder"] = folder
            if enabled is not None:
                if enabled and not w["enabled"]:
                    w["since"] = time.time()   # nur Aufnahmen ab jetzt automatisch übernehmen
                w["enabled"] = bool(enabled)
            self.save()

    def _watch_worker(self):
        sizes = {}
        while True:
            time.sleep(WATCH_INTERVAL)
            try:
                with self.lock:
                    w = dict(self.data["watch"])
                    known = set(self.data["recordings"])
                if not w["enabled"] or not os.path.isdir(w["folder"]):
                    continue
                for path in _videos_in(w["folder"]):
                    if path in known:
                        continue
                    st = os.stat(path)
                    if st.st_mtime < w["since"]:
                        continue
                    # Erst übernehmen, wenn die Datei fertig geschrieben ist:
                    # Größe zweimal gleich und als Video lesbar.
                    if sizes.get(path) != st.st_size:
                        sizes[path] = st.st_size
                        continue
                    try:
                        ff.probe(path)
                    except Exception:
                        continue
                    name = self._player_name()
                    if self.add([path], name):
                        self.log(f"Neue Aufnahme gefunden: {os.path.basename(path)}")
            except Exception as e:
                self.log(f"Ordner-Überwachung: {e}")


def _videos_in(folder, depth=2):
    """Videodateien im Ordner und bis zu 2 Unterordnern (NVIDIA legt je Spiel einen Ordner an)."""
    out = []
    base_depth = folder.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(folder):
        if root.count(os.sep) - base_depth >= depth:
            dirs[:] = []
        for f in files:
            if f.lower().endswith(VIDEO_EXT):
                out.append(os.path.abspath(os.path.join(root, f)))
    return out

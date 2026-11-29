"""Lokaler Server für die Oberfläche: liefert die Seite aus, beantwortet
Anfragen der Oberfläche (/api/...) und erzeugt Vorschaubilder/-videos.

Er lauscht nur auf 127.0.0.1 und verlangt bei jeder Anfrage ein zufälliges
Token, damit keine fremde Webseite im Browser darauf zugreifen kann."""
import collections
import hashlib
import http.server
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse

from . import beats as beats_mod
from . import ffmpeg as ff
from . import pipeline, plan
from .library import Library, data_dir

DEFAULTS = {
    "name": "", "music": "", "use_drop": True, "music_start": 0.0, "mode": "auto",
    "gap": 6.0, "beat_step": 1, "game_volume": 30, "only_headshots": False,
    "out_dir": "", "watch_folder": "", "watch_enabled": False,
}
LEAD, TAIL = 1.2, 0.8   # Vorschau-Ausschnitt um die Kills (wie in der Montage)


class AppState:
    def __init__(self, ui_dir):
        self.ui_dir = ui_dir
        self.dir = data_dir()
        self.settings_file = os.path.join(self.dir, "einstellungen.json")
        self.preview_dir = os.path.join(self.dir, "vorschau")
        os.makedirs(self.preview_dir, exist_ok=True)
        self.settings = dict(DEFAULTS)
        try:
            with open(self.settings_file, encoding="utf-8") as f:
                self.settings.update(json.load(f))
        except Exception:
            pass
        if not self.settings["out_dir"]:
            self.settings["out_dir"] = os.path.join(os.path.expanduser("~"), "Videos", "Nachtschicht Montagen")
        self.token = secrets.token_urlsafe(24)
        self.logs = collections.deque(maxlen=200)
        self.job = {"running": False, "progress": 0.0, "message": "", "result": None, "error": None}
        self.cancel = threading.Event()
        self.music_cache = {}
        self.outputs = set()
        self.window = None          # pywebview-Fenster (für Datei-Dialoge)
        self.media_lock = threading.Lock()
        self.lib = Library(get_name=lambda: self.settings["name"], log=self.log)
        self.lib.set_watch(self.settings["watch_folder"], self.settings["watch_enabled"])

    def log(self, msg):
        self.logs.append({"t": time.time(), "msg": str(msg)})

    def save_settings(self):
        tmp = self.settings_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.settings_file)

    # ---------- API ----------
    def api_state(self, _body):
        recs = []
        for r in self.lib.recordings():
            recs.append({
                "id": r["id"], "name": r["name"], "path": r["path"], "status": r["status"],
                "error": r.get("error"), "duration": r.get("duration"), "mtime": r.get("mtime"),
                "kills": [{"id": f"{r['id']}-{i}", "t": k["t"], "victim": k.get("victim", ""),
                           "headshot": bool(k.get("headshot"))} for i, k in enumerate(r.get("kills", []))],
            })
        job = dict(self.job)
        job["eta"] = None
        if job["running"] and job.get("started"):
            elapsed = time.time() - job["started"]
            if job["progress"] >= 0.08 and elapsed >= 3:
                job["eta"] = elapsed * (1 - job["progress"]) / job["progress"]
        return {"settings": self.settings, "recordings": recs, "scan": self.lib.scan_state(),
                "job": job, "logs": list(self.logs)[-40:]}

    def api_settings(self, body):
        old = dict(self.settings)
        for key, value in (body or {}).items():
            if key in DEFAULTS:
                self.settings[key] = value
        self.save_settings()
        if self.settings["name"] != old["name"] and self.settings["name"].strip():
            self.lib.rescan()
        if (self.settings["watch_folder"], self.settings["watch_enabled"]) != (old["watch_folder"], old["watch_enabled"]):
            self.lib.set_watch(self.settings["watch_folder"], self.settings["watch_enabled"])
        return {"ok": True, "settings": self.settings}

    def api_add(self, body):
        n = self.lib.add(body.get("paths", []), self.settings["name"].strip())
        return {"added": n}

    def api_remove(self, body):
        self.lib.remove(int(body["id"]))
        return {"ok": True}

    def api_rescan(self, body):
        self.lib.rescan([int(body["id"])] if body.get("id") is not None else None)
        return {"ok": True}

    def api_pick(self, body):
        kind = body.get("kind")
        if not self.window:
            return {"paths": [], "error": "Datei-Auswahl gibt es nur im Programmfenster."}
        import webview
        dialog = getattr(webview, "FileDialog", None)
        open_d = dialog.OPEN if dialog else webview.OPEN_DIALOG
        folder_d = dialog.FOLDER if dialog else webview.FOLDER_DIALOG
        if kind == "videos":
            res = self.window.create_file_dialog(open_d, allow_multiple=True,
                                                 file_types=("Videos (*.mp4;*.mkv;*.mov;*.webm)", "Alle Dateien (*.*)"))
        elif kind == "music":
            res = self.window.create_file_dialog(open_d, allow_multiple=False,
                                                 file_types=("Musik (*.mp3;*.wav;*.m4a;*.aac;*.ogg;*.flac)", "Alle Dateien (*.*)"))
        else:
            res = self.window.create_file_dialog(folder_d)
        if isinstance(res, str):
            res = [res]
        return {"paths": list(res or [])}

    def analysis(self, path):
        key = (path, os.path.getmtime(path))
        if key not in self.music_cache:
            self.music_cache[key] = beats_mod.analyze(path)
        return self.music_cache[key]

    def api_music(self, body):
        path = body.get("path") or self.settings["music"]
        if not path or not os.path.isfile(path):
            return {"error": "Song nicht gefunden."}
        a = self.analysis(path)
        start = pipeline.music_start_for(a, self.settings["use_drop"], self.settings["music_start"],
                                         int(self.settings["beat_step"]))
        return {"path": path, "name": os.path.basename(path), "tempo": round(a["tempo"]),
                "length": a["length"], "drop": a.get("drop"), "start": start}

    def _kills_by_id(self, ids):
        wanted = set(ids)
        out = []
        for r in self.lib.recordings():
            for i, k in enumerate(r.get("kills", [])):
                kid = f"{r['id']}-{i}"
                if kid in wanted:
                    kill = plan.Kill(r["path"], k["t"], k.get("victim", ""), bool(k.get("headshot")))
                    kill.id = kid
                    kill.rec_id = r["id"]
                    out.append(kill)
        return out

    def api_plan(self, body):
        s = self.settings
        kills = self._kills_by_id(body.get("kill_ids", []))
        groups = pipeline.make_groups(kills, s["mode"], float(s["gap"]), bool(s["only_headshots"]))
        out = []
        for g in groups:
            out.append({
                "kills": [k.id for k in g], "rec": g[0].rec_id, "label": pipeline.label(g),
                "headshots": sum(1 for k in g if k.headshot), "t": g[0].t,
                "start": max(0.0, g[0].t - LEAD), "end": g[-1].t + TAIL,
                "victims": [k.victim for k in g],
            })
        return {"clips": out}

    def api_build(self, body):
        if self.job["running"]:
            return {"error": "Es läuft schon eine Montage."}
        s = dict(self.settings)
        if not s["music"] or not os.path.isfile(s["music"]):
            return {"error": "Bitte zuerst einen Song wählen."}
        groups = []
        for ids in body.get("clips", []):
            g = sorted(self._kills_by_id(ids), key=lambda k: k.t)
            if g:
                groups.append(g)
        if not groups:
            return {"error": "Keine Clips ausgewählt."}
        durations = {r["path"]: r.get("duration") or 0 for r in self.lib.recordings()}
        os.makedirs(s["out_dir"], exist_ok=True)
        out_path = pipeline.output_name(s["out_dir"])
        self.cancel.clear()
        self.job = {"running": True, "progress": 0.0, "message": "Starte …", "result": None,
                    "error": None, "started": time.time()}

        def progress(f, msg):
            self.job["progress"], self.job["message"] = f, msg

        def run():
            try:
                result = pipeline.build(groups, durations, s["music"], out_path,
                                        analysis=self.analysis(s["music"]), beat_step=int(s["beat_step"]),
                                        use_drop=bool(s["use_drop"]), music_start=float(s["music_start"]),
                                        game_volume=float(s["game_volume"]) / 100, progress=progress,
                                        cancel=self.cancel.is_set, log=self.log)
                self.outputs.add(os.path.abspath(result))
                self.job.update(result=result, message="Fertig!", progress=1.0)
            except InterruptedError:
                self.job.update(error="Abgebrochen.")
            except Exception as e:
                self.job.update(error=str(e))
                self.log(f"Fehler: {e}")
            finally:
                self.job["running"] = False

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True}

    def api_cancel(self, _body):
        self.cancel.set()
        return {"ok": True}

    def api_open(self, body):
        path = body.get("path", "")
        if not os.path.exists(path):
            return {"error": "Datei nicht gefunden."}
        if sys.platform == "win32":
            if body.get("play"):
                os.startfile(path)  # Standard-Videoplayer
            else:
                subprocess.run(["explorer", "/select,", os.path.normpath(path)])
        else:
            subprocess.run(["xdg-open", path if body.get("play") else os.path.dirname(path)])
        return {"ok": True}

    # ---------- Vorschau ----------
    def _media(self, kind, rec_id, a, b=None):
        rec = self.lib.by_id(int(rec_id))
        if not rec:
            raise FileNotFoundError
        key = hashlib.sha1(f"{rec['path']}|{rec.get('mtime')}|{kind}|{a}|{b}".encode()).hexdigest()[:20]
        target = os.path.join(self.preview_dir, key + (".jpg" if kind == "thumb" else ".mp4"))
        with self.media_lock:
            if not os.path.isfile(target):
                if kind == "thumb":
                    ff.run(["-y", "-ss", f"{float(a):.3f}", "-i", rec["path"], "-frames:v", "1",
                            "-vf", "scale=480:-2", "-q:v", "4", target])
                else:
                    start, end = float(a), float(b)
                    ff.run(["-y", "-ss", f"{start:.3f}", "-i", rec["path"], "-t", f"{end - start:.3f}",
                            "-vf", "scale=854:-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                            "-movflags", "+faststart", target])
        return target


def _send_file(handler, path, ctype=None):
    size = os.path.getsize(path)
    ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
    start, end = 0, size - 1
    rng = handler.headers.get("Range")
    if rng and rng.startswith("bytes="):
        a, _, b = rng[6:].partition("-")
        start = int(a) if a else max(0, size - int(b))
        end = int(b) if a and b else size - 1
        end = min(end, size - 1)
        handler.send_response(206)
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    else:
        handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(end - start + 1))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    with open(path, "rb") as f:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = f.read(min(1 << 20, remaining))
            if not chunk:
                break
            try:
                handler.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            remaining -= len(chunk)


def make_handler(state):
    routes = {
        "state": state.api_state, "settings": state.api_settings, "add": state.api_add,
        "remove": state.api_remove, "rescan": state.api_rescan, "pick": state.api_pick,
        "music": state.api_music, "plan": state.api_plan, "build": state.api_build,
        "cancel": state.api_cancel, "open": state.api_open,
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _json(self, data, code=200):
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self, query):
            token = self.headers.get("X-Token") or query.get("token", [""])[0]
            return secrets.compare_digest(token, state.token)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query)
            if url.path in ("/", "/index.html"):
                return _send_file(self, os.path.join(state.ui_dir, "index.html"), "text/html; charset=utf-8")
            if url.path.startswith("/ui/"):
                # Nur Dateien innerhalb des ui-Ordners ausliefern (auch Unterordner wie fonts/).
                root = os.path.realpath(state.ui_dir)
                path = os.path.realpath(os.path.join(root, urllib.parse.unquote(url.path[4:])))
                if path.startswith(root + os.sep) and os.path.isfile(path):
                    ctype = "font/ttf" if path.endswith(".ttf") else None
                    return _send_file(self, path, ctype)
                return self._json({"error": "nicht gefunden"}, 404)
            if not self._authorized(query):
                return self._json({"error": "nicht erlaubt"}, 403)
            try:
                if url.path == "/media/thumb":
                    return _send_file(self, state._media("thumb", query["rec"][0], query["t"][0]), "image/jpeg")
                if url.path == "/media/preview":
                    return _send_file(self, state._media("preview", query["rec"][0], query["start"][0], query["end"][0]), "video/mp4")
                if url.path == "/media/output":
                    path = os.path.abspath(query["path"][0])
                    if path in state.outputs and os.path.isfile(path):
                        return _send_file(self, path, "video/mp4")
            except Exception as e:
                state.log(f"Vorschau: {e}")
                return self._json({"error": str(e)}, 500)
            return self._json({"error": "nicht gefunden"}, 404)

        def do_POST(self):
            url = urllib.parse.urlparse(self.path)
            if not self._authorized({}):
                return self._json({"error": "nicht erlaubt"}, 403)
            name = url.path.rsplit("/", 1)[-1]
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            fn = routes.get(name)
            if not fn:
                return self._json({"error": "unbekannt"}, 404)
            try:
                return self._json(fn(body))
            except Exception as e:
                state.log(f"Fehler ({name}): {e}")
                return self._json({"error": str(e)}, 500)

    return Handler


def start_server(state, port=0):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server

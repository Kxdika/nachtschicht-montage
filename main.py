"""Nachtschicht Montage – Startpunkt.

Startet den lokalen Server und öffnet die Oberfläche in einem eigenen
Programmfenster (pywebview / Microsoft Edge WebView2).

  --browser            Oberfläche im Browser statt im Programmfenster öffnen
  --selftest DATEI     Alle Bausteine prüfen, Ergebnis in DATEI schreiben (für den automatischen Bau)
"""
import os
import sys
import threading
import traceback


def resource_dir():
    # In der fertigen .exe liegen die Dateien im entpackten PyInstaller-Ordner.
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def selftest(out_file):
    lines, code = [], 0
    try:
        import numpy as np
        from montage import detect, beats, ffmpeg as ff  # noqa: F401
        from montage import server  # noqa: F401
        assert os.path.isfile(os.path.join(resource_dir(), "ui", "index.html")), "Oberfläche fehlt"
        assert detect._hs_template() is not None, "Headshot-Vorlage fehlt"
        lines.append("Oberfläche + Headshot-Vorlage: OK")
        detect.get_ocr()
        detect.read_text(np.zeros((120, 400, 3), np.uint8))
        lines.append("Texterkennung: OK")
        import librosa
        sr = 22050
        t = np.arange(sr * 8) / sr
        y = (np.sin(2 * np.pi * 220 * t) * ((t % 0.5) < 0.05)).astype(np.float32)
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr, hop_length=128)
        lines.append(f"Beat-Erkennung: OK ({float(np.atleast_1d(tempo)[0]):.0f} BPM)")
        ff.run(["-f", "lavfi", "-i", "testsrc=size=64x64:rate=5", "-frames:v", "2", "-f", "null", "-"])
        lines.append("ffmpeg: OK (" + ff.best_encoder(log=lambda m: None)[0] + ")")
        import webview  # noqa: F401
        lines.append("Programmfenster-Baustein: OK")
    except Exception:
        lines.append("FEHLER:\n" + traceback.format_exc())
        code = 1
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    sys.exit(code)


def main():
    if "--selftest" in sys.argv:
        selftest(sys.argv[sys.argv.index("--selftest") + 1])

    from montage.server import AppState, start_server

    state = AppState(os.path.join(resource_dir(), "ui"))
    server = start_server(state)
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={state.token}"

    if "--browser" in sys.argv:
        import webbrowser
        print("Nachtschicht Montage läuft unter:", url)
        webbrowser.open(url)
        threading.Event().wait()
        return

    import webview
    window = webview.create_window(
        "Nachtschicht Montage", url, width=1360, height=880, min_size=(1100, 720),
        background_color="#0B0816",
    )
    state.window = window
    webview.start(private_mode=False, storage_path=os.path.join(state.dir, "webview"))


if __name__ == "__main__":
    main()

"""Beats und den Drop eines Songs finden."""
import math
import os
import tempfile

from . import ffmpeg as ff

HOP = 128  # feines Zeitraster (ca. 6 ms), sonst liegen Beats bis zu einem Videobild daneben


def _load(music_path):
    import librosa
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "musik.wav")
        # Jede Musikdatei (mp3, m4a, wav, …) zuerst in WAV umwandeln.
        ff.run(["-y", "-i", music_path, "-vn", "-ac", "1", "-ar", "22050", wav])
        y, sr = librosa.load(wav, sr=22050, mono=True)
    return y, sr


def _beats(y, sr):
    import librosa
    import numpy as np
    tempo, beats = librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP, units="time")
    tempo = float(np.atleast_1d(tempo)[0])
    # Jeden Beat auf den Anfang des nächstgelegenen Anschlags (Onset) setzen,
    # wenn einer höchstens 50 ms entfernt ist: so sitzt der Schnitt genau auf dem Schlag.
    onsets = librosa.onset.onset_detect(y=y, sr=sr, hop_length=HOP, units="time", backtrack=True)
    snapped = []
    for b in beats:
        if len(onsets):
            nearest = onsets[np.argmin(np.abs(onsets - b))]
            if abs(nearest - b) <= 0.05:
                b = nearest
        snapped.append(float(b))
    return sorted(set(round(b, 4) for b in snapped)), tempo


def find_drop(y, sr, beats):
    """Den Drop finden: den Beat, nach dem es am deutlichsten lauter und bassiger wird.

    Verglichen wird die Energie der 2 Takte (8 Beats) vor und nach jedem Beat;
    Bass/Kick zählt doppelt, weil Drops fast immer mit Bass einsetzen."""
    import librosa
    import numpy as np
    if len(beats) < 20:
        return None
    hop = 512
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    mel = librosa.feature.melspectrogram(y=y, sr=sr, hop_length=hop, n_mels=64, fmax=8000)
    bass = mel[:6].sum(axis=0)          # unterste Bänder ≈ bis 150 Hz
    bass = np.sqrt(bass / (bass.max() or 1))
    energy = rms / (rms.max() or 1) + bass
    times = librosa.frames_to_time(np.arange(len(energy)), sr=sr, hop_length=hop)
    period = float(np.median(np.diff(beats)))
    win = 8 * period
    end = times[-1]
    best, best_score = None, 0.0
    for b in beats:
        if b < 4 * period or b > end - win or b > 0.8 * end:
            continue
        before = energy[(times >= b - win) & (times < b)]
        after = energy[(times >= b) & (times < b + win)]
        if not len(before) or not len(after):
            continue
        # Nur echte Sprünge (mind. 25 % mehr Energie) zählen, gewichtet mit der Lautstärke danach.
        if after.mean() < 1.25 * before.mean():
            continue
        score = (after.mean() - before.mean()) * after.mean()
        if score > best_score:
            best, best_score = b, score
    return best


def detect_beats(music_path):
    """-> (Liste der Beat-Zeitpunkte in Sekunden, Tempo in BPM, Länge des Songs)."""
    y, sr = _load(music_path)
    beats, tempo = _beats(y, sr)
    if len(beats) < 4:
        raise RuntimeError("Im Song wurden keine Beats gefunden. Bitte einen anderen Song wählen.")
    return beats, tempo, len(y) / sr


def analyze(music_path):
    """Beats, Tempo, Länge und Drop in einem Durchgang."""
    y, sr = _load(music_path)
    beats, tempo = _beats(y, sr)
    if len(beats) < 4:
        raise RuntimeError("Im Song wurden keine Beats gefunden. Bitte einen anderen Song wählen.")
    return {"beats": beats, "tempo": tempo, "length": len(y) / sr, "drop": find_drop(y, sr, beats)}


def start_for_drop(beats, drop, lead=1.2, beat_step=1):
    """Musik-Start so wählen, dass der erste Kill genau auf dem Drop landet.

    Der Start liegt k Beats vor dem Drop, mit k so gewählt, dass mindestens
    `lead` Sekunden Vorlauf bleiben und der Drop auf dem Schnitt-Raster liegt."""
    if drop is None or drop not in beats:
        return 0.0
    i = beats.index(drop)
    diffs = sorted(b - a for a, b in zip(beats, beats[1:]))
    period = diffs[len(diffs) // 2]
    step = max(1, int(beat_step))
    k = math.ceil(lead / (period * step)) * step
    if i - k >= 0:
        return beats[i - k]
    # Vor dem Drop wurden zu wenige Beats erkannt (z. B. leises Intro):
    # Vorlauf im Song-Tempo zurückrechnen.
    return max(0.0, drop - k * period)


def snap_start(beats, music_start):
    """Musik immer auf einem Beat starten. Liegt zwischen Start und erstem Beat
    eine lange Pause (Intro ohne Beat), beginnt die Montage beim ersten Beat."""
    later = [b for b in beats if b >= music_start - 1e-6]
    if not later:
        return music_start
    return later[0] if later[0] - music_start > 0.05 else music_start

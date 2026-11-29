"""Die geplanten Clips schneiden, zusammenfügen und mit Musik unterlegen.

Damit jeder Kill und jeder Schnitt bildgenau auf dem Beat sitzt und sich über
viele Clips keine Verschiebung aufsummiert, wird ausschließlich in ganzen
Bildnummern (Video) und ganzen Samples (Ton) gerechnet:
- Bild und Ton jedes Clips werden getrennt geschnitten.
- Videoclips haben exakt die geplante Bildanzahl, Tonclips exakt die passende
  Sampleanzahl; beim Aneinanderhängen entstehen so keine Lücken.
"""
import os
import shutil
import tempfile

from . import ffmpeg as ff

RATE = 48000


def _clip_math(seg, fps):
    """Bild- und Sample-Grenzen eines Clips in der fertigen Montage."""
    start_f = round(seg.out_start * fps)
    end_f = round(seg.out_end * fps)
    # Ausgabebild, auf dem der (erste) Kill liegen soll = Beat.
    hit_f = round((seg.out_start + seg.kills[0].t - seg.src_start) * fps)
    # Quellzeit des ersten Clip-Bildes so wählen, dass das Kill-Bild exakt auf hit_f fällt.
    src_start = seg.kills[0].t - (hit_f - start_f) / fps
    a_start = round(start_f / fps * RATE)
    a_end = round(end_f / fps * RATE)
    return start_f, end_f, src_start, a_end - a_start


def render(segments, total, music_path, out_path, music_start=0.0, game_volume=0.3,
           size=None, fps=None, progress=lambda f, msg: None, cancel=lambda: False, log=print):
    if not segments:
        raise RuntimeError("Keine Clips zum Schneiden.")
    infos = {}
    for seg in segments:
        if seg.video not in infos:
            infos[seg.video] = ff.probe(seg.video)
    first = infos[segments[0].video]
    width, height = size or (first["width"], first["height"])
    fps = fps or (60 if first["fps"] > 45 else 30)
    encoder, enc_opts = ff.best_encoder(log)

    tmp = tempfile.mkdtemp(prefix="r6montage_")
    try:
        videos, audios = [], []
        total_frames = 0
        for i, seg in enumerate(segments):
            if cancel():
                raise InterruptedError("Abgebrochen")
            progress(0.9 * i / len(segments), f"Schneide Clip {i + 1} von {len(segments)} …")
            info = infos[seg.video]
            start_f, end_f, src_start, samples = _clip_math(seg, fps)
            frames = end_f - start_f
            total_frames = end_f
            # Eine halbe Quell-Bilddauer früher springen: ffmpeg beginnt dann genau mit dem gewünschten Bild.
            seek = max(0.0, src_start - 0.5 / info["fps"])

            vpart = os.path.join(tmp, f"v_{i:04d}.mp4")
            # Zeitstempel nach dem Sprung auf 0 setzen, damit das Bildraster exakt beim gewünschten Bild beginnt.
            vf = (f"setpts=PTS-STARTPTS,fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease,"
                  f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p")
            ff.run(["-y", "-ss", f"{seek:.6f}", "-i", seg.video, "-map", "0:v:0", "-an",
                    "-vf", vf, "-frames:v", str(frames), "-c:v", encoder, *enc_opts,
                    "-video_track_timescale", str(fps * 1000), vpart])
            videos.append(vpart)

            apart = os.path.join(tmp, f"a_{i:04d}.wav")
            if info["has_audio"]:
                ff.run(["-y", "-ss", f"{max(0.0, src_start):.6f}", "-i", seg.video, "-map", "0:a:0", "-vn",
                        "-af", f"aresample={RATE},apad,atrim=end_sample={samples}",
                        "-ac", "2", "-c:a", "pcm_s16le", apart])
            else:
                ff.run(["-y", "-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=stereo",
                        "-af", f"atrim=end_sample={samples}", "-c:a", "pcm_s16le", apart])
            audios.append(apart)

        progress(0.92, "Füge Clips zusammen …")

        def concat(parts, name, extra):
            listing = os.path.join(tmp, name + ".txt")
            with open(listing, "w", encoding="utf-8") as f:
                for p in parts:
                    f.write("file '" + p.replace("\\", "/").replace("'", "'\\''") + "'\n")
            out = os.path.join(tmp, name)
            ff.run(["-y", "-f", "concat", "-safe", "0", "-i", listing, *extra, out])
            return out

        joined_v = concat(videos, "bild.mp4", ["-c", "copy"])
        joined_a = concat(audios, "ton.wav", ["-c", "copy"])

        progress(0.96, "Lege Musik darunter …")
        length = total_frames / fps
        fade = min(2.0, length / 4)
        music = (f"[2:a]atrim=0:{length:.6f},asetpts=PTS-STARTPTS,aresample={RATE},"
                 f"afade=t=out:st={max(0.0, length - fade):.6f}:d={fade:.6f}[m]")
        if game_volume > 0:
            mix = (f"{music};[1:a]volume={game_volume:.2f}[g];"
                   f"[m][g]amix=inputs=2:duration=first:normalize=0[a]")
        else:
            mix = f"{music};[m]anull[a]"
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        ff.run(["-y", "-i", joined_v, "-i", joined_a, "-ss", f"{music_start:.6f}", "-i", music_path,
                "-filter_complex", mix, "-map", "0:v", "-map", "[a]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
                "-movflags", "+faststart", out_path])
        progress(1.0, "Fertig!")
        return out_path
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

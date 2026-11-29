"""Gesamtablauf: Kills gruppieren -> Musik analysieren -> planen -> rendern."""
import datetime
import os

from . import beats as beats_mod
from . import plan, render

LABELS = {1: "Kill", 2: "Doppelkill", 3: "Triple Kill", 4: "4K", 5: "ACE"}


def make_groups(kills, mode="auto", gap=6.0, only_headshots=False):
    """Kills (plan.Kill mit .headshot) zu Clips zusammenfassen."""
    if only_headshots:
        kills = [k for k in kills if getattr(k, "headshot", False)]
    return plan.group_kills(kills, mode, gap)


def label(group):
    return LABELS.get(len(group), f"{len(group)} Kills")


def music_start_for(analysis, use_drop, music_start, beat_step):
    """Wo der Song in der Montage beginnt (auf einem Beat)."""
    beats = analysis["beats"]
    if use_drop and analysis.get("drop") is not None:
        return beats_mod.start_for_drop(beats, analysis["drop"], beat_step=beat_step)
    return beats_mod.snap_start(beats, max(0.0, float(music_start or 0)))


def build(groups, durations, music, out_path, analysis=None, beat_step=1, use_drop=True,
          music_start=0.0, game_volume=0.3, progress=lambda f, m: None,
          cancel=lambda: False, log=print):
    """Montage aus Clips in der gegebenen Reihenfolge erstellen. -> Pfad der fertigen Datei"""
    progress(0.0, "Analysiere Song …")
    a = analysis or beats_mod.analyze(music)
    log(f"Song: {a['tempo']:.0f} BPM, {len(a['beats'])} Beats, {a['length']:.0f} s"
        + (f", Drop bei {a['drop']:.1f} s" if a.get("drop") is not None else ""))
    if not groups:
        raise RuntimeError("Keine Clips ausgewählt.")
    start = music_start_for(a, use_drop, music_start, beat_step)
    segments, total = plan.plan(groups, a["beats"], durations, music_start=start,
                                music_end=a["length"], beat_step=beat_step)
    if not segments:
        raise RuntimeError("Der Song ist zu kurz oder der Startpunkt zu spät.")
    used = sum(len(s.kills) for s in segments)
    log(f"{len(segments)} Clips mit {used} Kills, Länge {total:.1f} s")
    if len(segments) < len(groups):
        log(f"Hinweis: Nur {len(segments)} von {len(groups)} Clips passen in den Song. "
            "Nimm einen längeren Song oder einen früheren Startpunkt.")

    def sub(f, msg):
        progress(0.05 + 0.95 * f, msg)

    return render.render(segments, total, music, out_path, music_start=start,
                         game_volume=game_volume, progress=sub, cancel=cancel, log=log)


def output_name(out_dir):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return os.path.join(out_dir, f"Nachtschicht-Montage_{stamp}.mp4")

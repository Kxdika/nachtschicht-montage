"""Kills zu Clips gruppieren und so auf die Musik legen, dass jeder Schnitt
und jeder (erste) Kill eines Clips genau auf einem Beat sitzt."""
from bisect import bisect_left
from dataclasses import dataclass, field

MODES = {
    "auto": "Automatisch (Einzelkills und Multikills)",
    "single": "Jeder Kill einzeln",
    "multi": "Nur Multikills (ab 2 Kills)",
}


@dataclass
class Kill:
    video: str
    t: float               # Zeitpunkt in der Aufnahme (Sekunden)
    victim: str = ""
    headshot: bool = False


@dataclass
class Segment:
    video: str
    src_start: float       # Ausschnitt in der Aufnahme
    src_end: float
    out_start: float       # Lage in der fertigen Montage (Sekunden ab Musik-Start)
    out_end: float
    kills: list = field(default_factory=list)


def group_kills(kills, mode="auto", gap=6.0):
    """Kills derselben Aufnahme, die höchstens `gap` Sekunden auseinander liegen,
    bilden einen Multikill-Clip."""
    kills = sorted(kills, key=lambda k: (k.video, k.t))
    if mode == "single":
        return [[k] for k in kills]
    groups = []
    for k in kills:
        if groups and groups[-1][-1].video == k.video and k.t - groups[-1][-1].t <= gap:
            groups[-1].append(k)
        else:
            groups.append([k])
    if mode == "multi":
        groups = [g for g in groups if len(g) >= 2]
    return groups


def _next_beat(grid, t):
    i = bisect_left(grid, t - 1e-6)
    return grid[i] if i < len(grid) else None


def plan(groups, beats, durations, music_start=0.0, music_end=None,
         lead=1.2, tail=0.8, beat_step=1):
    """Clips auf das Beat-Raster legen.

    groups:    Liste von Kill-Gruppen (siehe group_kills)
    beats:     Beat-Zeitpunkte im Song (Sekunden)
    durations: {video: Länge der Aufnahme}
    lead/tail: mindestens so viel Vorlauf vor dem ersten und Nachlauf nach dem letzten Kill
    beat_step: 1 = Schnitt auf jedem Beat, 2 = auf jedem 2. Beat, …
    """
    grid = [b for b in beats if b >= music_start - 1e-6][::max(1, int(beat_step))]
    # Zeiten relativ zum Musik-Start rechnen: die Montage beginnt bei 0.
    grid = [b - music_start for b in grid]
    limit = (music_end - music_start) if music_end else float("inf")
    if len(grid) < 2:
        return [], 0.0

    segments = []
    cursor = 0.0
    for group in groups:
        first, last = group[0].t, group[-1].t
        video = group[0].video
        dur = durations[video]

        # Erster Kill auf den ersten Beat, vor dem genug Vorlauf bleibt.
        hit = _next_beat(grid, cursor + lead)
        if hit is None:
            break
        pre = hit - cursor
        if first - pre < 0:
            # Kill ganz am Anfang der Aufnahme: weniger Vorlauf, früherer Beat.
            options = [b for b in grid if cursor < b <= cursor + first]
            if not options:
                continue
            hit = options[-1]
            pre = hit - cursor

        # Ende auf einen Beat nach dem letzten Kill (+ Nachlauf).
        end = _next_beat(grid, hit + (last - first) + tail)
        if end is None:
            break
        src_end = first + (end - hit)
        if src_end > dur:
            options = [b for b in grid if hit + (last - first) + 0.2 <= b and first + (b - hit) <= dur]
            end = options[-1] if options else hit + (dur - first)
            src_end = first + (end - hit)
        if end > limit:
            break

        segments.append(Segment(video, first - pre, src_end, cursor, end, list(group)))
        cursor = end
    return segments, cursor

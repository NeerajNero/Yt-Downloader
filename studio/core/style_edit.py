"""Style edits: one source video + one song -> a finished short in a fixed style.

The first style, `bare_minimum`, was measured from a reference short: a slow
hook with the line appearing word by word, then eight close-ups cut on the
beat from the drop, then the same eight again with heavier effects.

Three steps, kept apart so the planning is testable without ffmpeg:

  analyse_source  decode small frames -> cut-free shots with brightness,
                  detail, motion and faces (cached next to the media)
  build_plan      pure: shots + beat grid + options -> a list of shots with
                  frame-exact lengths, effects, words and music placement
  render_plan     one ffmpeg pass per shot, then one pass that joins them and
                  adds text, dust, watermark and sound
"""

from __future__ import annotations

import math
import os
import random
import re
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import cutout, encoders
from .beats import effective_drop
from .captions import _ass_escape, _ass_time, subtitles_filter_path
from .errors import Cancelled
from .ffmpeg import Report, ShouldCancel, Tools
from .render import effects_filter

SHOTS_VERSION = 2
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)     # Windows: no console flash

STYLES: dict[str, dict] = {
    "bare_minimum": {
        "label": "Bare minimum",
        "hook_s": 5.2,            # length of a typed-text hook
        "hook_split": [0.7, 0.3], # share of the hook each hook shot gets
        "hook_speed": 0.6,
        "shots": 8,
        "passes": 2,              # the same shots again, heavier
        "cut_s": 0.7,             # the beat multiple closest to this is used
        "tail_s": 0.5,            # black at the end
        "end_card_s": 1.8,        # black at the end when it carries text
        "entries": ["slide_up", "blur", "slide_down", "blur", "spin", "slide_up", "blur", "slide_down"],
        "heavier": True,          # the second pass gets the stronger effects
    },
    # From a character short: three wide story shots with a stacked line, then six
    # shots on a 3-3-2-2-3-3 beat pattern, played twice exactly the same.
    "like_a_taxi": {
        "label": "Like a taxi",
        "hook_s": 4.5,
        "hook_split": [0.34, 0.48, 0.18],
        "hook_wide": True,        # places and silhouettes first, faces after the drop
        "hook_speed": 0.6,
        "shots": 6,
        "passes": 2,
        "cut_s": 1.0,
        "pattern": [3, 3, 2, 2, 3, 3],   # in pulses of about pulse_s
        "pulse_s": 0.37,
        "tail_s": 0.5,
        "end_card_s": 1.8,
        "entries": ["flash", "defocus", "dip", "flash", "dip", "defocus"],
        "mirror": ["2", "5"],     # these shots get the mirrored ghost halfway through
        "stacked": True,          # the hook lines stack, the last one stands alone on the last hook shot
        "heavier": False,
        "frame": True,
    },
    # From an emotional short: one spoken scene nearly untouched, then calm shots (core/scene_edit.py).
    "emotional": {
        "label": "Emotional",
        "scene": True,
        "hook_speed": 0.5,
        "shots": 5,
        "passes": 1,
        "cut_s": 1.05,
        "covers": 6,              # at most this many black stretches get another shot over them
        "tail_s": 0.8,
        "end_card_s": 2.2,
        "entries": ["defocus", "none", "none", "none", "none"],
    },
    # From a character short: a spoken scene (or typed text) that ends right on the drop, then fifteen different
    # close-ups, two of them half as long, each with its own camera move.
    "flashy": {
        "label": "Flashy edit",
        "scene": True,
        "typed_hook": True,       # also works without a spoken scene
        "scene_hold_s": 0.12,
        "covers": 6,
        "hook_s": 4.2,
        "hook_split": [0.55, 0.45],
        "hook_speed": 0.6,
        "shots": 15,
        "passes": 1,
        "cut_s": 0.65,
        "pattern": [2] * 7 + [1, 1] + [2] * 6,
        "pulse_s": 0.3225,
        "tail_s": 0.6,
        "end_card_s": 1.6,
        "sign_off": True,         # the end card shows the watermark when there is no end text
        "shatter": True,          # the last hook line glows and bursts on the drop
        "soft_frame": True,
        "entries": ["flash", "whip_l", "defocus", "whip_r", "none", "whip_l", "none", "none", "defocus", "flash", "none", "whip_r", "defocus", "flash", "none"],
        "moves": ["push", "push", "pull", "push", "pull", "push", "pull", "tilt", "push", "pull", "push", "push", "tilt", "push", "pull"],
        "heavier": False,
    },
}
MAX_DIALOGUE_HOOK_S = 9.0
FORMATS = {"square": (1080, 1080), "tall": (1080, 1244), "portrait": (1080, 1920)}

# ASS colours are &HBBGGRR.
KEY_COLOURS = ["&HFFB020", "&HFF50C0"]     # blue, purple
STACK_COLOUR = "&H1EF0FF"                  # yellow, the key line of a stacked hook
NEON_COLOUR = "&H3CFF46"                   # green, the last hook line of a flashy edit
SIGN_COLOUR = "&HE6FF5A"                   # teal, the name on the end card
PUNCH_COLOUR = "&H1818FF"                  # red, for the last line's key word
# One word at a time: every word its own colour, all bright enough to read on dark footage.
WORD_COLOURS = ["&H4DFF5C", "&HFFE63C", "&H3CF0FF", "&HFF5AD2", "&H3C96FF", "&HFFFFFF"]
_STOP = {"a", "an", "the", "and", "or", "of", "to", "in", "on", "it", "is", "my", "me", "i", "you", "your", "with",
         "that", "thats", "that's", "for", "at", "be", "was", "are", "this", "we", "he", "she", "they", "not", "no"}


# ---- source analysis ---------------------------------------------------------------

AN_W, AN_H, AN_FPS = 384, 216, 8


def _face_finder():
    """OpenCV's bundled face detectors, or None when OpenCV isn't installed."""
    try:
        import cv2
        dets = [cv2.CascadeClassifier(cv2.data.haarcascades + n)
                for n in ("haarcascade_frontalface_alt2.xml", "haarcascade_profileface.xml")]
        if any(d.empty() for d in dets):
            return None
    except Exception:  # noqa: BLE001 - optional: picking still works without faces
        return None

    def find(gray):
        """(centre x 0..1, centre y 0..1, height 0..1) of the largest face."""
        best = None
        for i, d in enumerate(dets):
            tries = [(gray, False)] if i == 0 else [(gray, False), (gray[:, ::-1].copy(), True)]
            for img, flipped in tries:
                for (x, y, w, h) in d.detectMultiScale(img, 1.1, 6, minSize=(36, 36)):
                    cx = (x + w / 2) / gray.shape[1]
                    cand = (1 - cx if flipped else cx, (y + h / 2) / gray.shape[0], h / gray.shape[0])
                    if best is None or cand[2] > best[2]:
                        best = cand
            if best:
                break
        return best
    return find


def analyse_source(src: Path, tools: Tools, report: Report, should_cancel: ShouldCancel,
                   trim: tuple[float, float] = (0.0, 0.0), span: tuple[float, float] | None = None) -> dict:
    """Cut-free shots of the source, or of `span` of it, with one sample row per 1/8 s."""
    import numpy as np

    duration = tools.probe_duration(src) or 0.0
    t0, length = (span[0], span[1] - span[0]) if span else (0.0, duration)
    crop = f"crop=iw*{1 - 2 * trim[0] / 100:.4f}:ih*{1 - 2 * trim[1] / 100:.4f}," if any(trim) else ""
    cmd = [tools.ffmpeg, "-v", "error", "-hwaccel", "auto", *(["-ss", f"{t0:.3f}", "-t", f"{length:.3f}"] if span else []), "-i", str(src), "-an", "-sn",
           "-vf", f"fps={AN_FPS},{crop}scale={AN_W}:{AN_H}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    find_face = _face_finder()
    size = AN_W * AN_H * 3
    rows, cuts, prev, prev_hist = [], [], None, None
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    try:
        i = 0
        while True:
            buf = proc.stdout.read(size)  # type: ignore[union-attr]
            if len(buf) < size:
                break
            if should_cancel():
                raise Cancelled()
            rgb = np.frombuffer(buf, np.uint8).reshape(AN_H, AN_W, 3)
            gray = (rgb @ np.array([0.299, 0.587, 0.114])).astype(np.float32)
            hist = np.histogram(gray, 32, (0, 256))[0] / gray.size
            motion = 0.0 if prev is None else float(np.abs(gray - prev).mean())
            hdiff = 0.0 if prev_hist is None else float(np.abs(hist - prev_hist).sum() / 2)
            if prev is not None and motion > 14 and (hdiff > 0.25 or motion > 38):
                cuts.append(i)
            detail = float(np.abs(np.diff(gray, axis=0)).mean() + np.abs(np.diff(gray, axis=1)).mean())
            face = find_face(gray.astype(np.uint8)) if find_face and i % 2 == 0 else None
            rows.append([round(float(gray.mean()), 1), round(float(gray.std()), 1), round(detail, 2), round(motion, 2),
                         [round(v, 3) for v in face] if face else None,
                         round(float((gray < 3).mean()), 2)])
            prev, prev_hist = gray, hist
            i += 1
            if length and i % 40 == 0:
                report(min(i / AN_FPS / length * 100, 99), "looking for good shots")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    if not rows:
        raise RuntimeError("Could not read any picture from this video.")
    bounds = [0, *sorted({*cuts, *_soft_cuts([r[3] for r in rows])}), len(rows)]
    shots = [{"start": round(t0 + a / AN_FPS, 3), "end": round(t0 + b / AN_FPS, 3), "rows": rows[a:b]}
             for a, b in zip(bounds, bounds[1:]) if b - a >= 4]
    return {"version": SHOTS_VERSION, "src": None, "duration": duration, "trim": list(trim), "span": list(span) if span else None,
            "faces": find_face is not None, "shots": shots}


def _soft_cuts(motion: list[float]) -> list[int]:
    """Cuts between similar-looking shots: one step that jumps far above the steps around it."""
    out = []
    for i in range(1, len(motion)):
        near = sorted([*motion[max(1, i - 5):i], *motion[i + 1:i + 6]])
        if near and motion[i] > 7 and motion[i] > 2.6 * near[len(near) // 2] + 2:
            out.append(i)
    return out


# ---- picking (pure) ----------------------------------------------------------------

EDGE_S = 0.15     # stay this far from a cut: the analysis only knows it to 1/8 s


def windows(shots: list[dict], length: float, tags: list[dict] | None = None, wide: bool = False) -> list[dict]:
    """The best window of `length` seconds in every shot that can hold one, scored."""
    out = []
    n = max(2, math.ceil(length * AN_FPS))
    total = shots[-1]["end"] if shots else 0.0
    for si, sh in enumerate(shots):
        a, b = sh["start"] + EDGE_S, sh["end"] - EDGE_S
        if b - a < length:
            continue
        best = None
        for k in range(0, max(1, len(sh["rows"]) - n + 1)):
            start = sh["start"] + k / AN_FPS
            start = min(max(start, a), b - length)
            rows = sh["rows"][k:k + n]
            lum = sum(r[0] for r in rows) / len(rows)
            std = sum(r[1] for r in rows) / len(rows)
            detail = sum(r[2] for r in rows) / len(rows)
            motion = sum(r[3] for r in rows[1:]) / max(1, len(rows) - 1)
            faces = [r[4] for r in rows if r[4]]
            face = max((f[2] for f in faces), default=0.0)
            if lum < 14 or lum > 225 or std < 16:
                continue          # black, white or empty
            if rows[len(rows) // 2][5] > 0.6 and not faces:
                continue          # a logo or rating card on pure black
            mid = (start + length / 2)
            tag = next((t for t in tags or [] if t["start"] <= mid < t["end"]), None)
            if tag and tag.get("kind") == "menu":
                continue
            score = min(std, 60) / 60 + min(detail, 14) / 28 + min(motion, 8) / 16
            score -= max(0.0, 34 - lum) / 25 + max(0.0, motion - 14) / 14
            # one lone hit is often a false one, so it counts for less
            seen = min(1.0, 2 * len(faces) / len(rows))     # share of the window the face is found in
            closeness = (min(face, 0.6) * 5 + 0.4) * seen if len(faces) > 1 else min(face, 0.6) * 1.5
            score += -closeness if wide else closeness
            if wide:              # dark places carry the text better than bright skies
                score -= max(0.0, lum - 60) / 30
            if not faces and total < 400 and start > total * 0.8:
                score -= 1.0      # trailers end on logos and store cards
            if tag:
                score += (2.0 if tag.get("closeup") else 0) + (0.6 if tag.get("kind") in ("medium", "cutscene") else 0)
            if best is None or score > best["score"]:
                xs = sorted(f[0] for f in faces)
                ys = sorted(f[1] for f in faces)
                best = {"shot": si, "start": round(start, 3), "score": round(score, 3), "lum": round(lum, 1),
                        "face": round(face, 3) if len(faces) > 1 else 0.0, "cx": xs[len(xs) // 2] if xs else 0.5, "cy": ys[len(ys) // 2] if ys else 0.5}
        if best:
            out.append(best)
    return out


def pick(cands: list[dict], count: int, seed: int = 0, avoid: set[int] | None = None) -> list[dict]:
    """The `count` best windows; a different seed trades some for the runners-up.
    Falls back to repeats when the source has too few shots."""
    if not cands:
        raise RuntimeError("Couldn't find enough clear shots in this video. Try a longer one.")
    pool = [c for c in cands if c["shot"] not in (avoid or set())] or cands
    rng = random.Random(seed)
    spread = 0.0 if seed == 0 else 1.2
    ranked = sorted(pool, key=lambda c: -(c["score"] + rng.uniform(0, spread)))
    chosen = ranked[:count]
    while len(chosen) < count:
        chosen.append(chosen[len(chosen) % len(ranked)])
    if seed:
        rng.shuffle(chosen)
    else:
        chosen = sorted(chosen, key=lambda c: c["start"])
    return chosen


def _swap(analysis: dict, current: dict, start: float | None, length: float) -> dict:
    """`current`, or the moment the user picked instead: framed on its face, moved off a cut when it can be."""
    if start is None:
        return current
    end = analysis.get("duration") or (analysis["shots"][-1]["end"] if analysis["shots"] else start + length)
    start = max(0.0, min(float(start), end - length))
    home = next((s for s in analysis["shots"] if s["start"] <= start + 0.01 < s["end"]), None)
    if home and home["end"] - home["start"] >= length + 2 * EDGE_S:
        start = min(max(start, home["start"] + EDGE_S), home["end"] - EDGE_S - length)
    rows = [r for s in analysis["shots"] for i, r in enumerate(s["rows"]) if start <= s["start"] + i / AN_FPS <= start + length]
    faces = [r[4] for r in rows if r[4]]
    mid = len(faces) // 2
    return {"start": round(start, 3), "lum": sum(r[0] for r in rows) / len(rows) if rows else 60,
            "cx": sorted(f[0] for f in faces)[mid] if faces else 0.5, "cy": sorted(f[1] for f in faces)[mid] if faces else 0.5,
            "face": max(f[2] for f in faces) if len(faces) > 1 else 0.0}


def slots(plan: dict) -> list[dict]:
    """The edit's different shots in order, for the swap row in the app."""
    out: dict[str, dict] = {}
    for s in plan["shots"]:
        out.setdefault(s["slot"], {"slot": s["slot"], "start": s["start"], "length": round(s["frames"] / plan["fps"] * s["speed"], 3)})
    return list(out.values())


def grab_frame(src: Path, t: float, out: Path, tools: Tools, height: int = 180) -> bool:
    """One small still at `t` seconds. False when there is no picture there."""
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f"{out.stem}.part.jpg")
    subprocess.run([tools.ffmpeg, "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", "-vf", f"scale=-2:{height}",
                    "-q:v", "4", str(part)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW, timeout=60)
    if not part.is_file():
        return False
    part.replace(out)
    return True


def cut_times(grid: dict | None, anchor: float, count: int, target: float) -> tuple[list[float], int]:
    """`count` + 1 track times from `anchor`, every k-th beat, k chosen so the gap is nearest `target`."""
    beats = [float(b) for b in (grid or {}).get("beats") or []]
    if len(beats) < 8:
        return [anchor + i * target for i in range(count + 1)], 0
    gaps = sorted(b - a for a, b in zip(beats, beats[1:]))
    period = gaps[len(gaps) // 2]
    k = min((1, 2, 3, 4), key=lambda n: (abs(math.log(n * period / target)), n))
    i0 = min(range(len(beats)), key=lambda i: abs(beats[i] - anchor))
    out = []
    for i in range(count + 1):
        j = i0 + i * k
        out.append(beats[j] if j < len(beats) else beats[-1] + (j - len(beats) + 1) * period)
    return out, k


def pattern_times(grid: dict | None, anchor: float, pattern: list[int], passes: int, pulse: float) -> list[float]:
    """Cut times on a repeating rhythm counted in pulses: beats, half beats or double beats, whichever is nearest `pulse`."""
    beats = [float(b) for b in (grid or {}).get("beats") or []]
    steps = [0]
    for n in pattern * passes:
        steps.append(steps[-1] + n)
    if len(beats) < 8:
        return [anchor + n * pulse for n in steps]
    gaps = sorted(b - a for a, b in zip(beats, beats[1:]))
    period = gaps[len(gaps) // 2]
    per_beat = min((0.5, 1, 2), key=lambda m: abs(math.log(period / m / pulse)))
    i0 = min(range(len(beats)), key=lambda i: abs(beats[i] - anchor))

    def at(x: float) -> float:
        i = int(x)
        a = beats[i] if i < len(beats) else beats[-1] + (i - len(beats) + 1) * period
        b = beats[i + 1] if i + 1 < len(beats) else a + period
        return a + (b - a) * (x - i)
    return [at(i0 + n / per_beat) for n in steps]


def music_anchor(grid: dict | None, hook: float) -> tuple[float, str]:
    """The track time that lands at the end of the hook: the drop, or a later downbeat when it comes too early."""
    drop = effective_drop(grid)
    if drop is not None and drop >= hook - 1.5:
        return drop, "drop"
    beats = [float(b) for b in (grid or {}).get("downbeats") or (grid or {}).get("beats") or []]
    later = [b for b in beats if b >= hook]
    if later:
        return later[0], "downbeat"
    return (drop, "drop") if drop is not None else (hook, "start")


def parse_lines(text: str | None) -> list[list[dict]]:
    """'a *ring* with my name / that's the *bare minimum*' -> lines of {"w", "key"}."""
    lines = []
    for raw in re.split(r"[\n/]+", text or ""):
        words, on = [], False
        for tok in raw.split():
            starts, ends = tok.startswith("*"), tok.rstrip(".,!?").endswith("*") and len(tok) > 1
            on = on or starts
            w = tok.replace("*", "")
            if w:
                words.append({"w": w, "key": on})
            if ends:
                on = False
        if words:
            lines.append(words)
    return lines


def colour_words(lines: list[list[dict]]) -> list[list[dict]]:
    """Give key words a colour; with none marked, the longest real word of each line is the key word."""
    n = 0
    for li, line in enumerate(lines):
        if not any(w["key"] for w in line):
            real = [w for w in line if re.sub(r"\W", "", w["w"]).lower() not in _STOP and len(w["w"]) > 2]
            if real:
                max(real, key=lambda w: len(w["w"]))["key"] = True
        for w in line:
            w["colour"] = None
            if w["key"]:
                if li == len(lines) - 1 and len(lines) > 1:
                    w["colour"] = PUNCH_COLOUR
                else:
                    w["colour"] = KEY_COLOURS[n % len(KEY_COLOURS)]
                    n += 1
    return lines


def _typed_words(lines: list[list[dict]], spans: list[tuple[float, float]]) -> list[dict]:
    """Spread each line's words over the first 60 % of its span."""
    out = []
    for line, (a, b) in zip(lines, spans):
        lead = min(0.5, (b - a) * 0.15)
        step = min(0.42, (b - a) * 0.6 / max(len(line), 1))
        out.append({"start": a, "end": b, "words": [{**w, "s": round(a + lead + i * step, 3)} for i, w in enumerate(line)]})
    return out


def _spoken_words(words: list[dict], start: float, end: float) -> list[dict]:
    """Transcript words inside the hook as lines of at most five, timed to the voice."""
    ws = [w for w in words if start - 0.05 <= w["s"] < end and str(w.get("w", "")).strip()]
    groups: list[list[dict]] = []
    for w in ws:
        g = groups[-1] if groups else None
        if g is None or len(g) >= 5 or w["s"] - g[-1]["e"] > 0.7 or str(g[-1]["w"])[-1:] in ".!?":
            groups.append([])
        groups[-1].append(w)
    if len(groups) > 1 and len(groups[-1]) == 1 and groups[-1][0]["s"] - groups[-2][-1]["e"] <= 0.7 and str(groups[-2][-1]["w"])[-1:] not in ".!?":
        groups[-2].extend(groups[-1])     # don't leave the last word alone on screen
        groups.pop()
    lines = colour_words([[{"w": str(w["w"]).strip(), "key": False} for w in g] for g in groups])
    out = []
    for i, (g, line) in enumerate(zip(groups, lines)):
        stop = groups[i + 1][0]["s"] if i + 1 < len(groups) else end
        out.append({"start": max(0.0, g[0]["s"] - start), "end": stop - start,
                    "words": [{**x, "s": round(max(0.0, w["s"] - start), 3)} for w, x in zip(g, line)]})
    return out


def build_plan(analysis: dict, grid: dict | None, style: str = "bare_minimum", fps: float = 60.0, seed: int = 0,
               text: str | None = None, dialogue: dict | None = None, words: list[dict] | None = None,
               tags: list[dict] | None = None, src_fps: float | None = None, look: str = "dark", text_style: str = "line",
               text_pos: str = "middle", cut_text: str | None = None, end_text: str | None = None,
               picks: dict[str, float] | None = None, story: dict | None = None) -> dict:
    """Everything the renderer needs. `story` = scene_edit.lay_out of the user's own moments, with their "shots", "pieces" and
    "title", as the hook. `dialogue` = {"start", "end"} in source
    seconds makes that moment (picture and voice) the hook; otherwise `text`
    is shown over two slow shots."""
    st = STYLES[style]
    slow_mo = max(st["hook_speed"], min(1.0, 24 / src_fps)) if src_fps else st["hook_speed"]   # keep 24 real frames a second
    if story:
        hook = story["frames"] / fps
    elif dialogue:
        d0 = max(0.0, float(dialogue["start"]) - 0.25)
        d1 = min(float(dialogue["end"]) + 0.35, analysis.get("duration") or 1e9, d0 + MAX_DIALOGUE_HOOK_S)
        hook = d1 - d0
    else:
        hook = st["hook_s"]
    hook_f = round(hook * fps)
    hook = hook_f / fps
    anchor, anchored_on = music_anchor(grid, hook)
    total_cuts = st["shots"] * st["passes"]
    if st.get("pattern"):
        times, k = pattern_times(grid, anchor, st["pattern"], st["passes"], st["pulse_s"]), 0
    else:
        times, k = cut_times(grid, anchor, total_cuts, st["cut_s"])
    frames = [hook_f + round((t - times[0]) * fps) for t in times]
    anchor = times[0]
    longest = max(b - a for a, b in zip(frames, frames[1:])) / fps

    cands = windows(analysis["shots"], longest + 0.02, tags)
    shots: list[dict] = []
    used: set[int] = set()
    if story:
        shots = [dict(s) for s in story["shots"]]
        used = {i for i, sh in enumerate(analysis["shots"]) if any(sh["start"] < p["end"] and sh["end"] > p["start"] for p in story["pieces"])}
    elif dialogue:
        near = [r[4] for sh in analysis["shots"] for i, r in enumerate(sh["rows"])
                if r[4] and d0 <= sh["start"] + i / AN_FPS <= d1]
        cx = sorted(f[0] for f in near)[len(near) // 2] if near else 0.5
        shots.append({"start": round(d0, 3), "frames": hook_f, "speed": 1.0, "cx": cx, "cy": 0.5, "lum": 60, "part": "hook", "entry": "none", "slot": "line"})
        used = {i for i, sh in enumerate(analysis["shots"]) if sh["start"] < d1 and sh["end"] > d0}
    else:
        ends = [round(hook_f * sum(st["hook_split"][:i + 1])) for i in range(len(st["hook_split"]))]
        lens = [b - a for a, b in zip([0, *ends], ends)]
        wide = bool(st.get("hook_wide"))
        firsts: list[dict] = []
        if wide:       # one search, so the story shots play in source order
            firsts = pick(windows(analysis["shots"], max(lens) / fps * slow_mo, tags, wide=True) or cands, len(lens), seed)
        else:
            for i, n in enumerate(lens):
                fit = windows(analysis["shots"], n / fps * slow_mo, tags) or cands
                firsts += pick(fit, 1, seed + i if seed else 0, {c["shot"] for c in firsts})
        used = {c["shot"] for c in firsts}
        for i, (c, n) in enumerate(zip(firsts, lens)):
            slot = f"hook{i + 1}"
            c = _swap(analysis, c, (picks or {}).get(slot), n / fps * slow_mo)
            shots.append({**{x: c[x] for x in ("start", "cx", "cy", "lum", "face")}, "frames": n, "speed": slow_mo,
                          "part": "hook", "entry": "none", "slot": slot})
    # each slot's length over both passes; short slots also take shots too brief for the long ones
    need = [max(frames[j + 1] - frames[j] for j in range(i, total_cuts, st["shots"])) / fps for i in range(st["shots"])]
    brief = [i for i, n in enumerate(need) if n < longest * 0.8]
    chosen: list[dict] = [{}] * st["shots"]
    for group, options in (([i for i in range(st["shots"]) if i not in brief], cands),
                           (brief, windows(analysis["shots"], max(need[i] for i in brief) + 0.02, tags) if brief else [])):
        if not group:
            continue
        free = {c["shot"] for c in options} - used
        found = pick(options or cands, len(group), seed, used if len(free) >= len(group) else None)
        used = used | {c["shot"] for c in found}
        # a mirrored ghost needs a face to double, so those slots choose first
        mirrored = [i for i in group if str(i + 1) in st.get("mirror", ())]
        best = sorted(found, key=lambda c: -c["face"])[:len(mirrored)]
        rest = [c for c in found if not any(c is m for m in best)]
        for i in group:
            chosen[i] = (best if i in mirrored else rest).pop(0)
    chosen = [_swap(analysis, c, (picks or {}).get(str(i + 1)), need[i]) for i, c in enumerate(chosen)]
    for i in range(total_cuts):
        c = chosen[i % st["shots"]]
        shots.append({**{x: c[x] for x in ("start", "cx", "cy", "lum", "face")}, "frames": frames[i + 1] - frames[i], "speed": 1.0,
                      "part": "heavy" if st["heavier"] and i >= st["shots"] else "clean", "entry": st["entries"][i % len(st["entries"])], "variant": i % 4,
                      "slot": str(i % st["shots"] + 1), "move": st["moves"][i % len(st["moves"])] if st.get("moves") else None, "mirror": str(i % st["shots"] + 1) in st.get("mirror", ())})
    for a, b in zip(shots, shots[1:]):
        a["exit"] = b["entry"] if b["entry"] in EXITS and a["part"] != "scene" else "none"
    shots[-1]["exit"] = "none"

    if story:
        captions = story["captions"]
    elif dialogue:
        captions = _spoken_words(words or [], d0, d0 + hook) if not text else \
            _typed_words(colour_words(parse_lines(text)), _spans(parse_lines(text), 0.0, hook))
    elif st.get("stacked") and text_style == "line":
        captions = _stacked(parse_lines(text), sum(s["frames"] for s in shots[:len(lens) - 1]) / fps, hook)
    else:
        lines = colour_words(parse_lines(text))
        split = shots[0]["frames"] / fps
        spans = [(0.0, split), (split, hook)] if len(lines) == 2 else _spans(lines, 0.0, hook)
        captions = _typed_words(lines, spans)
    if text_style == "word":
        captions = one_word_at_a_time(captions)
    end_s = frames[-1] / fps
    shatter = _shatter_line(captions, hook) if st.get("shatter") else None
    captions += _cut_captions(cut_text, [f / fps for f in frames])
    tail_f = round(st["end_card_s" if parse_lines((end_text or "").replace("/", " ")) else "tail_s"] * fps)
    end_lines = colour_words(parse_lines((end_text or "").replace("/", " ")))
    if end_lines:
        words_ = [{**w, "colour": SIGN_COLOUR} for w in end_lines[0]] if st.get("sign_off") else end_lines[0]
        captions.append({"start": end_s + 0.1, "end": end_s + tail_f / fps, "words": [{**w, "s": end_s + 0.1} for w in words_], "centre": True})
    for sh in shots:
        sh["look"] = look
        sh["frame"] = bool(st.get("frame")) and sh["part"] != "scene"
    seek = anchor - hook
    return {"style": style, "fps": fps, "seed": seed, "shots": shots, "captions": captions, "text_pos": text_pos, "hook_s": round(hook, 3),
            "tail_frames": tail_f, "total_s": round((frames[-1] + tail_f) / fps, 3), "beats_per_cut": k,
            "music": {"seek_s": round(max(0.0, seek), 3), "delay_s": round(max(0.0, -seek), 3), "anchored_on": anchored_on},
            "dialogue": story["dialogue"] if story else {"start": round(d0, 3)} if dialogue else None, "title": story["title"] if story else None, "shatter": shatter, "soft_frame": bool(st.get("soft_frame"))}


def _shatter_line(captions: list[dict], drop: float) -> dict | None:
    """Turn the last line before the drop neon and keep it up until then; its letters fly apart on the drop."""
    if not captions:
        return None
    last = captions[-1]
    last["end"] = drop
    for w in last["words"]:
        w["colour"] = NEON_COLOUR
    return {"text": " ".join(w["w"] for w in last["words"]), "at": round(drop, 3), "size": last.get("size", 1)}


def _stacked(lines: list[list[dict]], turn: float, hook: float) -> list[dict]:
    """The lines build up under each other, marked ones bigger and yellow; the last line stands alone from `turn`."""
    if not lines:
        return []
    stack, alone = (lines[:-1], lines[-1]) if len(lines) > 1 else (lines, None)
    if not any(w["key"] for ln in lines for w in ln) and len(stack) > 1:
        for w in stack[-1]:
            w["key"] = True
    end = turn if alone else hook
    words = [{**w, "br": li > 0 and i == 0} for li, ln in enumerate(stack) for i, w in enumerate(ln)]
    lead = min(0.7, end * 0.2)
    step = min(0.42, (end - lead) * 0.6 / len(words))
    out = [{"start": 0.0, "end": end, "words": [{**w, "s": round(lead + i * step, 3)} for i, w in enumerate(words)]}]
    if alone:
        out.append({"start": turn, "end": hook, "words": [{**w, "s": round(turn + 0.05, 3)} for w in alone]})
    for line in out:
        for w in line["words"]:
            w["w"] = w["w"].upper()
            w["colour"] = STACK_COLOUR if w["key"] else None
            w["scale"] = 1.0 if w["key"] else 0.8
    return out


def one_word_at_a_time(captions: list[dict]) -> list[dict]:
    """Each word alone on screen until the next one, in changing colours."""
    out = []
    for line in captions:
        ws = line["words"]
        for w, nxt in zip(ws, [*ws[1:], None]):
            # the last word doesn't linger through a long pause
            stop = nxt["s"] if nxt else min(line["end"], w["s"] + 0.9)
            out.append({"start": w["s"], "end": stop, "pop": True,
                        "words": [{**w, "colour": WORD_COLOURS[len(out) % len(WORD_COLOURS)]}]})
    return out


def _cut_captions(text: str | None, cuts: list[float]) -> list[dict]:
    """One row of text per group of beat cuts, changing exactly on a cut."""
    lines = colour_words([ln for row in (text or "").splitlines() for ln in parse_lines(row.replace("/", " "))])
    n = len(cuts) - 1
    out = []
    for i, line in enumerate(lines[:n]):
        a, b = cuts[i * n // len(lines[:n])], cuts[(i + 1) * n // len(lines[:n])]
        out.append({"start": a, "end": b, "words": [{**w, "s": a} for w in line], "pop": True, "cut": True})
    return out


def _spans(lines: list, a: float, b: float) -> list[tuple[float, float]]:
    n = max(len(lines), 1)
    return [(a + (b - a) * i / n, a + (b - a) * (i + 1) / n) for i in range(len(lines))]


# ---- filters -----------------------------------------------------------------------

GRADE = ("eq=saturation=0.36:contrast=1.1:gamma={gamma:.3f},"
         "colorbalance=rs=-0.05:gs=0.025:bs=0.015:rm=-0.02:gm=0.02:bm=0.01")
# RGB from here on: the glow is a screen blend, which turns YUV chroma pink
GRADE_COOL = ("eq=saturation=0.92:contrast=1.2:gamma={gamma:.3f},"
              "colorbalance=rs=-0.07:gs=0.02:bs=0.05:rh=0.05:bh=-0.05")     # teal shadows, warm skin
GRADE_FADED = ("eq=saturation=0.34:contrast=1.04:gamma={gamma:.3f},"
               "colorbalance=rs=0.035:gs=-0.012:rm=0.05:gm=-0.015:bm=0.01:rh=0.03,format=gbrp,"
               "curves=master='0/0.035 0.25/0.2 0.6/0.52 1/0.9'")     # nearly grey, rose-brown, lifted blacks
GRADE_COLOUR = "eq=saturation=1.18:contrast=1.08:gamma={gamma:.3f},format=gbrp"
GRADE_STEEL = ("eq=saturation=0.4:contrast=1.16:gamma={gamma:.3f},"
               "colorbalance=rs=-0.07:gs=0.015:bs=0.045:rm=-0.045:gm=0.01:bm=0.03,unsharp=13:13:0.55:3:3:0,format=gbrp")   # cold, hard detail
EXITS = ("spin", "dip", "defocus", "whip_l", "whip_r")      # entries the shot before already moves into
WHIP_S = 0.15
ENTRY_S = 0.17
SPIN_S = 0.20


def framing(shot: dict, ar: float, fps: float, trim: tuple[float, float] = (0.0, 0.0)) -> list[str]:
    """The filters that put a shot on the edit's clock and crop it to the frame: everything before the effects."""
    length, still = shot["frames"] / fps, shot["part"] in ("scene", "calm")
    # small faces are brought closer, up to 1.7x, so cuts read as close-ups
    face = float(shot.get("face") or 0)
    tight = max(1.0, min(1.2 if still else 1.7, 0.42 / face)) if face else 1.0
    pre = []
    if trim[0] or trim[1]:
        pre.append(f"crop=iw*{1 - 2 * trim[0] / 100:.4f}:ih*{1 - 2 * trim[1] / 100:.4f}")
    if shot["part"] == "scene":       # stays on the source's clock, frame for frame with scene_edit.exact_cuts
        pre.append(f"fps={fps:.4f}:start_time=0:round=up")
    else:
        pre += [f"setpts=(PTS-STARTPTS)/{float(shot.get('speed', 1.0)):.4f}", f"fps={fps:.4f}"]
    pre.append(f"tpad=stop_mode=clone:stop_duration={length:.3f}")
    pre.append(f"crop=w=min(iw\\,ih*{ar:.5f})/{tight:.3f}:h=min(ih\\,iw/{ar:.5f})/{tight:.3f}"
               f":x=max(0\\,min(iw-ow\\,iw*{shot['cx']:.3f}-ow/2)):y=max(0\\,min(ih-oh\\,ih*{shot['cy']:.3f}-oh/2))")
    return pre


def shot_filter(shot: dict, w: int, h: int, fps: float, trim: tuple[float, float] = (0.0, 0.0)) -> str:
    """The -filter_complex for one shot: [0:v] in, [v] out."""
    n = shot["frames"]
    length = n / fps
    heavy = shot["part"] == "heavy"
    hook = shot["part"] == "hook"
    still = shot["part"] in ("scene", "calm")      # no punch on the cut, a slower push in
    ar = w / h
    over = 1.5            # zoompan moves in whole input pixels: feed it a bigger picture
    iw, ih = round(w * over / 2) * 2, round(h * over / 2) * 2
    pre = framing(shot, ar, fps, trim)
    pre.append(f"scale={iw}:{ih}:flags=bicubic,setsar=1")
    # slow push in, plus a quick settle at the start of a beat shot
    t = f"on/{fps:.4f}"
    move = shot.get("move")
    push = min(0.1, 0.022 * length) if still else 0.12 if hook else 0.05
    z = f"1.02+{push:.3f}*{t}/{length:.4f}" + ("" if hook or still else f"+{0.16 if heavy else 0.09:.2f}*exp(-{t}*13)")
    if move == "pull":        # starts close and settles back
        z = f"1.02+0.3*exp(-{t}*7)+0.05*{t}/{length:.4f}"
    elif move:                # closes in, then lunges in the last frames
        base = 1.2 if move == "tilt" else 1.03
        z = f"{base}+0.1*{t}/{length:.4f}+0.3*pow(max(0,({t}-{length - 0.13:.4f})/0.13),2)"
    pre.append(f"zoompan=z='{z}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':fps={fps:.4f}:s={w}x{h}")
    gamma = max(1.0, min(1.7, (70 / max(float(shot.get("lum") or 60), 12)) ** 0.55))
    colour = shot.get("look") == "colour"
    cool = shot.get("look") == "cool"
    faded = shot.get("look") == "faded"
    steel = shot.get("look") == "steel"
    grade = GRADE_COLOUR if colour else GRADE_COOL if cool else GRADE_FADED if faded else GRADE_STEEL if steel else GRADE
    pre.append(grade.format(gamma=min(gamma, 1.25) if colour or cool or faded or steel else gamma))
    chain = ",".join(pre) + effects_filter({"glow": (26 if heavy else 14) if colour else (34 if heavy or cool else 24), "sharpen": 18}, w, h) + f",vignette=angle={0.4 if colour or cool else 0.55}"

    if heavy:
        big, small = max(4, round(w * 0.016)), max(1, round(w * 0.003))
        chain += (f",format=gbrp,rgbashift=rh={big}:bh=-{big}:enable='lt(t,0.17)'"
                  f",rgbashift=rh={small}:bh=-{small}:enable='gte(t,0.17)'")
        v = shot.get("variant", 0)
        late = f"gte(t,{max(0.2, length - 0.2):.3f})"
        if v in (0, 2):      # teal wash before the cut
            chain += f",colorchannelmixer=rr=0.05:gr=0.05:gg=0.75:gb=0.15:br=0.05:bg=0.5:bb=0.45:enable='{late}'"
        if v == 1:           # burnt warm flash in
            chain += ",colorchannelmixer=rr=1.5:gg=1.25:bb=0.7:enable='lt(t,0.12)'"
        if v == 3:           # overexposed flash in
            chain += ",colorchannelmixer=rr=1.8:gg=1.9:bb=1.6:enable='lt(t,0.1)'"
    chain += ",format=yuv420p"

    if move == "tilt":        # leans over on the cut and rights itself
        side = 1 if shot["slot"] in ("8", "9") else -1
        chain += f",rotate=a='{side}*(0.045+0.11*exp(-t*9))':c=black"

    entry, d = shot.get("entry", "none"), ENTRY_S
    s1, s2 = w * 0.022, w * 0.009
    graph = f"[0:v]{chain}"
    if shot.get("mirror"):
        # halfway through, a mirrored grey ghost fades in over the picture and stays until the cut
        a = length * 0.3
        graph += (f"[ma];[ma]split[m0][m1];[m1]hflip,hue=s=0,format=yuva420p,colorchannelmixer=aa=0.5,"
                  f"fade=t=in:st={a:.3f}:d={length * 0.2:.3f}:alpha=1[mg];[m0][mg]overlay=0:0,format=yuv420p")
    whip_in, whip_out = (e if e in ("whip_l", "whip_r") else None for e in (entry, shot.get("exit")))
    if whip_in or whip_out:   # a fast pan: the picture runs off one side with its mirror image behind it
        sign = {"whip_l": 1, "whip_r": -1}
        x = "iw/3" + (f"-{sign[whip_in] * 0.85:.2f}*iw/3*pow(max(0,1-t/{WHIP_S}),3)" if whip_in else "") \
            + (f"+{sign[whip_out] * 0.85:.2f}*iw/3*pow(max(0,(t-{length - WHIP_S:.4f})/{WHIP_S}),3)" if whip_out else "")
        graph += (f"[wa];[wa]split=3[w0][w1][w2];[w0]hflip[wl];[w2]hflip[wr];[wl][w1][wr]hstack=3,crop=w=iw/3:h=ih:x='{x.replace('+-', '-').replace('--', '+')}':y=0")
        spans = [(0.05, 0, 0.05), (0.022, 0.05, 0.1), (0.008, 0.1, 0.15)] if whip_in else []
        spans += [(0.008, length - 0.13, length - 0.08), (0.028, length - 0.08, length + 1)] if whip_out else []
        for sigma, t0, t1 in spans:
            graph += f",gblur=sigma={w * sigma:.1f}:sigmaV=1:enable='gte(t,{t0:.4f})*lt(t,{t1:.4f})'"
    if entry in ("flash", "dip", "defocus"):
        for sigma, t0, t1 in ((w * 0.026, 0, 0.09), (w * 0.013, 0.09, 0.17), (w * 0.005, 0.17, 0.25)):
            graph += f",gblur=sigma={sigma:.1f}:enable='gte(t,{t0})*lt(t,{t1})'"
    if entry == "flash":
        graph += ",fade=t=in:st=0.035:d=0.2:color=white"
    if entry == "dip":      # comes back overexposed and a little pink
        graph += ",fade=t=in:st=0:d=0.2:color=0x5C484A"
    if entry in ("blur", "slide_up", "slide_down"):
        graph += f",gblur=sigma={s1:.1f}:enable='lt(t,{d * 0.45:.3f})',gblur=sigma={s2:.1f}:enable='between(t,{d * 0.45:.3f},{d:.3f})'"
        graph += f",fade=t=in:st=0:d={d * 0.8:.3f}"
    if entry in ("slide_up", "slide_down"):
        sign = "" if entry == "slide_up" else "-"
        graph += (f"[pic];color=c=black:s={w}x{h}:r={fps:.4f}:d={length + 0.2:.3f}[bg];"
                  f"[bg][pic]overlay=x=0:y='{sign}if(lt(t,{d}),H*pow(1-t/{d},2),0)':shortest=1")
    if entry == "spin":
        graph += (f",gblur=sigma={s1:.1f}:enable='lt(t,{SPIN_S * 0.4:.3f})'"
                  f",rotate=a='if(lt(t,{SPIN_S}),-1.9*pow(1-t/{SPIN_S},2),0)':c=0xE8E8E8:enable='lt(t,{SPIN_S})'")
    if shot.get("exit") == "spin":
        a = length - SPIN_S
        graph += (f",rotate=a='if(gt(t,{a:.3f}),1.6*pow((t-{a:.3f})/{SPIN_S},2),0)':c=0xB0B0B0:enable='gt(t,{a:.3f})'"
                  f",gblur=sigma={s2:.1f}:enable='gt(t,{length - SPIN_S * 0.4:.3f})'")
    elif shot.get("exit") == "dip":
        graph += f",fade=t=out:st={length - 0.22:.3f}:d=0.21"
    elif shot.get("exit") == "defocus":
        graph += (f",gblur=sigma={w * 0.007:.1f}:enable='gte(t,{length - 0.16:.3f})*lt(t,{length - 0.08:.3f})'"
                  f",gblur=sigma={w * 0.02:.1f}:enable='gte(t,{length - 0.08:.3f})'")
    elif not hook and not still and not whip_out:
        graph += f",gblur=sigma={s2:.1f}:enable='gt(t,{length - 0.05:.3f})'"
    if shot.get("frame"):   # a thin light edge, like a glass plate
        graph += "".join(f",drawbox=x=0:y=0:w=iw:h=ih:t={max(1, round(w * k))}:color=white@{a}" for k, a in ((0.012, 0.05), (0.007, 0.07), (0.003, 0.12)))
    return graph + ",format=yuv420p,setsar=1[v]"


def behind_spans(plan: dict) -> list[tuple[float, float]]:
    """When text sits behind the character: the rows over the fast cuts, and a scene's closing words."""
    spans = [(c["start"], c["end"]) for c in plan["captions"] if c.get("cut")]
    if plan.get("closing"):
        spans.append((plan["closing"]["start"], plan["closing"]["end"]))
    return spans


def write_text_ass(plan: dict, path: Path, w: int, h: int, handle: str | None, layer: str = "all") -> int:
    """Word-by-word hook text (words keep their place, key words glow) and the small handle at the bottom.
    `layer`: "behind" writes only the text that sits behind the character (big, at head height), "front" the rest."""
    size = round(w * 0.072)
    low = plan.get("text_pos") == "low"
    align, margin_v = (2, round(h * 0.24)) if low else (5, 0)
    head = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
            "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Hook,Arial,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,-1,0,0,100,100,-1,0,1,2,2,{align},{round(w * .07)},{round(w * .07)},{margin_v},1",
            f"Style: Handle,Arial,{round(w * .03)},&H48FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,2,0,1,1,0,2,0,0,{round(h * (.035 if h < w * 1.4 else .2))},1",
            "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    ev = []
    for line in plan["captions"]:
        ws = line["words"]
        if layer != "all" and bool(line.get("cut")) != (layer == "behind"):
            continue
        place = "{\\an5}" if line.get("centre") else ""
        if layer == "behind":
            letters = max(4, sum(len(x["w"]) + 1 for x in ws) - 1)
            line = {**line, "size": min(w * 0.3, w * 1.3 / letters) / size}
            place = f"{{\\an5\\q2\\pos({w // 2},{round(h * 0.3)})}}"
        for depth in (0, 1):
            parts = []
            for word in ws:
                ms = max(0, round((word["s"] - line["start"]) * 1000))
                c = word.get("colour")
                if depth == 0:     # soft glow behind the word
                    tag = f"\\bord{size * .05:.1f}\\blur{size * .2:.1f}\\shad0\\1a&HFF&\\3c{c or '&HFFFFFF'}&"
                    shown = f"\\3a&H{('90' if line.get('soft') else '30') if c else 'B0'}&"
                    hide = "\\3a&HFF&"
                else:
                    tag = f"\\bord1.5\\shad0\\1c{c or '&HFFFFFF'}&"
                    shown, hide = "\\1a&H00&\\3a&H40&", "\\1a&HFF&\\3a&HFF&"
                if line.get("size") or word.get("scale"):
                    tag += f"\\fs{round(size * line.get('size', 1) * word.get('scale', 1))}"
                if line.get("pop"):
                    tag += "\\fscx135\\fscy135\\t(0,110,\\fscx100\\fscy100)"
                parts.append(("\\N" if word.get("br") else "") + f"{{\\r{tag}{hide}\\t({ms},{ms + (320 if line.get('soft') else 90)},{shown})}}{_ass_escape(word['w'])}")
            ev.append(f"Dialogue: {depth},{_ass_time(line['start'])},{_ass_time(line['end'])},Hook,,0,0,0,," + place + ("{\\fad(0,280)}" if line.get("soft") else "") + " ".join(parts))
    if plan.get("title") and layer != "behind":
        ev += _title_bar(plan["title"], w, h)
    if plan.get("shatter") and layer != "behind":
        ev += _shatter(plan["shatter"], size, w, h, low)
    if plan.get("closing") and layer != "front":
        ev += _closing_words(plan["closing"], w, h, behind=layer == "behind")
    if handle and layer != "behind":
        end = plan["total_s"] - plan["tail_frames"] / plan["fps"]
        ev.append(f"Dialogue: 2,{_ass_time(0)},{_ass_time(end)},Handle,,0,0,0,,{_ass_escape(handle)}")
    path.write_text("\n".join(head + ev) + "\n", encoding="utf-8")
    return len(ev)


def _title_bar(title: dict, w: int, h: int) -> list[str]:
    """A white bar with black text that slides in at the top, holds, and slides out again."""
    lines = title["lines"]
    longest = max(sum(len(x["w"]) + 1 for x in ln) for ln in lines)
    size = round(min(w * 0.058, w * 0.94 / (longest * 0.66)))
    top = round(h * 0.1) if h > w * 1.4 else 0       # vertical: below the app's own buttons
    bar = round(size * (1.15 * len(lines) + 0.7))
    text = "\\N".join(" ".join(f"{{\\1c{'&H2814D2' if x['key'] else '&H000000'}&}}{_ass_escape(x['w'].upper())}" for x in ln) for ln in lines)
    a, b, d = title["start"], title["end"], 0.35
    out = []
    for t0, t1, y0, y1 in ((a, a + d, -bar, top), (a + d, b - d, top, top), (b - d, b, top, -bar)):
        ms = round((t1 - t0) * 1000)
        head = f"Dialogue: {{}},{_ass_time(t0)},{_ass_time(t1)},Hook,,0,0,0,,"
        out.append(head.format(3) + f"{{\\an7\\bord0\\shad0\\1c&HFFFFFF&\\move(0,{y0},0,{y1},0,{ms})\\p1}}m 0 0 l {w} 0 {w} {bar} 0 {bar}")
        out.append(head.format(4) + f"{{\\an5\\q2\\bord0\\shad0\\fs{size}\\move({w // 2},{y0 + bar // 2},{w // 2},{y1 + bar // 2},0,{ms})}}{text}")
    return out


def _shatter(line: dict, size: int, w: int, h: int, low: bool) -> list[str]:
    """The line's letters flying apart from where they stood. Letter places are estimated; at this speed it doesn't show."""
    size = round(size * line["size"])
    step = size * 0.56
    rows = [""]
    for word in line["text"].split():
        if rows[-1] and (len(rows[-1]) + 1 + len(word)) * step > w * 0.86:
            rows.append("")
        rows[-1] = f"{rows[-1]} {word}".strip()
    rng = random.Random(5)
    cy = h * 0.76 - size * len(rows) / 2 if low else h / 2
    a, d = line["at"], 0.6
    out = []
    for r, row in enumerate(rows):
        y = cy + (r - (len(rows) - 1) / 2) * size * 1.1
        for i, c in enumerate(row):
            if c == " ":
                continue
            x = w / 2 + (i - (len(row) - 1) / 2) * step
            x1, y1 = x + (x - w / 2) * 0.35 + rng.uniform(-0.09, 0.09) * w, y + rng.uniform(-0.16, 0.2) * h
            out.append(f"Dialogue: 5,{_ass_time(a)},{_ass_time(a + d)},Hook,,0,0,0,,{{\\an5\\fs{size}\\bord1\\blur2\\1c{NEON_COLOUR}&\\3c{NEON_COLOUR}&\\fad(0,380)"
                       f"\\move({x:.0f},{y:.0f},{x1:.0f},{y1:.0f})\\t(\\frz{rng.randint(-260, 260)}\\fscx35\\fscy35)}}{_ass_escape(c)}")
    return out


def _closing_words(closing: dict, w: int, h: int, behind: bool = False) -> list[str]:
    """Big wide-set glowing letters that come up out of order."""
    from .scene_edit import CLOSING_COLOUR

    text = closing["text"]
    rows = [text]
    if len(text) > 14 and " " in text:         # two rows, split at the space nearest the middle
        at = min((i for i, c in enumerate(text) if c == " "), key=lambda i: abs(i - len(text) / 2))
        rows = [text[:at], text[at + 1:]]
    place = f"\\pos({w // 2},{round(h * 0.3)})" if behind else ""
    size = round(min(w * (0.19 if behind else 0.125), w * 0.86 / (max(len(r) for r in rows) * 0.86)))
    rng = random.Random(3)
    at = {(r, i): rng.uniform(0, 650) for r, row in enumerate(rows) for i in range(len(row))}
    out = []
    for layer in (0, 1):
        body = []
        for r, row in enumerate(rows):
            part = ""
            for i, c in enumerate(row):
                ms = round(at[r, i])
                if layer == 0:
                    look, shown = f"\\bord{size * .07:.1f}\\blur{size * .22:.1f}\\1a&HFF&\\3c{CLOSING_COLOUR}&\\3a&HFF&", "\\3a&H28&"
                else:
                    look, shown = "\\bord0\\blur0.6\\1c&HB4FAFF&\\1a&HFF&\\3a&HFF&", "\\1a&H00&"
                part += f"{{\\r\\i0\\shad0\\fs{size}\\fsp{size * .14:.1f}{look}\\fscy55\\t({ms},{ms + 380},{shown}\\fscy100)}}{_ass_escape(c)}"
            body.append(part)
        out.append(f"Dialogue: {layer + 5},{_ass_time(closing['start'])},{_ass_time(closing['end'])},Hook,,0,0,0,,{{\\an5\\q2{place}}}" + "\\N".join(body))
    return out


def make_dust(out: Path, tools: Tools, encoder: str, seconds: float = 6.0, size: int = 540, fps: int = 30) -> Path:
    """A small loop of drifting specks on black, made once and screened over every edit."""
    import numpy as np

    rng = np.random.default_rng(7)
    n, frames = 34, int(seconds * fps)
    x0, y0 = rng.uniform(0, size, n), rng.uniform(0, size, n)
    laps_x, laps_y = rng.integers(-1, 2, n), -rng.integers(1, 3, n)      # whole laps, so the loop is seamless
    radius, power, phase = rng.uniform(0.7, 2.4, n), rng.uniform(60, 210, n), rng.uniform(0, 6.28, n)
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    proc = subprocess.Popen([tools.ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{size}x{size}", "-r", str(fps),
                             "-i", "-", *encoders.video_args(encoder, "edit"), str(out)], stdin=subprocess.PIPE, creationflags=_NO_WINDOW)
    for f in range(frames):
        u = f / frames
        img = np.zeros((size, size), np.float32)
        for i in range(n):
            x = (x0[i] + laps_x[i] * u * size + 9 * math.sin(6.283 * u * 2 + phase[i])) % size
            y = (y0[i] + laps_y[i] * u * size) % size
            r = radius[i]
            a, b, c, d = (int(max(0, x - 9)), int(min(size, x + 10)), int(max(0, y - 9)), int(min(size, y + 10)))
            glow = power[i] * (0.6 + 0.4 * math.sin(6.283 * u * 3 + phase[i]))
            img[c:d, a:b] += glow * np.exp(-((xx[c:d, a:b] - x) ** 2 + (yy[c:d, a:b] - y) ** 2) / (2 * r * r))
        proc.stdin.write(np.clip(img, 0, 255).astype(np.uint8).tobytes())  # type: ignore[union-attr]
    proc.stdin.close()  # type: ignore[union-attr]
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg could not make the dust overlay")
    return out


def _duck(talk: list[list[float]] | None, low: float = 0.3) -> str:
    """Volume filter that keeps the voice's own track full while someone talks and low in between."""
    if not talk:
        return ""
    on = "+".join(f"clip(min((t-{a:.2f})/0.12,({b:.2f}-t)/0.3),0,1)" for a, b in talk)
    return f"volume='{low}+{1 - low:.2f}*min(1,{on})':eval=frame,"


def _cut_out(plan: dict, parts: list[Path], w: int, h: int, behind: bool, half_grey: bool, model: Path, tmp: Path, tools: Tools,
             encoder: str, report: Report, should_cancel: ShouldCancel) -> tuple[list[Path], dict[int, Path]]:
    """(shots, masks by shot). Masks for the shots that have text behind the character; `half_grey` turns the
    clearest close-up grey except the right half of the character."""
    fps, shots, parts = plan["fps"], plan["shots"], list(parts)
    edges = [0.0]
    for sh in shots:
        edges.append(edges[-1] + sh["frames"] / fps)
    spans = behind_spans(plan) if behind else []
    wanted = [i for i in range(len(shots)) if any(a < edges[i + 1] - 0.001 and b > edges[i] + 0.001 for a, b in spans)]
    fast = [i for i, sh in enumerate(shots) if sh["part"] in ("clean", "calm") and sh.get("face", 0) > 0]
    half = max(fast, key=lambda i: shots[i]["face"]) if half_grey and fast else None
    made: dict[Path, Path] = {}       # a shot that plays twice is cut out once
    for i in wanted:
        made.setdefault(parts[i], tmp / f"mask{i:03d}.mp4")
    todo = [{"src": src, "mask": mask, "frames": shots[parts.index(src)]["frames"], "half": False} for src, mask in made.items()]
    if half is not None:
        todo.append({"src": parts[half], "mask": tmp / "half.mp4", "frames": shots[half]["frames"], "half": True})
    if not todo:
        return parts, {}
    cutout.make_masks(todo, w, h, fps, model, tmp, tools, lambda p, note: report(65 + (p or 0) * 0.15, note), should_cancel)
    masks = {i: made[parts[i]] for i in wanted}
    if half is not None:
        out = tmp / "half-grey.mp4"
        tools.run_progress([tools.ffmpeg, "-y", "-i", str(parts[half]), "-i", str(tmp / "half.mp4"), "-filter_complex",
                            "[0:v]split[a][b];[a]hue=s=0,eq=contrast=1.08:brightness=-0.03[grey];[b]eq=saturation=2.4[c];[1:v]format=gray[m];[c][m]alphamerge[k];"
                            "[grey][k]overlay=0:0,format=yuv420p[v]", "-map", "[v]", "-frames:v", str(shots[half]["frames"]), "-r", f"{fps:.4f}",
                            *encoders.video_args(encoder, "edit"), "-loglevel", "error", str(out)], None, lambda *_: None, should_cancel)
        parts[half] = out
    return parts, masks


def _song(plan: dict, gain: float) -> str:
    """The song over the whole edit: quiet under the hook, full from the first beat cut."""
    ms, hook, ramp = round(plan["music"]["delay_s"] * 1000), plan["hook_s"], plan.get("ramp_s", 0.12)
    low, total, tail = 0.32 if plan["dialogue"] else 0.6, plan["total_s"], plan["tail_frames"] / plan["fps"]
    return (f"aformat=sample_rates=48000:channel_layouts=stereo,adelay={ms}|{ms},apad,atrim=0:{total:.3f},"
            f"volume='{gain:.3f}*if(lt(t,{hook - ramp:.3f}),{low},if(lt(t,{hook:.3f}),{low}+(1-{low})*(t-{hook - ramp:.3f})/{ramp:.3f},1))':eval=frame,"
            f"afade=t=in:d=0.15,afade=t=out:st={total - tail - 0.05:.3f}:d={tail:.3f}")


def _voice(plan: dict, src: Path, first: int) -> tuple[list[str], str]:
    """(inputs, filter chain without its output label) for the hook's own sound: one stretch of the source, or several joined."""
    pieces = plan["dialogue"].get("pieces") or [{"start": plan["dialogue"]["start"], "length": plan["hook_s"]}]
    inputs, chains = [], []
    for i, p in enumerate(pieces):
        inputs += ["-ss", f"{p['start']:.3f}", "-t", f"{p['length']:.6f}", "-i", str(src)]
        soft = f",afade=t=in:d=0.03,afade=t=out:st={max(0.0, p['length'] - 0.04):.3f}:d=0.04" if len(pieces) > 1 else ""
        chains.append(f"[{first + i}:a:0]aformat=sample_rates=48000:channel_layouts=stereo,apad,atrim=0:{p['length']:.6f}{soft}")
    end = (f"{_duck(plan['dialogue'].get('talk'))}afade=t=in:d=0.05,afade=t=out:st={max(0, plan['hook_s'] - 0.15):.3f}:d=0.15,"
           f"apad,atrim=0:{plan['total_s']:.3f}")
    if len(pieces) == 1:
        return inputs, f"{chains[0]},{end}"
    return inputs, ";".join(f"{c}[v{i}]" for i, c in enumerate(chains)) + ";" + "".join(f"[v{i}]" for i in range(len(pieces))) + f"concat=n={len(pieces)}:v=0:a=1,{end}"


def render_plan(src: Path, music: Path, out_path: Path, plan: dict, tools: Tools, encoder: str, report: Report,
                should_cancel: ShouldCancel, fmt: str = "square", handle: str | None = None,
                trim: tuple[float, float] = (0.0, 0.0), dust: Path | None = None, music_gain: float = 1.0,
                codec: str = "h264", behind: bool = False, half_grey: bool = False, cutout_model: Path | None = None) -> Path:
    w, h = FORMATS[fmt]
    fps = plan["fps"]
    if (plan["captions"] or handle) and not tools.has_subtitles_filter():
        raise RuntimeError("This ffmpeg build can't burn text (no libass). Use the Gyan full build on Windows.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    shots = plan["shots"]
    has_audio = bool(tools.probe_streams(src, "a"))
    with tempfile.TemporaryDirectory(prefix="style-edit-") as tmp:
        # identical shots are made once; the rest a few at a time
        graphs = [shot_filter(sh, w, h, fps, trim) for sh in shots]
        keys = [f"{sh['start']}|{sh['frames']}|{g}" for sh, g in zip(shots, graphs)]
        todo = {k: i for i, k in reversed(list(enumerate(keys)))}
        files = {k: Path(tmp) / f"{i:03d}.mp4" for k, i in todo.items()}
        stop = threading.Event()

        def make(key: str) -> None:
            sh, graph = shots[todo[key]], graphs[todo[key]]
            need = sh["frames"] / fps * sh["speed"] + 0.25
            tools.run_progress([tools.ffmpeg, "-y", *encoders.decode_args(encoder), "-ss", f"{sh['start']:.6f}", "-t", f"{need:.3f}", "-i", str(src), "-an", "-sn",
                                "-filter_complex", graph, "-map", "[v]", "-frames:v", str(sh["frames"]), "-r", f"{fps:.4f}",
                                *encoders.video_args(encoder, "edit"), "-loglevel", "error", str(files[key])],
                               None, lambda *_: None, lambda: stop.is_set() or should_cancel())

        report(0, f"making {len(todo)} shots")
        with ThreadPoolExecutor(max(1, min(3, (os.cpu_count() or 2) // 2))) as pool:
            try:
                for n_done, fut in enumerate(as_completed([pool.submit(make, k) for k in todo]), 1):
                    fut.result()
                    report(n_done / len(todo) * (65 if cutout_model and (behind or half_grey) else 80), f"made shot {n_done} of {len(todo)}")
            except BaseException:
                stop.set()
                pool.shutdown(wait=True, cancel_futures=True)
                raise
        parts = [files[k] for k in keys]
        masks: dict[int, Path] = {}
        if cutout_model and (behind or half_grey):
            parts, masks = _cut_out(plan, parts, w, h, behind, half_grey, cutout_model, Path(tmp), tools, encoder, report, should_cancel)
        inputs: list[str] = []
        for p in parts:
            inputs += ["-i", str(p)]
        n = len(parts)
        total, tail = plan["total_s"], plan["tail_frames"] / fps
        g = ["".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0,setpts=N/({fps:.4f}*TB)[j]"]
        cur = "j"
        if masks:             # text, then the character again on top of it
            back = Path(tmp) / "behind.ass"
            write_text_ass(plan, back, w, h, None, "behind")
            at = []
            for i, sh in enumerate(shots):
                if i in masks:
                    inputs += ["-i", str(masks[i])]
                    g.append(f"[{n}:v]format=gray,settb=1/{fps:.4f},setpts=N[m{i}]")
                    n += 1
                else:
                    g.append(f"color=c=black:s={w}x{h}:r={fps:.4f},format=gray,trim=end_frame={sh['frames']},settb=1/{fps:.4f},setpts=N[m{i}]")
                at.append(f"[m{i}]")
            g.append("".join(at) + f"concat=n={len(at)}:v=1:a=0,setpts=N/({fps:.4f}*TB)[mask];[j]split[jb][jf];[jf][mask]alphamerge[front];"
                     f"[jb]{subtitles_filter_path(str(back))}[jt];[jt][front]overlay=0:0:shortest=1,format=yuv420p[jo]")
            cur = "jo"
        if dust:
            inputs += ["-stream_loop", "-1", "-i", str(dust)]
            g.append(f"[{n}:v]fps={fps:.4f},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=gbrp[dust];"
                     f"[{cur}]format=gbrp[jr];[jr][dust]blend=all_mode=screen:all_opacity=0.55:shortest=1[jd]")
            cur, n = "jd", n + 1
        if plan.get("soft_frame"):       # a dark, blurred edge all round; drawn once and held
            g.append(f"color=c=black:s={w}x{h}:r=1:d=1,format=yuva420p,geq=lum=16:cb=128:cr=128:"
                     f"a='255*pow(clip(1-min(min(X,W-1-X),min(Y,H-1-Y))/{round(w * 0.028)},0,1),1.4)'[edge];[{cur}][edge]overlay=0:0:eof_action=repeat[je]")
            cur = "je"
        fin = f"[{cur}]tpad=stop_mode=add:stop_duration={tail:.3f}:color=black"
        ass = Path(tmp) / "text.ass"
        if write_text_ass(plan, ass, w, h, handle, "front" if masks else "all"):
            fin += "," + subtitles_filter_path(str(ass))
        g.append(fin + ",format=yuv420p[v]")
        # sound: the song quieter under the hook, full from the first beat cut; the hook's own voice on top
        m = plan["music"]
        inputs += ["-ss", f"{m['seek_s']:.3f}", "-i", str(music)]
        g.append(f"[{n}:a]{_song(plan, music_gain)}[mus]")
        amap = "[mus]"
        if plan["dialogue"] and has_audio:
            more, chain = _voice(plan, src, n + 1)
            inputs += more
            g.append(f"{chain}[voice];"
                     f"[mus][voice]amix=inputs=2:normalize=0:duration=first[mixed]")
            amap = "[mixed]"
        g.append(f"{amap}alimiter=limit=0.7:level=false[a]")
        cmd = [tools.ffmpeg, "-y", *inputs, "-filter_complex", ";".join(g), "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
               *encoders.video_args(encoder, "final", codec), *encoders.AUDIO_ARGS, *encoders.MP4_ARGS,
               "-progress", "pipe:1", "-nostats", "-loglevel", "error", str(out_path)]
        try:
            tools.run_progress(cmd, total, lambda p, note: report(80 + (p or 0) * 0.2, note), should_cancel, note="putting it together")
        except BaseException:
            out_path.unlink(missing_ok=True)
            raise
    return out_path

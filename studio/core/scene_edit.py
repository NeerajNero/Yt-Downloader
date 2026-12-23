"""The plan for styles built on one spoken scene (STYLES entries with "scene").

Measured from an emotional character short: a passage of 20 to 45 seconds plays
almost untouched with its own voices and cuts, the song low underneath and every
line on screen as it is said. A white title bar opens it, a few big glowing
words close it, and calm slow shots follow on the beat.

  choose_scene    pure: spoken lines -> where the scene starts and ends
  exact_cuts      the frame each cut inside the scene really happens on
  build_plan      pure: the same plan shape style_edit.render_plan takes
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from . import style_edit as S
from .ffmpeg import Tools

LEAD_S = 0.3          # picture before the first word
CLOSING_S = 2.8       # the closing words stay this long after the last spoken word
QUIET_END_S = 0.9
MIN_SCENE_S = 6.0
BLACK_S = 1.0         # black or a logo for longer than this gets another shot over it; a short dip to black stays
SPAN_S = 150.0        # how far around the scene shots are looked for in very long videos
TITLE_S = (0.5, 4.2)  # when the title bar is on screen
CAPTION_COLOURS = ["&H4040FF", "&H46D2FF", "&HFFB450", "&HF664E6", "&HF0E664", "&H469BFF"]   # red, gold, blue, magenta, cyan, orange
CLOSING_COLOUR = "&H3CE6FF"
_FEELING = {"alone", "always", "brother", "child", "cry", "daughter", "dead", "death", "die", "died", "dying", "failed", "family",
            "father", "forever", "forget", "forgive", "gone", "goodbye", "heart", "home", "hope", "hurt", "leave", "left", "live",
            "lose", "lost", "love", "loved", "mother", "never", "pain", "please", "promise", "protect", "remember", "save", "sister",
            "son", "sorry", "together", "wife"}
# a line never ends on one of these: they belong to what comes next
_LEAD_IN = {"a", "an", "and", "but", "for", "he", "i", "if", "in", "it's", "my", "of", "or", "our", "she", "so", "that", "the", "then", "there",
            "there's", "they", "to", "we", "when", "which", "with", "you", "your", "i'm", "i'll", "you're", "we're"}


def choose_scene(lines: list[dict], length: float = 30.0, start: float | None = None, duration: float | None = None,
                 closing: bool = False, hold: float = QUIET_END_S) -> dict:
    """{"start", "end", "said_end"} of the passage: from the line at `start`, or the most talked-through and emotional one."""
    lines = sorted((ln for ln in lines if ln["end"] > ln["start"]), key=lambda ln: ln["start"])
    hold = CLOSING_S if closing else hold
    room = max(MIN_SCENE_S, length - LEAD_S - hold)

    def passage(i: int) -> list[dict]:
        a = lines[i]["start"]
        out = [ln for ln in lines[i:] if ln["end"] <= a + room]
        return out or [{**lines[i], "end": min(lines[i]["end"], a + room)}]

    if start is not None:
        later = [i for i, ln in enumerate(lines) if ln["end"] > start + 0.05]
        if not later:
            raise RuntimeError("Nothing is said after that point. Pick an earlier line.")
        best = passage(later[0])
    else:
        if not lines:
            raise RuntimeError("This style is built on a spoken scene, and no speech was found in this video.")

        def score(p: list[dict]) -> float:
            words = [re.sub(r"\W", "", w).lower() for ln in p for w in str(ln.get("text") or "").split()]
            said = sum(ln["end"] - ln["start"] for ln in p)
            longest_gap = max((b["start"] - a["end"] for a, b in zip(p, p[1:])), default=0.0)
            return min(said / room, 0.8) + 0.12 * len(_FEELING.intersection(words)) - max(0.0, longest_gap - 4) * 0.1
        best = max((passage(i) for i in range(len(lines))), key=score)
    said_end = best[-1]["end"]
    end = max(said_end + hold, best[0]["start"] + MIN_SCENE_S)
    if duration:
        end = min(end, duration)
    return {"start": round(max(0.0, best[0]["start"] - LEAD_S), 3), "end": round(end, 3), "said_end": round(min(said_end, end), 3)}


def _covered(row: list) -> bool:
    return row[0] < 9 or (row[5] > 0.6 and not row[4])


def segments(analysis: dict, start: float, end: float) -> list[dict]:
    """The scene cut at the source's own cuts, with stretches of black or logos marked `cover`."""
    marks = {start, end}
    rows = []
    for sh in analysis["shots"]:
        marks |= {t for t in (sh["start"], sh["end"]) if start < t < end}
        rows += [(sh["start"] + i / S.AN_FPS, r) for i, r in enumerate(sh["rows"]) if start <= sh["start"] + i / S.AN_FPS < end]
    dark, run = [], None
    for t, r in [*rows, (end, None)]:
        if r is not None and _covered(r):
            run = [run[0] if run else t, t + 1 / S.AN_FPS]
        elif run:
            if run[1] - run[0] >= BLACK_S:
                dark.append((max(start, run[0]), min(end, run[1])))
            run = None
    for a, b in dark:
        marks = {t for t in marks if not a < t < b} | {a, b}
    # pieces too short to read as a shot join the one before
    cuts = [start]
    for t in sorted(marks - {start}):
        if t - cuts[-1] >= 0.35 or t == end:
            cuts.append(t)
    if len(cuts) > 2 and cuts[-1] - cuts[-2] < 0.35:
        cuts.pop(-2)
    out = []
    for a, b in zip(cuts, cuts[1:]):
        inside = [r for t, r in rows if a <= t < b]
        faces = [r[4] for r in inside if r[4]]
        mid = len(faces) // 2
        out.append({"start": a, "end": b, "cover": any(x <= (a + b) / 2 < y for x, y in dark),
                    "cx": sorted(f[0] for f in faces)[mid] if faces else 0.5, "cy": sorted(f[1] for f in faces)[mid] if faces else 0.5,
                    "face": max(f[2] for f in faces) if len(faces) > 1 else 0.0,
                    "lum": sum(r[0] for r in inside) / len(inside) if inside else 60.0})
    return out


def exact_cuts(src: Path, segs: list[dict], tools: Tools, fps: float = 60.0) -> list[dict]:
    """Move every inner cut onto the edit frame it happens on: the analysis only knows it to 1/8 s. Frames are counted
    from the scene's start with the same rate conversion as style_edit.shot_filter, so no shot shows a frame of the next."""
    import numpy as np

    out = [dict(s) for s in segs]
    size = 64 * 36
    d0 = segs[0]["start"]
    for a, b in zip(out, [*out[1:], None]):
        back = 0.2 if b else 0.4      # at the very end: don't let a new shot flash up
        t0 = d0 + max(0, round((a["end"] - back - d0) * fps)) / fps
        raw = subprocess.run([tools.ffmpeg, "-v", "error", "-ss", f"{t0:.6f}", "-t", "0.4", "-i", str(src), "-an", "-sn",
                              "-vf", f"fps={fps:.4f}:start_time=0:round=up,scale=64:36",
                              "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True, creationflags=S._NO_WINDOW, timeout=60).stdout
        f = np.frombuffer(raw[:len(raw) // size * size], np.uint8).reshape(-1, size).astype(np.int16)
        if len(f) < 3:
            continue
        jump = np.abs(np.diff(f, axis=0)).mean(axis=1)
        i = int(jump.argmax())
        if jump[i] > 5 and jump[i] > 2.5 * float(np.median(jump)):
            a["end"] = round(t0 + (i + 1) / fps, 6)
            if b:
                b["start"] = a["end"]
    return out


def own_story(moments: list[dict], words: list[dict], closing: bool = False, hold: float | None = None,
              duration: float | None = None) -> dict:
    """The user's own moments, in their order, as a scene of several pieces. The last one is stretched so closing words
    have time, or cut right after its last word when the style wants the drop there (`hold`)."""
    pieces = [{"start": float(m["start"]), "end": min(float(m["end"]), duration or 1e9)} for m in moments]
    pieces = [p for p in pieces if p["end"] - p["start"] >= 0.3]
    if not pieces:
        raise RuntimeError("Those moments are outside this video. Pick them again.")
    last = pieces[-1]
    said = [w["e"] for w in words if last["start"] - 0.05 <= w["s"] < last["end"]]
    if said and closing:
        last["end"] = max(last["end"], min(max(said) + CLOSING_S, duration or 1e9))
    elif said and hold is not None and last["end"] - max(said) < 1.0:
        last["end"] = max(last["start"] + 0.3, min(last["end"], max(said) + hold))
    return {"start": min(p["start"] for p in pieces), "end": max(p["end"] for p in pieces), "pieces": pieces,
            "said_end": min(max(said), last["end"]) if said else last["end"]}


def own_segments(analysis: dict, story: dict) -> list[dict]:
    """`segments` for every piece. Dark moments stay: they were picked on purpose."""
    return [{**s, "cover": False, "piece": i} for i, p in enumerate(story["pieces"]) for s in segments(analysis, p["start"], p["end"])]


def lay_out(scene: dict, segs: list[dict], words: list[dict] | None, fps: float) -> dict:
    """The scene on the edit's own clock: frame edges of its shots, where each starts in the source, the words moved
    along, and when someone talks. One passage of the source, or several pieces in the user's order."""
    pieces = scene.get("pieces") or [{"start": scene["start"], "end": min(scene["end"], segs[-1]["end"])}]
    edges, starts, moved, sound, at = [0], [], [], [], 0
    said = 0.0
    for i, p in enumerate(pieces):
        own = [s for s in segs if s.get("piece", 0) == i]
        a, b = p["start"], min(p["end"], own[-1]["end"])
        n = round((b - a) * fps)
        for s in own:
            starts.append(round(a + (edges[-1] - at) / fps, 6))
            edges.append(at + (n if s is own[-1] else min(n, round((s["end"] - a) * fps))))
        stop = min(b, scene["said_end"] + 0.4) if i == len(pieces) - 1 else b
        moved += [{**w, "s": w["s"] - a + at / fps, "e": min(w["e"], b) - a + at / fps, "piece": i} for w in words or [] if a - 0.05 <= w["s"] < stop]
        sound.append({"start": round(a, 3), "length": round(n / fps, 6)})
        said = at / fps + scene["said_end"] - a
        at += n
    # the scene's own sound drops back between the lines, so its music doesn't fight the song
    talk: list[list[float]] = []
    for w in moved:
        x, y = max(0.0, w["s"] - 0.15), w["e"] + 0.25
        if x >= said:
            continue
        if talk and x - talk[-1][1] < 0.4:
            talk[-1][1] = round(y, 3)
        else:
            talk.append([round(x, 3), round(y, 3)])
    ends = [sum(x["length"] for x in sound[:i + 1]) for i in range(len(sound))]
    captions = [c for i, end in enumerate(ends)
                for c in caption_lines([w for w in moved if w["piece"] == i], 0.0, min(end, said + 0.4) if i == len(ends) - 1 else end)]
    return {"edges": edges, "starts": starts, "frames": at, "said": said, "captions": captions,
            "dialogue": {"start": sound[0]["start"], "talk": talk, "pieces": sound}}


def scene_shots(segs: list[dict], laid: dict, look: str) -> list[dict]:
    """The scene's shots, untouched and at full speed."""
    return [{**{x: s[x] for x in ("cx", "cy", "lum", "face")}, "start": t, "frames": b - a, "speed": 1.0, "part": "scene", "entry": "none",
             "exit": "none", "slot": "line", "look": look, "frame": False}
            for s, t, a, b in zip(segs, laid["starts"], laid["edges"], laid["edges"][1:]) if b > a]


def title_bar(text: str | None, hook: float) -> dict | None:
    title = _title(text)
    return {"lines": title, "start": TITLE_S[0], "end": min(TITLE_S[1], hook)} if title and hook > 1.6 else None


def _close_ups(analysis: dict, need: list[float], tags: list[dict] | None, seed: int, used: set[int]) -> list[dict]:
    """A different close-up for every slot, in story order. Short slots also take shots too brief for the long ones."""
    longest = max(need)
    brief = [i for i, n in enumerate(need) if n < longest * 0.8]
    out: list[dict] = [{}] * len(need)
    for group in ([i for i in range(len(need)) if i not in brief], brief):
        if not group:
            continue
        options = S.windows(analysis["shots"], max(need[i] for i in group) + 0.02, tags)
        free = [c for c in options if c["shot"] not in used]
        found = S.pick(free if len(free) >= len(group) else options, len(group), seed)
        used |= {c["shot"] for c in found}
        for i, c in zip(group, found):
            out[i] = c
    return out


def _title(text: str | None) -> list[list[dict]]:
    """Words of the title bar; a lead-in such as "POV:" is red when nothing is marked."""
    lines = S.parse_lines(text)[:2]
    if lines and not any(w["key"] for ln in lines for w in ln) and lines[0][0]["w"].endswith(":"):
        lines[0][0]["key"] = True
    return lines


def caption_lines(words: list[dict], start: float, end: float, most: int = 6) -> list[dict]:
    """The spoken words as screen lines, broken where the speaker pauses. Speech models often stretch a word over
    the pause after it, so a pause is the time to the next word beyond what the word itself needs."""
    ws = [w for w in words if start - 0.05 <= w["s"] < end and str(w.get("w", "")).strip()]

    def pause(a: dict, b: dict) -> float:
        text = str(a["w"]).strip()
        if text.lower().strip(".,!?") in _LEAD_IN and text[-1:] not in ".!?":
            return -2.0
        return b["s"] - a["s"] - 0.12 - 0.055 * len(text) + (0.6 if text[-1:] in ".!?" else 0.2 if text[-1:] == "," else 0.0)

    def split(run: list[dict]) -> list[list[dict]]:
        gaps = [pause(a, b) for a, b in zip(run, run[1:])]
        if not gaps or (len(run) <= most and max(gaps) < 0.7):
            return [run]
        # even halves are nicer to read, so a break near the end needs a clearer pause
        at = max(range(len(gaps)), key=lambda i: gaps[i] - (0.25 if min(i + 1, len(gaps) - i) < 2 else 0.0))
        return split(run[:at + 1]) + split(run[at + 1:])

    groups = split(ws) if ws else []
    for g in groups:            # the first word after a pause is often timed at the start of the pause: show it with its line
        if len(g) > 1:
            needs = 0.17 + 0.055 * len(str(g[0]["w"]).strip())
            if g[1]["s"] - g[0]["s"] > needs + 0.3:
                g[0] = {**g[0], "s": round(g[1]["s"] - needs, 3)}
    lines = [[{"w": str(w["w"]).strip().upper(), "key": re.sub(r"\W", "", str(w["w"])).lower() in _FEELING} for w in g] for g in groups]
    for line in lines:          # no strong word: the longest one that isn't a contraction
        if not any(w["key"] for w in line):
            real = [w for w in line if w["w"].lower() not in _LEAD_IN | S._STOP and "'" not in w["w"] and len(w["w"]) > 3]
            if real:
                max(real, key=lambda w: len(w["w"]))["key"] = True
    out = []
    for i, (g, line) in enumerate(zip(groups, lines)):
        stop = min(groups[i + 1][0]["s"] if i + 1 < len(groups) else end, g[-1]["s"] + 1.6)      # don't linger through a pause
        for w in line:
            w["colour"] = CAPTION_COLOURS[i % len(CAPTION_COLOURS)] if w["key"] else None
        out.append({"start": max(0.0, g[0]["s"] - start), "end": stop - start, "soft": True, "size": 0.7,
                    "words": [{**x, "s": round(max(0.0, w["s"] - start), 3)} for w, x in zip(g, line)]})
    return out


def build_plan(analysis: dict, grid: dict | None, style: str, scene: dict, segs: list[dict], fps: float = 60.0, seed: int = 0,
               text: str | None = None, words: list[dict] | None = None, tags: list[dict] | None = None, src_fps: float | None = None,
               look: str = "faded", text_style: str = "line", text_pos: str = "middle", cut_text: str | None = None,
               end_text: str | None = None, picks: dict[str, float] | None = None) -> dict:
    """`scene` from choose_scene, `segs` from segments (or exact_cuts)."""
    st, picks = S.STYLES[style], picks or {}
    slow = max(st["hook_speed"], min(1.0, 24 / src_fps)) if src_fps else st["hook_speed"]
    laid = lay_out(scene, segs, words, fps)
    hook_f = laid["frames"]
    hook = hook_f / fps
    anchor, anchored_on = S.music_anchor(grid, hook)
    if st.get("pattern"):
        times, k = S.pattern_times(grid, anchor, st["pattern"], st["passes"], st["pulse_s"]), 0
    else:
        times, k = S.cut_times(grid, anchor, st["shots"], st["cut_s"])
    fast = bool(st.get("moves"))      # flashy close-ups after the scene instead of calm shots
    frames = [hook_f + round((t - times[0]) * fps) for t in times]
    anchor = times[0]

    # the calm shots: covers for black stretches first, then the ones after the scene
    edges = laid["edges"]
    pieces = scene.get("pieces") or [scene]
    covers = [i for i, s in enumerate(segs) if s["cover"]][:st["covers"]]
    after = [b - a for a, b in zip(frames, frames[1:])]
    need = [*((edges[i + 1] - edges[i]) / fps * slow for i in covers), *([] if fast else [n / fps * slow for n in after])]
    used = {i for i, sh in enumerate(analysis["shots"]) if any(sh["start"] < p["end"] and sh["end"] > p["start"] for p in pieces)}
    calm: list[dict] = []
    for n, seconds in enumerate(need):
        options = S.windows(analysis["shots"], seconds, tags, wide=True) or S.windows(analysis["shots"], min(seconds, 0.6), tags)
        free = [c for c in options if c["shot"] not in used]
        near = [c for c in free if any(abs(c["start"] - p["start"]) < SPAN_S for p in pieces)]      # the same part of the story
        c = S.pick(near or free or options, 1, seed + n if seed else 0)[0]
        used.add(c["shot"])
        calm.append(c)
    follow = sorted(calm[len(covers):], key=lambda c: c["start"])       # after the scene they keep the story's order
    calm[len(covers):] = follow
    if fast:
        need += [n / fps for n in after]
        calm += _close_ups(analysis, need[len(covers):], tags, seed, used)

    shots: list[dict] = []
    keep = ("start", "cx", "cy", "lum", "face")
    for i, s in enumerate(segs):
        n = edges[i + 1] - edges[i]
        if n < 1:
            continue
        if i in covers:
            j = covers.index(i)
            slot = f"cover{j + 1}"
            c = S._swap(analysis, calm[j], picks.get(slot), need[j])
            shots.append({**{x: c[x] for x in keep}, "frames": n, "speed": slow, "part": "calm", "entry": "none", "slot": slot})
        else:
            shots.append({**{x: s[x] for x in keep}, "start": laid["starts"][i], "frames": n, "speed": 1.0, "part": "scene", "entry": "none", "slot": "line"})
    for i, n in enumerate(after):
        c = S._swap(analysis, calm[len(covers) + i], picks.get(str(i + 1)), need[len(covers) + i])
        shots.append({**{x: c[x] for x in keep}, "frames": n, "speed": 1.0 if fast else slow, "part": "clean" if fast else "calm",
                      "entry": st["entries"][i % len(st["entries"])], "slot": str(i + 1), "move": st["moves"][i % len(st["moves"])] if fast else None})
    for sh in shots:
        sh.update(look=look, exit="none", frame=False)
    if fast:
        for a, b in zip(shots, shots[1:]):
            a["exit"] = b["entry"] if b["entry"] in S.EXITS and a["part"] == "clean" else "none"

    captions = laid["captions"]
    if text_style == "word":
        captions = S.one_word_at_a_time(captions)
    end_s = frames[-1] / fps
    shatter = S._shatter_line(captions, hook) if st.get("shatter") else None
    if fast:
        captions += S._cut_captions(cut_text, [f / fps for f in frames])
        cut_text = None
    end_lines = S.colour_words(S.parse_lines((end_text or "").replace("/", " ")))
    tail_f = round(st["end_card_s" if end_lines else "tail_s"] * fps)
    if end_lines:
        captions.append({"start": end_s + 0.1, "end": end_s + tail_f / fps, "words": [{**w, "s": end_s + 0.1, **({"colour": S.SIGN_COLOUR} if st.get("sign_off") else {})} for w in end_lines[0]], "centre": True})
    closing = " ".join(w["w"] for ln in S.parse_lines(cut_text) for w in ln)
    said = laid["said"]
    return {"style": style, "fps": fps, "seed": seed, "shots": shots, "captions": captions, "text_pos": text_pos, "hook_s": round(hook, 3),
            "tail_frames": tail_f, "total_s": round((frames[-1] + tail_f) / fps, 3), "beats_per_cut": k,
            "music": {"seek_s": round(max(0.0, anchor - hook), 3), "delay_s": round(max(0.0, hook - anchor), 3), "anchored_on": anchored_on},
            "dialogue": laid["dialogue"], "ramp_s": min(1.6, max(0.12, hook - said)),
            "shatter": shatter, "soft_frame": bool(st.get("soft_frame")),
            "title": title_bar(text, hook),
            "closing": {"text": closing.upper(), "start": round(said + 0.15, 3), "end": round(hook, 3)} if closing and hook - said > 0.8 else None}

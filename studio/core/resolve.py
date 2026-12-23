"""A style edit as a DaVinci Resolve timeline: a folder with an .fcpxml and every file it uses.

The free edition can't be scripted from outside, but both editions open an .fcpxml with File > Import > Timeline.

  main track    each shot without effects, with HANDLE_S of extra picture on both ends for trimming
  above it      the same shots with the app's effects; switch one off to work on the clean shot below
  on top        captions as titles (also in captions.srt, for a subtitle track)
  sound         the voices and the song, each already at the edit's levels

Shots are made as files because Resolve can't read every downloaded format, and slow motion would not survive.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from . import encoders
from . import style_edit as S
from .ffmpeg import Report, ShouldCancel, Tools

HANDLE_S = 0.5
_TITLE_UID = ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"


def titles(plan: dict, w: int, h: int, handle: str | None = None) -> list[dict]:
    """Every text of the edit: {"start", "end", "words": [(text, colour)], "size", "y"} with y as a share of the height, up."""
    base = w * 0.072
    y = -0.24 if plan.get("text_pos") == "low" else 0.0
    out = []
    for c in plan["captions"]:
        out.append({"start": c["start"], "end": c["end"], "size": base * c.get("size", 1), "y": 0.0 if c.get("centre") else y,
                    "words": [(("\n" if x.get("br") else "") + x["w"], x.get("colour")) for x in c["words"]]})
    if plan.get("title"):
        t = plan["title"]
        rows = [[("\n" if r and not i else "") + x["w"].upper() for i, x in enumerate(ln)] for r, ln in enumerate(t["lines"])]
        out.append({"start": t["start"], "end": t["end"], "size": w * 0.05, "y": 0.4, "words": [(x, None) for r in rows for x in r]})
    if plan.get("closing"):
        t = plan["closing"]
        out.append({"start": t["start"], "end": t["end"], "size": w * 0.1, "y": 0.0, "words": [(t["text"], "&H3CE6FF")]})
    if handle:
        out.append({"start": 0.0, "end": plan["total_s"] - plan["tail_frames"] / plan["fps"], "size": w * 0.03, "y": -0.45 if h < w * 1.4 else -0.29,
                    "words": [(handle, None)]})
    return sorted((t for t in out if t["end"] > t["start"]), key=lambda t: t["start"])


def _colour(ass: str | None) -> str:
    v = (ass or "&HFFFFFF")[2:].rjust(6, "0")
    return " ".join(f"{int(v[i:i + 2], 16) / 255:.3f}" for i in (4, 2, 0)) + " 1"


def _said(t: dict) -> str:
    return " ".join(x for x, _ in t["words"]).replace(" \n", "\n").strip()


def build_srt(lines: list[dict]) -> str:
    def stamp(s: float) -> str:
        ms = round(max(0.0, s) * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n".join(f"{i}\n{stamp(t['start'])} --> {stamp(t['end'])}\n{_said(t)}\n" for i, t in enumerate(lines, 1))


def build_xml(name: str, plan: dict, shots: list[dict], sounds: list[dict], texts: list[dict], w: int, h: int, clean: tuple[int, int]) -> str:
    """`shots`: {"clean", "handle" (frames before the shot), "clean_frames", "fx"} per plan shot; `sounds`: {"name", "path"}.
    Every file has the timeline's frame rate, so all times are whole frames."""
    fps = round(plan["fps"])

    def t(frames: float) -> str:
        return f"{round(frames)}/{fps}s"

    total = round(plan["total_s"] * fps)
    ids: dict[Path, str] = {}
    assets: list[str] = []

    def asset(path: Path, frames: int, fmt: str | None) -> str:
        if path not in ids:
            ids[path] = f"a{len(ids) + 1}"
            kind = f'hasVideo="1" format="{fmt}"' if fmt else 'hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000"'
            assets.append(f'    <asset id="{ids[path]}" name={quoteattr(path.stem)} src={quoteattr(path.as_uri())} start="0s" duration="{t(frames)}" {kind}/>')
        return ids[path]

    starts, at = [], 0
    for sh in plan["shots"]:
        starts.append(at)
        at += sh["frames"]
    # the titles hang on the shot they start in; two at once need a track each
    hung: dict[int, list[str]] = {}
    busy: list[int] = []
    for i, x in enumerate(texts):
        a, b = round(x["start"] * fps), min(total, round(x["end"] * fps))
        if b <= a:
            continue
        lane = next((k for k, free in enumerate(busy) if free <= a), len(busy))
        busy[lane:lane + 1] = [b]
        home = max(k for k, s in enumerate([*starts, at]) if s <= a)
        local = a if home == len(starts) else a - starts[home] + shots[home]["handle"]
        runs, defs = [], []
        for n, (word, colour) in enumerate(x["words"]):
            ref = f"t{i}-{n}"
            space = "" if n == len(x["words"]) - 1 or x["words"][n + 1][0].startswith("\n") else " "
            runs.append(f'<text-style ref="{ref}">{escape(word + space)}</text-style>')
            defs.append(f'<text-style-def id="{ref}"><text-style font="Arial" fontFace="Bold Italic" bold="1" italic="1" fontSize="{round(x["size"])}" '
                        f'fontColor="{_colour(colour)}" alignment="center"/></text-style-def>')
        hung.setdefault(home, []).append(
            f'<title name={quoteattr(_said(x).replace(chr(10), " ")[:60])} ref="basic" lane="{lane + 2}" offset="{t(local)}" start="0s" duration="{t(b - a)}">'
            f'<text>{"".join(runs)}</text>{"".join(defs)}<adjust-transform position="0 {x["y"] * 100:.1f}"/></title>')
    spine = []
    for i, (sh, f, start) in enumerate(zip(plan["shots"], shots, starts)):
        n = sh["frames"]
        inside = [f'<asset-clip name="Shot {i + 1} with effects" ref="{asset(f["fx"], n, "edit")}" lane="1" offset="{t(f["handle"])}" start="0s" duration="{t(n)}" format="edit"/>']
        if i == 0:
            inside += [f'<asset-clip name={quoteattr(s["name"])} ref="{asset(s["path"], total, None)}" lane="{-1 - k}" offset="{t(f["handle"])}" start="0s" '
                       f'duration="{t(total)}" audioRole="{s["role"]}"/>' for k, s in enumerate(sounds)]
        spine.append(f'            <asset-clip name="Shot {i + 1}" ref="{asset(f["clean"], f["clean_frames"], "clean")}" offset="{t(start)}" start="{t(f["handle"])}" '
                     f'duration="{t(n)}" format="clean">\n              ' + "\n              ".join(inside + hung.get(i, [])) + "\n            </asset-clip>")
    if total > at:
        spine.append(f'            <gap name="End" offset="{t(at)}" start="{t(at)}" duration="{t(total - at)}">{"".join(hung.get(len(starts), []))}</gap>')
    body, media = "\n".join(spine), "\n".join(assets)
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.8">
  <resources>
    <format id="edit" frameDuration="100/{fps * 100}s" width="{w}" height="{h}"/>
    <format id="clean" frameDuration="100/{fps * 100}s" width="{clean[0]}" height="{clean[1]}"/>
    <effect id="basic" name="Basic Title" uid="{_TITLE_UID}"/>
{media}
  </resources>
  <library>
    <event name="YT Studio">
      <project name={quoteattr(name)}>
        <sequence format="edit" duration="{t(total)}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
          <spine>
{body}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
'''


def export(src: Path, music: Path, folder: Path, name: str, plan: dict, tools: Tools, encoder: str, report: Report, should_cancel: ShouldCancel,
           fmt: str = "square", handle: str | None = None, trim: tuple[float, float] = (0.0, 0.0), music_gain: float = 1.0) -> Path:
    """Fill `folder` (new, empty) and return the .fcpxml in it."""
    w, h = S.FORMATS[fmt]
    fps = plan["fps"]
    src_w, src_h = tools.probe_dims(src)
    big = 2 if min(src_h, src_w * h / w) >= 1.5 * h else 1      # keep a 4K source's detail for zooming in
    clean = (w * big, h * big)
    media = folder / "media"
    media.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    files: dict[str, dict] = {}
    used: list[dict] = []        # per plan shot: its two files; a shot that plays twice shares them
    after = round(HANDLE_S * fps)
    for sh in plan["shots"]:
        speed = float(sh.get("speed", 1.0))
        before = min(after, int(sh["start"] / speed * fps + 1e-6))
        long = {**sh, "start": round(sh["start"] - before / fps * speed, 6), "frames": before + sh["frames"] + after}
        plain = f"[0:v]{','.join(S.framing(long, w / h, fps, trim))},scale={clean[0]}:{clean[1]}:flags=lanczos,setsar=1,format=yuv420p[v]"
        pair = []
        for label, shot, graph in (("clean", long, plain), ("effects", sh, S.shot_filter(sh, w, h, fps, trim))):
            key = f"{shot['start']}|{shot['frames']}|{graph}"
            pair.append(files.setdefault(key, {"path": media / f"shot {len(used) + 1:02d} {label}.mp4", "shot": shot, "graph": graph}))
        used.append({"clean": pair[0]["path"], "handle": before, "clean_frames": long["frames"], "fx": pair[1]["path"]})

    def make(f: dict) -> None:
        sh = f["shot"]
        need = sh["frames"] / fps * float(sh.get("speed", 1.0)) + 0.25
        tools.run_progress([tools.ffmpeg, "-y", *encoders.decode_args(encoder), "-ss", f"{sh['start']:.6f}", "-t", f"{need:.3f}", "-i", str(src), "-an", "-sn",
                            "-filter_complex", f["graph"], "-map", "[v]", "-frames:v", str(sh["frames"]), "-r", f"{fps:.4f}",
                            *encoders.video_args(encoder, "edit"), *encoders.MP4_ARGS, "-loglevel", "error", str(f["path"])],
                           None, lambda *_: None, lambda: stop.is_set() or should_cancel())

    report(0, f"making {len(files)} shots for Resolve")
    with ThreadPoolExecutor(max(1, min(3, (os.cpu_count() or 2) // 2))) as pool:
        try:
            for done, fut in enumerate(as_completed([pool.submit(make, f) for f in files.values()]), 1):
                fut.result()
                report(done / len(files) * 90, f"made {done} of {len(files)} shots")
        except BaseException:
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
    report(92, "adding the song and text")
    sounds = [{"name": "Song", "role": "music", "path": media / "song.wav",
               "args": (["-ss", f"{plan['music']['seek_s']:.3f}", "-i", str(music)], "[0:a]" + S._song(plan, music_gain))}]
    if plan["dialogue"] and tools.probe_streams(src, "a"):
        sounds.insert(0, {"name": "Voices", "role": "dialogue", "path": media / "voices.wav", "args": S._voice(plan, src, 0)})
    for s in sounds:
        inputs, chain = s["args"]
        tools.run_progress([tools.ffmpeg, "-y", *inputs, "-filter_complex", chain + "[a]", "-map", "[a]", "-t", f"{plan['total_s']:.3f}",
                            "-c:a", "pcm_s16le", "-loglevel", "error", str(s["path"])], None, lambda *_: None, should_cancel)
    texts = titles(plan, w, h, handle)
    (folder / "captions.srt").write_text(build_srt(titles({**plan, "title": None}, w, h)), encoding="utf-8")
    out = folder / f"{name}.fcpxml"
    out.write_text(build_xml(name, plan, used, sounds, texts, w, h, clean), encoding="utf-8")
    return out

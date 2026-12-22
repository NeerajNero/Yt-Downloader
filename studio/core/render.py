"""Shorts/clip export — ported from v1 `run_export` + filter builders
(server/downloader.py). The tuned filter graphs are kept verbatim; what changed:

* paths are explicit inputs (source, output, music) — no sidecar lookups
* transcript / manual captions are passed in as dicts
* the encoder comes from `encoders.video_args()` instead of hardcoded libx264
* progress/cancel go through `report()` / `should_cancel()`
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import encoders
from .captions import (CAPTION_POS_NAMES, CAPTION_STYLES, fit_warning, subtitles_filter_path,
                       write_captions_ass, write_manual_captions_ass, write_overlay_ass)
from .ffmpeg import Report, ShouldCancel, Tools


# "Vivid" grade: the punchy high-saturation look people associate with HDR.
# Real HDR can't be created from SDR sources — this is an SDR boost, scaled
# 0..100 by the amount slider. 100 is deliberately strong (near-oversaturated).
def _vivid_filter(amount):
    a = max(0.0, min(float(amount), 100.0)) / 100.0
    vibrance = round(a * 1.0, 3)          # 0 .. 1.0
    saturation = round(1 + a * 0.7, 3)    # 1.0 .. 1.7
    contrast = round(1 + a * 0.2, 3)      # 1.0 .. 1.2
    gamma = round(1 - a * 0.06, 3)        # 1.0 .. 0.94 (a touch richer)
    return (f"vibrance=intensity={vibrance},"
            f"eq=contrast={contrast}:saturation={saturation}:gamma={gamma}")


# HDR look — strong local contrast (clarity) via a wide-radius unsharp, plus
# gentle global contrast and saturation. `sharp` (0-100) scales the sharpening.
def _hdr_filter(sharp=60):
    amount = round(0.5 + (sharp / 100.0) * 1.9, 2)   # 0.5 .. 2.4
    return (f"unsharp=7:7:{amount}:7:7:0.0,"
            "eq=contrast=1.09:saturation=1.15:gamma=0.98")


LOOKS = {"none", "hdr"}


def _look_filter(look, sharp=50):
    if look == "hdr":
        return _hdr_filter(sharp)
    return ""


# Cinematic colour grades — tasteful film looks via real colour tools
# (colorbalance shadows/mids/highlights + eq). colorbalance ranges are -1..1.
GRADES = {
    "none": "",
    "teal_orange": ("colorbalance=rs=-0.08:bs=0.10:rh=0.12:bh=-0.10,"
                    "eq=contrast=1.06:saturation=1.12"),
    "moody": ("colorbalance=rs=-0.05:gs=0.02:bs=0.10:rm=-0.03:bm=0.05,"
              "eq=contrast=1.09:saturation=0.82:brightness=-0.03"),
    "warm": ("colorbalance=rs=0.07:rm=0.06:rh=0.09:bs=-0.05:bh=-0.07,"
             "eq=saturation=1.08"),
    "cool": ("colorbalance=rs=-0.06:bs=0.09:rh=-0.05:bh=0.09,"
             "eq=saturation=1.05"),
    "bw": "hue=s=0,eq=contrast=1.14",
}


def _grade_filter(grade):
    return GRADES.get(grade, "")


def _zoom_filter(width, height, fps, duration, target=1.12):
    """Smooth Ken-Burns punch-in that reaches `target` zoom over the clip,
    independent of length. Applied after framing, before captions."""
    frames = max(int((duration or 1) * fps), 1)
    inc = round((target - 1.0) / frames, 6)
    return (
        f"zoompan=z='min(zoom+{inc},{target})':d=1:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"fps={fps:.4f}:s={width}x{height}"
    )


def _punch_filter(width, height, fps, duration, markers, base_target=None):
    """Punch-in zoom markers (recipe feature): at each marker's time (clip-
    relative seconds) the frame snaps to `zoom` for `duration` seconds with a
    60 ms ease-in, then snaps back. Optionally rides on top of the slow
    Ken-Burns ramp (`base_target`). One zoompan pass, time-driven (in_time)."""
    terms = []
    for m in markers:
        at = max(0.0, float(m["at"]))
        dur = max(0.1, float(m.get("duration", 0.5)))
        z = max(1.0, min(float(m.get("zoom", 1.15)), 3.0))
        terms.append(f"({z - 1:.4f}*between(in_time,{at:.3f},{at + dur:.3f})"
                     f"*min(1,(in_time-{at:.3f})/0.06))")
    base = f"1+{base_target - 1:.4f}*min(1,in_time/{max(duration or 1, 0.1):.3f})" if base_target else "1"
    expr = base + ("+" + "+".join(terms) if terms else "")
    return (
        f"zoompan=z='{expr}':d=1:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"fps={fps:.4f}:s={width}x{height}"
    )


def _shake_filter(width, height, fps, markers):
    """Camera shake markers: the framed picture is scaled up a little and
    cropped back with a time-driven offset — a decaying mix of two sines per
    axis so it reads as an impact, not noise. `intensity` 1-100 → up to 6 %
    of the frame. One scale + crop pass; captions/watermark come after."""
    top = max(int(m.get("intensity", 50)) for m in markers)
    amp = 0.06 * max(1, min(top, 100)) / 100.0
    px = max(2, int(round(width * amp / 2) * 2))
    py = max(2, int(round(height * amp / 2) * 2))
    xs, ys = [], []
    for m in markers:
        at = max(0.0, float(m["at"]))
        dur = max(0.1, float(m.get("duration", 0.4)))
        k = max(1, min(int(m.get("intensity", 50)), 100)) / max(top, 1)
        env = f"between(t,{at:.3f},{at + dur:.3f})*(1-(t-{at:.3f})/{dur:.3f})*{k:.3f}"
        xs.append(f"{env}*(0.6*sin(t*47)+0.4*sin(t*89))")
        ys.append(f"{env}*(0.6*cos(t*53)+0.4*sin(t*67))")
    return (f"scale={width + 2 * px}:{height + 2 * py},"
            f"crop=w={width}:h={height}:x='{px}+{px}*({'+'.join(xs)})':y='{py}+{py}*({'+'.join(ys)})',setsar=1")


LETTERBOX_BARS = {"none": 0.0, "thin": 0.06, "cinema": 0.12, "wide": 0.20}
EFFECT_KEYS = ("vignette", "grain", "glow", "aberration", "halation", "sharpen", "vhs", "letterbox")


def _k(effects: dict, key: str) -> float:
    try:
        return max(0.0, min(float(effects.get(key) or 0), 100.0)) / 100.0
    except (TypeError, ValueError):
        return 0.0


def effects_active(effects: dict | None) -> bool:
    e = effects or {}
    return any(_k(e, k) > 0 for k in ("vignette", "grain", "glow", "aberration", "halation", "sharpen")) \
        or bool(e.get("vhs")) or LETTERBOX_BARS.get(str(e.get("letterbox", "none")), 0.0) > 0


def effects_filter(effects: dict | None, width: int, height: int, prefix: str = "fx") -> str:
    """Generated looks on the framed WxH picture, as a chain fragment that starts
    with a comma and ends unlabeled (so captions etc. can follow). Order:
    aberration → glow → halation → grain → vhs → sharpen → vignette → letterbox.
    Glow and halation split the picture, isolate the highlights, blur them and
    screen-blend them back, in RGB: screening YUV colour turns the picture pink."""
    e = effects or {}
    if not effects_active(e):
        return ""
    scale = min(width, height) / 1080.0
    parts: list[str] = []
    k = _k(e, "aberration")
    if k:
        px = max(1, int(round(k * 14 * scale)))
        parts.append(f"rgbashift=rh={px}:bh={-px}")
    k = _k(e, "glow")
    if k:
        sig = round(14 + 26 * k, 1) * max(scale, 0.4)
        parts.append(f"format=gbrp,split[{prefix}g0][{prefix}g1];[{prefix}g1]colorlevels=rimin=0.55:gimin=0.55:bimin=0.55,"
                     f"gblur=sigma={sig:.1f}[{prefix}gb];[{prefix}g0][{prefix}gb]blend=all_mode=screen:all_opacity={0.25 + 0.75 * k:.3f},format=yuv420p")
    k = _k(e, "halation")
    if k:
        sig = round(8 + 14 * k, 1) * max(scale, 0.4)
        parts.append(f"format=gbrp,split[{prefix}h0][{prefix}h1];[{prefix}h1]colorlevels=rimin=0.62:gimin=0.62:bimin=0.62,"
                     f"gblur=sigma={sig:.1f},colorchannelmixer=rr=1:gg=0.35:bb=0.2[{prefix}hb];"
                     f"[{prefix}h0][{prefix}hb]blend=all_mode=screen:all_opacity={0.3 + 0.7 * k:.3f},format=yuv420p")
    k = _k(e, "grain")
    if k:
        parts.append(f"noise=alls={int(round(6 + 44 * k))}:allf=t+u")
    if e.get("vhs"):
        parts.append(f"gblur=sigma={1.0 * max(scale, 0.5):.2f},rgbashift=rh={max(1, int(round(2 * scale)))}:bh={-max(1, int(round(2 * scale)))},"
                     "noise=alls=14:allf=t+u,drawgrid=w=iw:h=4:t=1:c=black@0.28,eq=saturation=0.82:contrast=1.04")
    k = _k(e, "sharpen")
    if k:
        parts.append(f"unsharp=5:5:{0.3 + 1.4 * k:.2f}:5:5:0")
    k = _k(e, "vignette")
    if k:
        # ffmpeg's lens angle: 0 = no darkening, larger = darker corners
        ang = 0.15 + k * 0.75
        parts.append(f"vignette=angle={ang:.3f}")
    bars = LETTERBOX_BARS.get(str(e.get("letterbox", "none")), 0.0)
    if bars:
        h = max(2, int(round(height * bars / 2) * 2))
        parts.append(f"drawbox=x=0:y=0:w=iw:h={h}:color=black:t=fill,drawbox=x=0:y=ih-{h}:w=iw:h={h}:color=black:t=fill")
    return "," + ",".join(parts)


PLAYBACKS = ("forward", "reverse", "bounce")
MAX_REVERSE_SECONDS = 10.0   # ffmpeg's reverse filter buffers every frame (bounce / legacy playback)
MAX_REVERSE_SHOT_S = 6.0     # a montage shot with reverse=true
SHOT_SPEED_MIN, SHOT_SPEED_MAX = 0.1, 4.0
MINTERPOLATE = "minterpolate=fps={fps:.4f}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"


def shot_retime(seg: dict, fps: float, preview: bool = False) -> str:
    """The per-shot source-prep chain: `reverse` (on the trimmed segment, before
    setpts) → setpts for the speed → the output rate, which is minterpolate for a
    smooth slow-mo on a final render and a plain fps filter otherwise (previews
    always duplicate frames so they stay fast)."""
    speed = float(seg.get("speed", 1.0) or 1.0)
    parts = []
    if seg.get("reverse"):
        parts.append("reverse")
    parts.append(f"setpts=(PTS-STARTPTS)/{speed:.4f}")
    if seg.get("smooth") and speed < 1.0 and not preview:
        parts.append(MINTERPOLATE.format(fps=fps))
    else:
        parts.append(f"fps={fps:.4f}")
    return ",".join(parts)


def motion_notes(s: "RenderSettings") -> list[str]:
    """What the job result reports about motion: smooth slow-mo only exists on the final render."""
    if any(seg.get("smooth") and float(seg.get("speed", 1.0) or 1.0) < 1.0 for seg in s.segments):
        return ["smooth slow-mo applied on final render only"]
    return []

# ---- audio rules (docs: CLAUDE.md "Audio") -------------------------------------------
# Music ducking under the mixed source audio: sidechaincompress threshold / ratio / attack ms / release ms.
DUCK_PRESETS = {"light": (0.05, 4, 20, 400), "medium": (0.02, 8, 15, 350), "heavy": (0.01, 16, 10, 300)}
SOURCE_AUDIO = ("keep", "mute")
ATEMPO_MIN, ATEMPO_MAX = 0.25, 4.0   # one atempo covers 0.5–2, two chained cover the rest; outside = muted


def duck_mode(value) -> str:
    """'off' | 'light' | 'medium' | 'heavy'; the old boolean maps true → medium, false → off."""
    if value is True:
        return "medium"
    if not value:
        return "off"
    return value if value in DUCK_PRESETS else "off"


def duck_filter(mode: str) -> str:
    t, r, a, rel = DUCK_PRESETS[mode]
    return f"sidechaincompress=threshold={t}:ratio={r}:attack={a}:release={rel}"


def shot_audio(seg: dict, index: int | None = None) -> dict:
    """How one shot's own sound is handled: {"mode": keep|mute, "gain_db", "atempo", "note"}.
    Muted by the user, or automatically for a reversed shot and for speeds outside
    0.25–4x (where atempo would need three stages); the note names the shot."""
    speed = float(seg.get("speed", 1.0) or 1.0)
    who = f"shot {index + 1}" if index is not None else "the clip"
    reversed_ = bool(seg.get("reverse")) or (seg.get("playback", "forward") or "forward") == "reverse"
    if (seg.get("source_audio", "keep") or "keep") == "mute":
        return {"mode": "mute", "gain_db": 0.0, "atempo": None, "note": None}
    if reversed_:
        return {"mode": "mute", "gain_db": 0.0, "atempo": None, "note": f"{who}: audio muted (reversed)"}
    if not (ATEMPO_MIN <= speed <= ATEMPO_MAX):
        return {"mode": "mute", "gain_db": 0.0, "atempo": None, "note": f"{who}: audio muted (speed {speed:g}x is outside 0.25–4x)"}
    gain = max(-30.0, min(float(seg.get("source_gain_db", 0.0) or 0.0), 6.0))
    return {"mode": "keep", "gain_db": gain, "atempo": _atempo_chain(speed) if abs(speed - 1.0) > 1e-3 else None, "note": None}


def audio_notes(s: "RenderSettings") -> list[str]:
    """What the job result reports: shots whose sound was muted automatically."""
    if s.segments:
        return [n for n in (shot_audio(seg, i)["note"] for i, seg in enumerate(s.segments)) if n]
    n = shot_audio({"speed": 1.0, "playback": s.playback, "source_audio": s.source_audio, "source_gain_db": s.source_gain_db})["note"]
    return [n] if n else []


def volume_windows(layout: list[dict], segments: list[dict]) -> str:
    """Per-shot volume on the assembled source audio, as output-time windows:
    'volume=0:enable=between(t,a,b)' for muted shots, 'volume=-6dB:enable=...' for
    gained ones; '' when every shot is kept at 0 dB."""
    parts = []
    for i, (L, seg) in enumerate(zip(layout, segments)):
        a = shot_audio(seg, i)
        if a["mode"] == "mute":
            v = "0"
        elif abs(a["gain_db"]) > 1e-6:
            v = f"{a['gain_db']:.1f}dB"
        else:
            continue
        parts.append(f"volume={v}:enable='between(t,{L['offset']:.3f},{L['offset'] + L['len']:.3f})'")
    return ",".join(parts)


def playback_len(src_len: float, speed: float, playback: str, reverse_speed: float) -> float:
    """Output seconds of a shot: forward length, the rewind leg at its own speed, or both."""
    fw = src_len / (speed or 1.0)
    rs = max(1.0, float(reverse_speed or 1.0))
    if playback == "reverse":
        return fw / rs
    if playback == "bounce":
        return fw + fw / rs
    return fw


def _bounce_video(prefix: str, playback: str, reverse_speed: float, fps: float) -> str:
    """Chain fragment appended after framing: plays the shot backwards
    (`reverse`) or forward then backwards (`bounce`), the rewind leg at
    `reverse_speed`. Ends unlabeled so more filters can follow with a comma."""
    rs = max(1.0, float(reverse_speed or 1.0))
    rev = f"reverse,setpts=(PTS-STARTPTS)/{rs:.4f},fps={fps:.4f}"
    if playback == "reverse":
        return "," + rev
    return (f"[{prefix}f];[{prefix}f]split[{prefix}a][{prefix}b];[{prefix}b]{rev}[{prefix}r];"
            f"[{prefix}a][{prefix}r]concat=n=2:v=1:a=0")


def _bounce_audio(in_label: str, out_label: str, prefix: str, playback: str, reverse_speed: float) -> str:
    rs = max(1.0, float(reverse_speed or 1.0))
    rev = "areverse" + ("," + _atempo_chain(rs) if rs > 1.0001 else "")
    if playback == "reverse":
        return f"[{in_label}]{rev}[{out_label}]"
    return (f"[{in_label}]asplit[{prefix}a][{prefix}b];[{prefix}b]{rev}[{prefix}r];"
            f"[{prefix}a][{prefix}r]concat=n=2:v=0:a=1[{out_label}]")


WATERMARK_POSITIONS = {
    "top_left": "{m}:{m}",
    "top_right": "W-w-{m}:{m}",
    "bottom_left": "{m}:H-h-{m}",
    "bottom_right": "W-w-{m}:H-h-{m}",
    "top_center": "(W-w)/2:{m}",
    "bottom_center": "(W-w)/2:H-h-{m}",
}


FX_BLENDS = ("screen", "addition", "lighten", "overlay", "softlight")


def _fx_chain(width, height, fps: float, layers: list[tuple], in_label: str, first_input: int) -> tuple[str, str, list[str]]:
    """Overlay-effect clips (flares, leaks, dust) blended over the framed video.
    `layers` = [(path, at, opacity_0_100, blend, flip, speed)]. Each clip is
    scaled to cover the frame, retimed, padded with black to start at `at` and
    to run to the end (black is invisible in screen / add / lighten), then
    blended. Returns (graph fragment, out label, extra ffmpeg inputs)."""
    # Blend in RGB: ffmpeg's blend works per plane, and screen/add on the
    # chroma planes of YUV would push colours toward grey (a magenta cast).
    parts, inputs = [f"[{in_label}]format=gbrp[fxbase]"], []
    cur = "fxbase"
    for i, (path, at, opacity, blend, flip, speed) in enumerate(layers):
        idx = first_input + i
        inputs += ["-i", str(path)]
        mode = blend if blend in FX_BLENDS else "screen"
        op = max(0.05, min(float(opacity) / 100.0, 1.0))
        sp = max(0.25, min(float(speed or 1.0), 4.0))
        pre = f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1"
        if flip:
            pre += ",hflip"
        pre += (f",setpts=(PTS-STARTPTS)/{sp:.4f},fps={fps:.4f},format=gbrp,"
                f"tpad=start_duration={max(0.0, float(at)):.3f}:start_mode=add:color=black:stop=-1:stop_mode=add,settb=AVTB[fx{i}]")
        parts.append(pre)
        parts.append(f"[{cur}][fx{i}]blend=all_mode={mode}:all_opacity={op:.3f}:shortest=1[vfx{i}]")
        cur = f"vfx{i}"
    parts.append(f"[{cur}]format=yuv420p[vfxout]")
    return ";".join(parts), "vfxout", inputs


def _watermark_chain(width, height, wm: dict, in_label: str, wm_input: int) -> tuple[str, str]:
    """Overlay an image (logo/handle) on the framed video. Returns
    (graph_fragment, out_label). Scale is a fraction of the frame width."""
    scale = max(0.03, min(float(wm.get("scale", 0.15)), 0.6))
    opacity = max(0.05, min(float(wm.get("opacity", 0.85)), 1.0))
    margin = int(max(0, float(wm.get("margin", 0.03))) * min(width, height))
    pos = WATERMARK_POSITIONS.get(wm.get("position", "top_right"), WATERMARK_POSITIONS["top_right"]).format(m=margin)
    frag = (f"[{wm_input}:v]format=rgba,scale={int(width * scale)}:-1,"
            f"colorchannelmixer=aa={opacity:.3f}[wm];"
            f"[{in_label}][wm]overlay={pos}:format=auto[vwm]")
    return frag, "vwm"


def _pre_crop(trim_x, trim_y):
    """Symmetric border trim before styling; even dimensions for yuv420."""
    if not trim_x and not trim_y:
        return None
    w = f"trunc(iw*{(100 - 2 * trim_x) / 100:.4f}/2)*2"
    h = f"trunc(ih*{(100 - 2 * trim_y) / 100:.4f}/2)*2"
    return f"crop={w}:{h}"


RESOLUTIONS = {"1080", "4k"}
ORIENTATIONS = {"portrait", "landscape"}
STYLES = {"crop", "blur"}
ZOOMS = {"none", "in"}
CAPTION_SOURCES = {"auto", "manual"}


PREVIEW_SHORT, PREVIEW_FPS = 540, 30.0   # draft previews: 540x960 / 960x540, fps capped, proxy profile, no loudnorm


def _dims(resolution, orientation, preview=False):
    if preview:
        return (PREVIEW_SHORT * 16 // 9, PREVIEW_SHORT) if orientation == "landscape" else (PREVIEW_SHORT, PREVIEW_SHORT * 16 // 9)
    if orientation == "landscape":
        return (1920, 1080) if resolution == "1080" else (3840, 2160)
    return (1080, 1920) if resolution == "1080" else (2160, 3840)


def _fps(tools: Tools, src, preview: bool) -> float:
    fps = tools.probe_fps(src)
    return min(fps, PREVIEW_FPS) if preview else fps


# Rotate the source before framing (captions burn on afterwards, staying upright).
ROTATIONS = {"none", "right", "left", "180"}
_ROTATE_FILTER = {
    "right": "transpose=1",              # 90° clockwise
    "left": "transpose=2",               # 90° counter-clockwise
    "180": "transpose=1,transpose=1",
}


def _window(w_expr: str, h_expr: str, crop_x: float, crop_y: float, crop_zoom: float) -> str:
    """A crop of `w_expr` × `h_expr` (divided by the zoom) placed by crop_x /
    crop_y across the free room — the draggable box in the Frame step."""
    z = max(1.0, float(crop_zoom or 1.0))
    cx, cy = min(1.0, max(0.0, float(crop_x))), min(1.0, max(0.0, float(crop_y)))
    wz = f"({w_expr})/{z:.4f}" if z > 1.0001 else w_expr
    hz = f"({h_expr})/{z:.4f}" if z > 1.0001 else h_expr
    return f"crop=w={wz}:h={hz}:x=(iw-out_w)*{cx:.3f}:y=(ih-out_h)*{cy:.3f}"


def export_filter(style, vivid_amount, trim_x=0.0, trim_y=0.0, fg_crop=0.0,
                  width=1080, height=1920, rotate="none", look="none",
                  look_sharp=50, grade="none", in_label="0:v", pre_chain="",
                  crop_x=0.5, crop_y=0.5, crop_zoom=1.0):
    rot = _ROTATE_FILTER.get(rotate)
    windowed = float(crop_zoom or 1.0) > 1.0001 or abs(float(crop_x) - 0.5) > 0.001 or abs(float(crop_y) - 0.5) > 0.001
    pre = _pre_crop(trim_x, trim_y)
    # Source-prep chain applied first: (segment timing), rotate, then border trim.
    prep = ",".join(p for p in (pre_chain, rot, pre) if p)
    # Grade chain: vivid boost, then colour grade, then the stylized look.
    grade_parts = []
    if vivid_amount:
        grade_parts.append(_vivid_filter(vivid_amount))
    grade_f = _grade_filter(grade)
    if grade_f:
        grade_parts.append(grade_f)
    look_f = _look_filter(look, look_sharp)
    if look_f:
        grade_parts.append(look_f)
    grade_chain = ("," + ",".join(grade_parts)) if grade_parts else ""
    # Blur radius scales with the frame's short side so it's never under-blurred.
    sigma = round(24 * min(width, height) / 1080, 1)
    ar = width / height  # target aspect
    if style == "blur":
        # Blurred-pad: the frame fills a blurred WxH canvas, the video is
        # scaled to fit and overlaid centered. fg_crop trims the video's
        # sides so it sits taller in the frame; the blur stays full-frame.
        fg = ""
        if float(crop_zoom or 1.0) > 1.0001:
            # zoom into the picture on the pad: a window of the picture's own aspect
            fg = _window("iw", "ih", crop_x, crop_y, crop_zoom) + ","
        if fg_crop:
            fg += f"crop=trunc(iw*{(100 - 2 * fg_crop) / 100:.4f}/2)*2:ih,"
        fg += (f"scale={width}:{height}:force_original_aspect_ratio=decrease"
               ":force_divisible_by=2")
        fg += grade_chain
        head = f"[{in_label}]{prep},split=2" if prep else f"[{in_label}]split=2"
        return (
            f"{head}[bgin][fgin];"
            f"[bgin]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma={sigma},eq=brightness=-0.08[bg];"
            f"[fgin]{fg}[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2"
        )
    # Crop to the target aspect (centred unless the window was moved / zoomed), then scale.
    if windowed:
        vf = _window(f"min(iw\\,ih*{ar:.5f})", f"min(ih\\,iw/{ar:.5f})", crop_x, crop_y, crop_zoom) + f",scale={width}:{height}"
    else:
        vf = (f"crop=min(iw\\,ih*{ar:.5f}):min(ih\\,iw/{ar:.5f}),"
              f"scale={width}:{height}")
    if prep:
        vf = prep + "," + vf
    vf += grade_chain
    return vf


# xfade transitions we expose (ffmpeg names), keyed by the friendly payload name.
TRANSITIONS = {
    "cut": None,
    "fade": "fade", "fadeblack": "fadeblack", "fadewhite": "fadewhite", "dissolve": "dissolve",
    "wipeleft": "wipeleft", "wiperight": "wiperight", "wipeup": "wipeup", "wipedown": "wipedown",
    "slideleft": "slideleft", "slideright": "slideright", "slideup": "slideup", "slidedown": "slidedown",
    "smoothleft": "smoothleft", "smoothright": "smoothright",
    "zoomin": "zoomin", "circleopen": "circleopen", "circleclose": "circleclose", "radial": "radial",
    "pixelize": "pixelize", "hblur": "hblur", "squeezeh": "squeezeh", "squeezev": "squeezev",
}


@dataclass
class RenderSettings:
    """The v1 ExportBody shape (minus `path`); also the render job payload.
    Either a single range (start/end) or a `segments` list (sequence render)."""
    start: float | None = None
    end: float | None = None
    segments: list = field(default_factory=list)     # [{"start","end","speed","zoom_markers"}]
    transition: dict = field(default_factory=dict)   # {"type": "fade", "duration": 0.35}
    style: str = "blur"
    vivid_amount: int = 0
    trim_x: float = 0.0
    trim_y: float = 0.0
    fg_crop: float = 0.0
    captions: bool = False
    caption_source: str = "auto"
    caption_pos: str = "bottom"
    caption_style: str = "karaoke"
    resolution: str = "1080"
    codec: str = "h264"
    orientation: str = "portrait"
    rotate: str = "none"
    rotate_captions: bool = False
    loudness: bool = False
    zoom: str = "none"
    look: str = "none"
    look_sharp: int = 50
    grade: str = "none"
    music: str = ""            # music track file name (resolved by the adapter)
    music_gain: int = 60
    duck: str | bool = "medium"   # off | light | medium | heavy (bool = the old setting, see duck_mode)
    source_audio: str = "keep"    # a plain range's own sound: keep | mute (per shot in `segments`)
    source_gain_db: float = 0.0
    # Recipe-only extras (Phase 3). All optional; files are resolved by the adapter.
    watermark: dict | None = None      # {"file", "position", "scale", "opacity", "margin"}
    sfx: list = field(default_factory=list)          # [{"file", "at", "gain"}] clip-relative seconds
    zoom_markers: list = field(default_factory=list) # [{"at", "duration", "zoom"}]
    shake_markers: list = field(default_factory=list) # [{"at", "duration", "intensity"}]
    playback: str = "forward"        # forward | reverse | bounce (forward, then rewind)
    reverse_speed: float = 1.0       # speed of the rewind leg
    crop_x: float = 0.5              # crop window position (0..1) and zoom (1..3)
    crop_y: float = 0.5
    crop_zoom: float = 1.0
    effects: dict = field(default_factory=dict)   # see effects_filter()
    fx: list = field(default_factory=list)         # [{"file","at","opacity","blend","flip","speed"}] resolved by the adapter
    peak_s: float | None = None      # the moment, source seconds (docs/PLAYBOOK.md); the music drop is aligned to it
    hook_text: str | None = None     # burned on frame 1 (Hook style); never filled from Gemini on the backend
    payoff_text: str | None = None   # burned on the peak (Payoff style)
    extra: dict = field(default_factory=dict)

    @property
    def has_overlay_text(self) -> bool:
        return bool((self.hook_text or "").strip() or (self.payoff_text or "").strip())

    @property
    def is_sequence(self) -> bool:
        return bool(self.segments)

    @property
    def range_start(self) -> float:
        return float(self.segments[0]["start"]) if self.segments else float(self.start or 0)

    @property
    def range_end(self) -> float:
        return float(self.segments[-1]["end"]) if self.segments else float(self.end or 0)

    def layout(self) -> list[dict]:
        """Output-time layout: the sequence's shots, or the single range as one
        shot at speed 1 (its forward leg; bounce/reverse legs come after)."""
        if self.segments:
            return sequence_layout(self.segments, self.transition)[0]
        start, end = float(self.start or 0), float(self.end or 0)
        return [{"start": start, "end": end, "speed": 1.0, "len": end - start, "offset": 0.0,
                 "zoom_markers": [], "shake_markers": [], "playback": self.playback, "reverse_speed": self.reverse_speed}]

    def validate(self) -> None:
        if self.style not in STYLES:
            raise ValueError("Style must be 'crop' or 'blur'.")
        if self.peak_s is not None and float(self.peak_s) < 0:
            raise ValueError("The peak must be at or after 0 s.")
        if self.segments:
            for i, seg in enumerate(self.segments, 1):
                a, b = float(seg.get("start", -1)), float(seg.get("end", -1))
                if a < 0 or b <= a:
                    raise ValueError(f"Segment {i}: end time must be after start time.")
                sp = float(seg.get("speed", 1.0) or 1.0)
                if not (SHOT_SPEED_MIN <= sp <= SHOT_SPEED_MAX):
                    raise ValueError(f"Segment {i}: speed must be between {SHOT_SPEED_MIN:g} and {SHOT_SPEED_MAX:g}.")
                if seg.get("reverse") and b - a > MAX_REVERSE_SHOT_S:
                    raise ValueError(f"Shot {i}: a reversed shot can be at most {MAX_REVERSE_SHOT_S:g} s of source ({b - a:.1f} s).")
                pb = seg.get("playback", "forward") or "forward"
                if pb not in PLAYBACKS:
                    raise ValueError(f"Segment {i}: playback must be forward, reverse or bounce.")
                if pb != "forward" and (b - a) / sp > MAX_REVERSE_SECONDS:
                    raise ValueError(f"Segment {i}: reverse and bounce need a shot of {MAX_REVERSE_SECONDS:.0f} seconds or less (after speed).")
                own = seg.get("transition")
                if own:
                    if own.get("type", "cut") not in TRANSITIONS:
                        raise ValueError(f"Segment {i}: unknown transition {own.get('type')!r}.")
                    od = float(own.get("duration", 0.35) or 0.35)
                    if not (0.1 <= od <= 2.0):
                        raise ValueError(f"Segment {i}: transition length must be between 0.1 and 2 seconds.")
            t = (self.transition or {}).get("type", "cut")
            if t not in TRANSITIONS:
                raise ValueError("Unknown transition: " + str(t))
            d = float((self.transition or {}).get("duration", 0.35) or 0.35)
            if not (0.1 <= d <= 2.0):
                raise ValueError("Transition duration must be between 0.1 and 2 seconds.")
        else:
            if self.start is None or self.end is None or self.start < 0 or self.end <= self.start:
                raise ValueError("End time must be after start time.")
            if self.playback not in PLAYBACKS:
                raise ValueError("Playback must be forward, reverse or bounce.")
            if self.playback != "forward" and self.end - self.start > MAX_REVERSE_SECONDS:
                raise ValueError(f"Reverse and bounce need a range of {MAX_REVERSE_SECONDS:.0f} seconds or less.")
            if self.playback == "reverse" and self.captions:
                raise ValueError("Captions can't follow a reversed clip — turn them off or use bounce.")
        if not (0 <= self.trim_x <= 40 and 0 <= self.trim_y <= 40):
            raise ValueError("Trim must be between 0 and 40 percent.")
        if not (0 <= self.fg_crop <= 40):
            raise ValueError("Video crop must be between 0 and 40 percent.")
        if not (0 <= self.crop_x <= 1 and 0 <= self.crop_y <= 1):
            raise ValueError("Crop position must be between 0 and 1.")
        if not (1 <= self.crop_zoom <= 3):
            raise ValueError("Crop zoom must be between 1 and 3.")
        for key in ("vignette", "grain", "glow", "aberration", "halation", "sharpen"):
            v = (self.effects or {}).get(key, 0) or 0
            if not (0 <= float(v) <= 100):
                raise ValueError(f"Effect {key} must be between 0 and 100.")
        if str((self.effects or {}).get("letterbox", "none")) not in LETTERBOX_BARS:
            raise ValueError("Letterbox must be none, thin, cinema or wide.")
        if self.source_audio not in SOURCE_AUDIO:
            raise ValueError("Source audio must be keep or mute.")
        if not (-30 <= float(self.source_gain_db) <= 6):
            raise ValueError("Source gain must be between -30 and +6 dB.")
        if self.duck not in (True, False, None) and self.duck not in DUCK_PRESETS and self.duck != "off":
            raise ValueError("Duck must be off, light, medium or heavy.")
        for i, seg in enumerate(self.segments, 1):
            if (seg.get("source_audio", "keep") or "keep") not in SOURCE_AUDIO:
                raise ValueError(f"Segment {i}: source audio must be keep or mute.")
            if not (-30 <= float(seg.get("source_gain_db", 0.0) or 0.0) <= 6):
                raise ValueError(f"Segment {i}: source gain must be between -30 and +6 dB.")
        if self.caption_source not in CAPTION_SOURCES:
            raise ValueError("Caption source must be 'auto' or 'manual'.")
        if self.caption_pos not in CAPTION_POS_NAMES:
            raise ValueError("Caption position must be bottom, middle, or top.")
        if self.orientation not in ORIENTATIONS:
            raise ValueError("Orientation must be portrait or landscape.")
        if self.rotate not in ROTATIONS:
            raise ValueError("Rotate must be none, right, left, or 180.")
        if self.zoom not in ZOOMS:
            raise ValueError("Zoom must be none or in.")
        if self.look not in LOOKS:
            raise ValueError("Look must be none or hdr.")
        if not (0 <= self.look_sharp <= 100):
            raise ValueError("Look sharpness must be between 0 and 100.")
        if self.grade not in GRADES:
            raise ValueError("Unknown colour grade.")
        if self.caption_style not in CAPTION_STYLES:
            raise ValueError("Caption style must be one of: " + ", ".join(CAPTION_STYLES))
        if self.resolution not in RESOLUTIONS:
            raise ValueError("Resolution must be one of: " + ", ".join(RESOLUTIONS))
        if not (0 <= self.vivid_amount <= 100):
            raise ValueError("Vivid amount must be between 0 and 100.")


def output_name(stem: str, s: RenderSettings, has_music: bool, aligned: bool = False) -> str:
    """v1's descriptive output filename: <stem>_9x16_12s-40s_blur_vivid60_cap.mp4
    `aligned` = the music drop was aligned to the peak (adds _drop so aligned
    and unaligned renders of the same settings never overwrite each other)."""
    amount = int(s.vivid_amount)
    suffix = f"_vivid{amount}" if amount else ""
    if s.trim_x or s.trim_y:
        suffix += "_trim"
    if s.fg_crop:
        suffix += f"_z{int(s.fg_crop)}"
    if s.crop_zoom > 1.0001 or abs(s.crop_x - 0.5) > 0.001 or abs(s.crop_y - 0.5) > 0.001:
        suffix += f"_win{int(round(s.crop_x * 100))}-{int(round(s.crop_y * 100))}" + (f"x{s.crop_zoom:.2f}".replace(".", "") if s.crop_zoom > 1.0001 else "")
    if s.captions:
        suffix += "_cap"
        if s.caption_source == "manual":
            suffix += "m"
        if s.caption_style != "karaoke":
            suffix += f"-{s.caption_style[:4]}"
        if s.caption_pos != "bottom":
            suffix += f"-{s.caption_pos[:3]}"
    if s.has_overlay_text:
        suffix += "_hook"
    if s.codec != "h264":
        suffix += f"_{s.codec}"
    if s.resolution != "1080":
        suffix += f"_{s.resolution}"
    if s.rotate != "none":
        suffix += f"_rot{s.rotate}"
        if s.rotate_captions:
            suffix += "cap"
    if s.zoom != "none":
        suffix += "_zoom"
    if s.look != "none":
        suffix += f"_{s.look}"
    if s.grade != "none":
        suffix += f"_{s.grade}"
    if s.loudness:
        suffix += "_norm"
    if has_music:
        suffix += "_music"
        if aligned:
            suffix += "_drop"
    if s.watermark:
        suffix += "_wm"
    if s.sfx:
        suffix += "_sfx"
    if s.zoom_markers:
        suffix += f"_punch{len(s.zoom_markers)}"
    if s.shake_markers:
        suffix += f"_shake{len(s.shake_markers)}"
    if effects_active(s.effects):
        on = [k for k in EFFECT_KEYS if (s.effects or {}).get(k) not in (0, None, False, "none")]
        suffix += "_fx-" + "-".join(x[:4] for x in on)
    if s.fx:
        suffix += f"_ovl{len(s.fx)}"
    if s.segments:
        if any((seg.get("playback") or "forward") != "forward" for seg in s.segments):
            suffix += "_bounce"
    elif s.playback != "forward":
        suffix += "_bounce" if s.playback == "bounce" else "_rev"
    aspect = "16x9" if s.orientation == "landscape" else "9x16"
    if s.segments:
        t = (s.transition or {}).get("type", "cut")
        own = {(seg.get("transition") or {}).get("type") for seg in s.segments[:-1] if seg.get("transition")}
        if own - {t}:
            t = "mix"
        return f"{stem}_{aspect}_seq{len(s.segments)}_{int(s.range_start)}s-{int(s.range_end)}s_{t}_{s.style}{suffix}.mp4"
    return f"{stem}_{aspect}_{int(s.start)}s-{int(s.end)}s_{s.style}{suffix}.mp4"


def caption_orientation(s: RenderSettings) -> str:
    """The canvas captions are built on: flipped when a 90° rotation is applied
    to the finished frame (rotate_captions), else the output orientation."""
    if s.rotate_captions and s.rotate in ("right", "left"):
        return "landscape" if s.orientation == "portrait" else "portrait"
    return s.orientation


def captions_warning(s: RenderSettings) -> str | None:
    """Pure: 'hook needs 3 lines' etc. when a block cannot fit two lines at its floor."""
    if not s.has_overlay_text:
        return None
    return fit_warning(s.hook_text, s.payoff_text, s.caption_style, caption_orientation(s))


# ---------------------------------------------------------------- music / drop alignment

MUSIC_FADE_S = 0.08   # fade the bed out over the last 80 ms so a hard end never clicks


def source_to_output(t_source: float, layout: list[dict]) -> float | None:
    """Source seconds → output seconds through the shot layout (the maths
    remap_transcript uses: per-shot offset + retimed distance from the shot's
    start). The first shot containing t wins; None when no shot does."""
    t = float(t_source)
    for L in layout:
        if float(L["start"]) <= t <= float(L["end"]):
            sp = float(L.get("speed", 1.0) or 1.0)
            if L.get("reverse"):   # time runs backwards inside a reversed shot
                return float(L["offset"]) + (float(L["end"]) - t) / sp
            return float(L["offset"]) + (t - float(L["start"])) / sp
    return None


def music_offset(drop_s: float, peak_out_s: float) -> tuple[float, int]:
    """How to place the track so its drop lands on the peak: seek into the
    track (drop later than the peak) or delay its start (drop earlier)."""
    seek_s = max(0.0, float(drop_s) - float(peak_out_s))
    delay_ms = max(0, int(round((float(peak_out_s) - float(drop_s)) * 1000)))
    return seek_s, delay_ms


def music_plan(s: RenderSettings, music_drop_s: float | None, has_music: bool = True) -> dict:
    """Pure: whether and how the bed is aligned for these settings.
    {"aligned", "reason", "seek_s", "delay_ms", "drop_at_output_s", "peak_out_s"}."""
    no = lambda reason: {"aligned": False, "reason": reason, "seek_s": None, "delay_ms": None,  # noqa: E731
                         "drop_at_output_s": None, "peak_out_s": None}
    if not has_music or not s.music:
        return no("no music track")
    if music_drop_s is None:
        return no("the track has no drop (no beat grid, grid out of date, or none detected)")
    if s.peak_s is None:
        return no("the clip has no peak")
    peak_out = source_to_output(float(s.peak_s), s.layout())
    if peak_out is None:
        return no("the peak falls outside every shot" if s.is_sequence else "the peak is outside the range")
    seek_s, delay_ms = music_offset(float(music_drop_s), peak_out)
    return {"aligned": True, "reason": None, "seek_s": round(seek_s, 3), "delay_ms": delay_ms,
            "drop_at_output_s": round(peak_out, 3), "peak_out_s": round(peak_out, 3)}


def _music_inputs(music_path: Path, idx: int, gain: float, out_len: float,
                  seek_s: float | None = None, delay_ms: int | None = None) -> tuple[list[str], str]:
    """(ffmpeg input args, filter chain ending in [mus]) for the music bed.
    Aligned (seek_s given): input-side seek, no loop; adelay when the drop
    must wait for the peak; apad so the track never ends before the video.
    Unaligned: the old infinite loop. Both: gain, then an 80 ms fade-out at
    the very end (no fade-in)."""
    fade = f"afade=t=out:st={max(0.0, float(out_len) - MUSIC_FADE_S):.3f}:d={MUSIC_FADE_S:.2f}"
    if seek_s is None:
        return ["-stream_loop", "-1", "-i", str(music_path)], f"[{idx}:a]volume={gain},{fade}[mus]"
    parts = []
    if delay_ms:
        parts.append(f"adelay={int(delay_ms)}|{int(delay_ms)}")
    parts += ["apad", f"volume={gain}", fade]
    return ["-ss", f"{float(seek_s):.3f}", "-i", str(music_path)], f"[{idx}:a]" + ",".join(parts) + "[mus]"


def run_export(src: Path, out_path: Path, s: RenderSettings, tools: Tools, encoder: str,
               report: Report, should_cancel: ShouldCancel,
               transcript: dict | None = None, manual_captions: dict | None = None,
               music_path: Path | None = None, watermark_path: Path | None = None,
               sfx_paths: list[tuple[Path, float, float]] | None = None,
               fx_paths: list[tuple] | None = None, music_drop_s: float | None = None,
               preview: bool = False) -> Path:
    """Render one clip (portrait 9:16 or landscape 16:9) to `out_path`.
    `sfx_paths` = [(file, at_seconds, gain_0_100)]; `fx_paths` = overlay
    effect clips [(file, at, opacity, blend, flip, speed)]; `music_drop_s` =
    the track's drop (seconds into the track) to align with `s.peak_s`.
    `preview` = a 540 px draft: same graph, smaller frame, fps <= 30, proxy
    encoder profile, no loudnorm. Raises Cancelled / RuntimeError. Returns out_path."""
    s.validate()
    src = Path(src)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if s.is_sequence:
        return run_sequence(src, out_path, s, tools, encoder, report, should_cancel,
                            transcript=transcript, manual_captions=manual_captions, music_path=music_path,
                            watermark_path=watermark_path, sfx_paths=sfx_paths, fx_paths=fx_paths,
                            music_drop_s=music_drop_s, preview=preview)
    start, end = float(s.start), float(s.end)
    amount = int(s.vivid_amount)
    fps = _fps(tools, src, preview)
    profile = "proxy" if preview else "final"
    loud = s.loudness and not preview

    final_w, final_h = _dims(s.resolution, s.orientation, preview)
    match_rotate = bool(s.rotate_captions) and s.rotate != "none"
    if match_rotate:
        # Build the whole frame (video + captions) in the pre-rotation
        # orientation, then rotate the composite so captions rotate WITH the
        # video. 90° swaps the build dims + caption canvas; 180° keeps them.
        if s.rotate in ("right", "left"):
            build_w, build_h = final_h, final_w
            build_orient = "landscape" if s.orientation == "portrait" else "portrait"
        else:
            build_w, build_h = final_w, final_h
            build_orient = s.orientation
        source_rotate, composite_rotate = "none", s.rotate
    else:
        build_w, build_h = final_w, final_h
        build_orient = s.orientation
        source_rotate, composite_rotate = s.rotate, "none"

    filt = export_filter(s.style, amount, s.trim_x, s.trim_y, s.fg_crop,
                         build_w, build_h, source_rotate, s.look, s.look_sharp, s.grade,
                         crop_x=s.crop_x, crop_y=s.crop_y, crop_zoom=s.crop_zoom)
    out_len = playback_len(end - start, 1.0, s.playback, s.reverse_speed)
    if s.playback != "forward":
        filt += _bounce_video("pb", s.playback, s.reverse_speed, fps)
    # Zoom the framed video before captions/rotation so captions don't zoom.
    if s.zoom_markers:
        filt += "," + _punch_filter(build_w, build_h, fps, out_len, s.zoom_markers,
                                    base_target=1.12 if s.zoom == "in" else None)
    elif s.zoom == "in":
        filt += "," + _zoom_filter(build_w, build_h, fps, out_len)
    elif preview and tools.probe_fps(src) > PREVIEW_FPS:
        filt += f",fps={PREVIEW_FPS:.4f}"   # zoompan already pins the rate; otherwise cap it here
    if s.shake_markers:
        filt += "," + _shake_filter(build_w, build_h, fps, s.shake_markers)
    filt += effects_filter(s.effects, build_w, build_h)

    ass_file = None
    peak_out = source_to_output(float(s.peak_s), s.layout()) if s.peak_s is not None else None
    if s.captions or s.has_overlay_text:
        if not tools.has_subtitles_filter():
            raise RuntimeError("This ffmpeg build can't burn captions (no libass). "
                               "Use a full build (Gyan full on Windows, ffmpeg-full on macOS).")
        fd, ass_file = tempfile.mkstemp(suffix=".ass")
        os.close(fd)
        hp = {"hook_text": s.hook_text, "payoff_text": s.payoff_text, "peak_out_s": peak_out}
        if not s.captions:
            n = write_overlay_ass(s.hook_text, s.payoff_text, peak_out, end - start, ass_file,
                                  position=s.caption_pos, style=s.caption_style, orientation=build_orient)
        elif s.caption_source == "manual":
            if not manual_captions:
                raise RuntimeError("No manual captions yet — add them in the caption editor.")
            n = write_manual_captions_ass(manual_captions, start, end, ass_file,
                                          position=s.caption_pos, style=s.caption_style,
                                          orientation=build_orient, **hp)
        else:
            if not transcript:
                raise RuntimeError("No transcript yet — run Transcribe first.")
            n = write_captions_ass(transcript, start, end, ass_file,
                                   position=s.caption_pos, style=s.caption_style,
                                   orientation=build_orient, **hp)
        if n > 0:
            filt += "," + subtitles_filter_path(ass_file)

    # Matched rotation: turn the finished frame (video + burned captions).
    if composite_rotate != "none":
        filt += "," + _ROTATE_FILTER[composite_rotate]

    loudnorm = "loudnorm=I=-14:TP=-1.5:LRA=11"
    inputs = [*encoders.decode_args(encoder), "-ss", str(start), "-to", str(end), "-i", str(src)]
    next_input = 1

    # ---- video graph: always a filter_complex ending in [v] ----------------
    vgraph = filt if s.style == "blur" else f"[0:v]{filt}"
    vgraph, next_input = _finish_video(vgraph, inputs, next_input, final_w, final_h, fps, s, watermark_path, fx_paths)

    # ---- audio graph: source (+ ducked music bed) (+ sfx layers) -----------
    use_music = bool(music_path and Path(music_path).is_file())
    sfx_paths = [(p, at, g) for p, at, g in (sfx_paths or []) if Path(p).is_file()]
    aparts: list[str] = []
    asrc = "[0:a]"
    src_label = "0:a"
    # The clip's own sound: keep at a gain, or mute (also auto-muted for reversed playback).
    own = shot_audio({"speed": 1.0, "playback": s.playback, "source_audio": s.source_audio, "source_gain_db": s.source_gain_db})
    if own["mode"] == "mute" or abs(own["gain_db"]) > 1e-6:
        vol = "0" if own["mode"] == "mute" else f"{own['gain_db']:.1f}dB"
        aparts.append(f"[0:a]volume={vol}[avol]")
        asrc, src_label = "[avol]", "avol"
    if s.playback != "forward":
        # the source audio gets the same rewind as the picture
        aparts.append(_bounce_audio(src_label, "asrc", "qb", s.playback, s.reverse_speed))
        asrc = "[asrc]"
    mix_inputs = [asrc]
    duck = duck_mode(s.duck)
    if use_music:
        gain = round(max(0.0, min(s.music_gain, 100.0)) / 100.0 * 1.2, 3)
        plan = music_plan(s, music_drop_s, has_music=True)
        margs, mchain = _music_inputs(music_path, next_input, gain, out_len, plan["seek_s"], plan["delay_ms"])
        inputs += margs
        aparts.append(mchain)
        next_input += 1
        if duck != "off":
            # Duck the music under the (post-gain) source audio via sidechain compression: muted shots don't duck.
            if asrc != "[0:a]":
                k = next(i for i, part in enumerate(aparts) if part.endswith(f"{asrc}"))
                aparts[k] = aparts[k][: -len(asrc)] + "[asrc0]"
                aparts.insert(k + 1, "[asrc0]asplit=2[asrc][asrcB]")
                mix_inputs = ["[asrc]"]
                aparts.append(f"[mus][asrcB]{duck_filter(duck)}[duckmus]")
            else:
                aparts.append(f"[mus][0:a]{duck_filter(duck)}[duckmus]")
            mix_inputs.append("[duckmus]")
        else:
            mix_inputs.append("[mus]")
    for i, (p, at, g) in enumerate(sfx_paths):
        inputs += ["-i", str(p)]
        ms = int(max(0.0, at) * 1000)
        vol = round(max(0.0, min(g, 100.0)) / 100.0 * 1.5, 3)
        aparts.append(f"[{next_input}:a]adelay={ms}|{ms},volume={vol}[sfx{i}]")
        mix_inputs.append(f"[sfx{i}]")
        next_input += 1

    if len(mix_inputs) > 1:
        # v1's music mix used amix's default normalisation (2 inputs); with sfx
        # layers on top we keep the source at full level instead.
        norm = ":normalize=0" if sfx_paths else ""
        aparts.append("".join(mix_inputs) + f"amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0{norm}[amix]")
        aparts.append(f"[amix]{loudnorm}[a]" if loud else "[amix]anull[a]")
        graph = vgraph + ";" + ";".join(aparts)
        av_args = ["-filter_complex", graph, "-map", "[v]", "-map", "[a]"]
    elif asrc != "[0:a]":
        aparts.append(f"{asrc}{loudnorm}[a]" if loud else f"{asrc}anull[a]")
        av_args = ["-filter_complex", vgraph + ";" + ";".join(aparts), "-map", "[v]", "-map", "[a]"]
    else:
        av_args = ["-filter_complex", vgraph, "-map", "[v]", "-map", "0:a?"] + (["-af", loudnorm] if loud else [])

    cmd = [
        tools.ffmpeg, "-y", *inputs, *av_args,
        *encoders.video_args(encoder, profile, "h264" if preview else s.codec), *encoders.AUDIO_ARGS, *encoders.MP4_ARGS,
        "-progress", "pipe:1", "-nostats", "-loglevel", "error",
        str(out_path),
    ]
    try:
        tools.run_progress(cmd, out_len, report, should_cancel, note="rendering")
        return out_path
    except BaseException:
        out_path.unlink(missing_ok=True)
        raise
    finally:
        if ass_file:
            Path(ass_file).unlink(missing_ok=True)


# ---------------------------------------------------------------- sequences

def _atempo_chain(speed: float) -> str:
    """atempo only accepts 0.5–2.0 per instance; chain for the rest."""
    parts = []
    sp = speed
    while sp > 2.0:
        parts.append("atempo=2.0"); sp /= 2.0
    while sp < 0.5:
        parts.append("atempo=0.5"); sp /= 0.5
    parts.append(f"atempo={sp:.4f}")
    return ",".join(parts)


def boundary_transition(prev_seg: dict, default: dict) -> dict:
    """The transition between `prev_seg` and the shot after it: the shot's own
    `transition` when set, else the montage default. Returns {"type", "kind"
    (ffmpeg xfade name or None for a cut), "d"}."""
    t = prev_seg.get("transition") or default or {}
    typ = t.get("type", "cut") if t else "cut"
    kind = TRANSITIONS.get(typ)
    d = float(t.get("duration", 0.35) or 0.35) if kind else 0.0
    return {"type": typ if kind else "cut", "kind": kind, "d": d}


def sequence_layout(segments: list[dict], transition: dict) -> tuple[list[dict], float, list[dict]]:
    """Output-time layout: for each segment its speed, output length and start
    offset in the assembled clip. Boundary k (between shot k and k+1) has its
    own transition — the shot's `transition` or the montage default — and its
    overlap `d` is clamped to half of the shorter neighbour. Returns
    (layout, total_len, bounds) with one bounds entry per boundary."""
    lens = []
    for seg in segments:
        sp = float(seg.get("speed", 1.0) or 1.0)
        lens.append(playback_len(float(seg["end"]) - float(seg["start"]), sp,
                                 seg.get("playback", "forward") or "forward", float(seg.get("reverse_speed", 1.0) or 1.0)))
    bounds = []
    for k in range(1, len(segments)):
        b = boundary_transition(segments[k - 1], transition)
        if b["d"]:
            b["d"] = min(b["d"], lens[k - 1] / 2.0, lens[k] / 2.0)
        bounds.append(b)
    layout, offset = [], 0.0
    for k, (seg, ln) in enumerate(zip(segments, lens)):
        layout.append({"start": float(seg["start"]), "end": float(seg["end"]),
                       "speed": float(seg.get("speed", 1.0) or 1.0), "len": ln, "offset": offset,
                       "zoom_markers": list(seg.get("zoom_markers") or []),
                       "shake_markers": list(seg.get("shake_markers") or []),
                       "playback": seg.get("playback", "forward") or "forward",
                       "reverse_speed": float(seg.get("reverse_speed", 1.0) or 1.0),
                       "reverse": bool(seg.get("reverse")), "smooth": bool(seg.get("smooth"))})
        offset += ln - (bounds[k]["d"] if k < len(bounds) else 0.0)
    total = (layout[-1]["offset"] + layout[-1]["len"]) if layout else 0.0
    return layout, total, bounds


def remap_transcript(transcript: dict, layout: list[dict]) -> dict:
    """Move transcript word times from source time into sequence time
    (per-segment offset + speed), dropping words outside every segment."""
    segs_out = []
    for seg in transcript.get("segments", []):
        words_out = []
        for w in seg.get("words") or []:
            for L in layout:
                if L.get("reverse"):
                    continue   # backwards speech is noise: no captions inside a reversed shot
                if L["start"] <= w["s"] < L["end"]:
                    ns = L["offset"] + (w["s"] - L["start"]) / L["speed"]
                    ne = L["offset"] + (min(w["e"], L["end"]) - L["start"]) / L["speed"]
                    words_out.append({"w": w["w"], "s": round(ns, 2), "e": round(max(ne, ns + 0.05), 2)})
                    break
        if words_out:
            segs_out.append({"start": words_out[0]["s"], "end": words_out[-1]["e"],
                             "text": " ".join(x["w"] for x in words_out), "words": words_out})
    return {**transcript, "segments": segs_out}


def remap_manual(manual: dict, layout: list[dict]) -> dict:
    items = []
    for it in manual.get("items", []):
        st = float(it["start"])
        for L in layout:
            if L.get("reverse"):
                continue
            if L["start"] <= st < L["end"]:
                items.append({"text": it["text"], "start": round(L["offset"] + (st - L["start"]) / L["speed"], 2),
                              "duration": round(float(it.get("duration", 3)) / L["speed"], 2)})
                break
    return {**manual, "items": items}


def sequence_graph(s: RenderSettings, layout: list[dict], bounds: list[dict], fps: float, build_w: int, build_h: int,
                   source_rotate: str, preview: bool = False) -> tuple[list[str], str, str, str]:
    """Build (per-input args, filter graph up to [vseq]/[aseq], vlabel, alabel)
    for the segments: seek each range as its own input, retime, frame, punch,
    shake, then join shot by shot — xfade/acrossfade for a transition, concat
    for a hard cut — using each boundary's own transition."""
    inputs: list[str] = []
    parts: list[str] = []
    n = len(layout)
    for k, L in enumerate(layout):
        inputs += ["-ss", f"{L['start']:.3f}", "-to", f"{L['end']:.3f}", "-i", "{SRC}"]
        pre = shot_retime(L, fps, preview)
        filt = export_filter(s.style, int(s.vivid_amount), s.trim_x, s.trim_y, s.fg_crop, build_w, build_h,
                             source_rotate, s.look, s.look_sharp, s.grade, in_label=f"{k}:v", pre_chain=pre,
                             crop_x=s.crop_x, crop_y=s.crop_y, crop_zoom=s.crop_zoom)
        chain = filt if s.style == "blur" else f"[{k}:v]{filt}"
        pb = L.get("playback", "forward")
        if pb != "forward":
            chain += _bounce_video(f"p{k}", pb, L.get("reverse_speed", 1.0), fps)
        if L["zoom_markers"]:
            chain += "," + _punch_filter(build_w, build_h, fps, L["len"], L["zoom_markers"])
        if L.get("shake_markers"):
            chain += "," + _shake_filter(build_w, build_h, fps, L["shake_markers"])
        parts.append(f"{chain},format=yuv420p,setsar=1,settb=AVTB[v{k}]")
        a = f"[{k}:a]asetpts=PTS-STARTPTS"
        if abs(L["speed"] - 1.0) > 1e-3:
            a += "," + _atempo_chain(L["speed"])
        if pb != "forward":
            parts.append(f"{a}[q{k}]")
            parts.append(_bounce_audio(f"q{k}", f"r{k}", f"q{k}", pb, L.get("reverse_speed", 1.0)))
            a = f"[r{k}]anull"
        parts.append(f"{a},aformat=sample_rates=48000:channel_layouts=stereo,asettb=AVTB[a{k}]")

    # Per-shot source audio (mute / gain) as output-time windows on the assembled stream.
    windows = volume_windows(layout, s.segments)
    if n == 1:
        parts.append("[v0]null[vseq]")
        parts.append(f"[a0]{windows or 'anull'}[aseq]")
        return inputs, ";".join(parts), "vseq", "aseq"
    vprev, aprev = "v0", "a0"
    for k in range(1, n):
        b = bounds[k - 1]
        vout = "vseq" if k == n - 1 else f"vx{k}"
        aout = ("aseq0" if windows else "aseq") if k == n - 1 else f"ax{k}"
        if b["kind"]:
            off = layout[k]["offset"]
            parts.append(f"[{vprev}][v{k}]xfade=transition={b['kind']}:duration={b['d']:.3f}:offset={off:.3f}[{vout}]")
            parts.append(f"[{aprev}][a{k}]acrossfade=d={b['d']:.3f}:c1=tri:c2=tri[{aout}]")
        else:
            parts.append(f"[{vprev}][{aprev}][v{k}][a{k}]concat=n=2:v=1:a=1[{vout}][{aout}]")
        vprev, aprev = vout, aout
    if windows:
        parts.append(f"[aseq0]{windows}[aseq]")
    return inputs, ";".join(parts), "vseq", "aseq"


def _finish_video(vgraph: str, inputs: list[str], next_input: int, width: int, height: int, fps: float,
                  s: RenderSettings, watermark_path, fx_paths) -> tuple[str, int]:
    """Close the video graph: overlay-effect clips (blended), then the
    watermark, ending in [v]. `vgraph` arrives unlabeled."""
    layers = [l for l in (fx_paths or []) if Path(l[0]).is_file()]
    cur = None
    if layers:
        vgraph += "[vpre]"
        frag, cur, extra = _fx_chain(width, height, fps, layers, "vpre", next_input)
        inputs += extra
        next_input += len(layers)
        vgraph += ";" + frag
    if watermark_path and Path(watermark_path).is_file() and s.watermark:
        if cur:
            vgraph += ";"
        else:
            vgraph += "[vbase];"
        frag, _ = _watermark_chain(width, height, s.watermark, cur or "vbase", next_input)
        inputs += ["-i", str(watermark_path)]
        next_input += 1
        vgraph += frag.replace("[vwm]", "[v]")
    elif cur:
        vgraph += f";[{cur}]null[v]"
    else:
        vgraph += "[v]"
    return vgraph, next_input


def run_sequence(src: Path, out_path: Path, s: RenderSettings, tools: Tools, encoder: str,
                 report: Report, should_cancel: ShouldCancel,
                 transcript: dict | None = None, manual_captions: dict | None = None,
                 music_path: Path | None = None, watermark_path: Path | None = None,
                 sfx_paths: list[tuple[Path, float, float]] | None = None,
                 fx_paths: list[tuple] | None = None, music_drop_s: float | None = None,
                 preview: bool = False) -> Path:
    """Assemble several ranges of the source into one clip with transitions,
    per-segment speed and punch-ins, then the usual captions / zoom / rotation /
    watermark / music / sfx on the composite. The music drop is aligned to
    `s.peak_s` mapped through the shot layout; a peak outside every shot keeps
    the old looping bed (see music_plan). `preview`: see run_export."""
    layout, total, bounds = sequence_layout(s.segments, s.transition)
    fps = _fps(tools, src, preview)
    profile = "proxy" if preview else "final"
    loud = s.loudness and not preview
    final_w, final_h = _dims(s.resolution, s.orientation, preview)
    match_rotate = bool(s.rotate_captions) and s.rotate != "none"
    if match_rotate:
        if s.rotate in ("right", "left"):
            build_w, build_h = final_h, final_w
            build_orient = "landscape" if s.orientation == "portrait" else "portrait"
        else:
            build_w, build_h = final_w, final_h
            build_orient = s.orientation
        source_rotate, composite_rotate = "none", s.rotate
    else:
        build_w, build_h = final_w, final_h
        build_orient = s.orientation
        source_rotate, composite_rotate = s.rotate, "none"

    seg_inputs, graph, vlab, alab = sequence_graph(s, layout, bounds, fps, build_w, build_h, source_rotate, preview=preview)
    inputs = [x.replace("{SRC}", str(src)) for x in seg_inputs]
    next_input = len(layout)

    # composite video chain
    comp = []
    if s.zoom_markers:
        comp.append(_punch_filter(build_w, build_h, fps, total, s.zoom_markers,
                                  base_target=1.12 if s.zoom == "in" else None))
    elif s.zoom == "in":
        comp.append(_zoom_filter(build_w, build_h, fps, total))
    if s.shake_markers:
        comp.append(_shake_filter(build_w, build_h, fps, s.shake_markers))
    fx = effects_filter(s.effects, build_w, build_h)
    if fx:
        comp.append(fx[1:])

    ass_file = None
    peak_out = source_to_output(float(s.peak_s), layout) if s.peak_s is not None else None   # None outside every shot
    if s.captions or s.has_overlay_text:
        if not tools.has_subtitles_filter():
            raise RuntimeError("This ffmpeg build can't burn captions (no libass).")
        fd, ass_file = tempfile.mkstemp(suffix=".ass")
        os.close(fd)
        hp = {"hook_text": s.hook_text, "payoff_text": s.payoff_text, "peak_out_s": peak_out}
        if not s.captions:
            n = write_overlay_ass(s.hook_text, s.payoff_text, peak_out, total, ass_file,
                                  position=s.caption_pos, style=s.caption_style, orientation=build_orient)
        elif s.caption_source == "manual":
            if not manual_captions:
                raise RuntimeError("No manual captions yet — add them in the caption editor.")
            n = write_manual_captions_ass(remap_manual(manual_captions, layout), 0.0, total, ass_file,
                                          position=s.caption_pos, style=s.caption_style, orientation=build_orient, **hp)
        else:
            if not transcript:
                raise RuntimeError("No transcript yet — run Transcribe first.")
            n = write_captions_ass(remap_transcript(transcript, layout), 0.0, total, ass_file,
                                   position=s.caption_pos, style=s.caption_style, orientation=build_orient, **hp)
        if n > 0:
            comp.append(subtitles_filter_path(ass_file))
    if composite_rotate != "none":
        comp.append(_ROTATE_FILTER[composite_rotate])

    vgraph = f"[{vlab}]" + (",".join(comp) if comp else "null")
    vgraph, next_input = _finish_video(vgraph, inputs, next_input, final_w, final_h, fps, s, watermark_path, fx_paths)

    # composite audio: sequence audio (+ music bed) (+ sfx)
    loudnorm = "loudnorm=I=-14:TP=-1.5:LRA=11"
    use_music = bool(music_path and Path(music_path).is_file())
    sfx_paths = [(p, at, g) for p, at, g in (sfx_paths or []) if Path(p).is_file()]
    aparts: list[str] = []
    mix_inputs = [f"[{alab}]"]
    if use_music:
        gain = round(max(0.0, min(s.music_gain, 100.0)) / 100.0 * 1.2, 3)
        plan = music_plan(s, music_drop_s, has_music=True)
        margs, mchain = _music_inputs(music_path, next_input, gain, total, plan["seek_s"], plan["delay_ms"])
        inputs += margs
        aparts.append(mchain)
        next_input += 1
        if duck_mode(s.duck) != "off":
            aparts.append(f"[mus][{alab}]{duck_filter(duck_mode(s.duck))}[duckmus]")
            mix_inputs.append("[duckmus]")
        else:
            mix_inputs.append("[mus]")
    for i, (p, at, g) in enumerate(sfx_paths):
        inputs += ["-i", str(p)]
        ms = int(max(0.0, at) * 1000)
        vol = round(max(0.0, min(g, 100.0)) / 100.0 * 1.5, 3)
        aparts.append(f"[{next_input}:a]adelay={ms}|{ms},volume={vol}[sfx{i}]")
        mix_inputs.append(f"[sfx{i}]")
        next_input += 1
    if len(mix_inputs) > 1:
        norm = ":normalize=0" if sfx_paths else ""
        # the sequence audio is consumed twice when ducking (sidechain + mix): split it
        if use_music and duck_mode(s.duck) != "off":
            aparts.insert(0, f"[{alab}]asplit=2[aseqA][aseqB]")
            aparts = [x.replace(f"[mus][{alab}]", "[mus][aseqA]") for x in aparts]
            mix_inputs[0] = "[aseqB]"
        aparts.append("".join(mix_inputs) + f"amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0{norm}[amix]")
        aparts.append(f"[amix]{loudnorm}[a]" if loud else "[amix]anull[a]")
    else:
        aparts.append(f"[{alab}]{loudnorm}[a]" if loud else f"[{alab}]anull[a]")

    full = graph + ";" + vgraph + ";" + ";".join(aparts)
    cmd = [
        tools.ffmpeg, "-y", *inputs,
        "-filter_complex", full, "-map", "[v]", "-map", "[a]",
        *encoders.video_args(encoder, profile, "h264" if preview else s.codec), *encoders.AUDIO_ARGS, *encoders.MP4_ARGS,
        "-progress", "pipe:1", "-nostats", "-loglevel", "error",
        str(out_path),
    ]
    try:
        tools.run_progress(cmd, total, report, should_cancel, note=f"rendering {len(layout)} shots")
        return out_path
    except BaseException:
        out_path.unlink(missing_ok=True)
        raise
    finally:
        if ass_file:
            Path(ass_file).unlink(missing_ok=True)

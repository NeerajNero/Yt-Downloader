"""On-screen text ideas for a style edit: Gemini looks at the shots the edit
will use and the spoken lines, and writes options shaped for the style.
Short spoken lines are offered too, which needs no key."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from . import gemini
from .errors import Cancelled
from .ffmpeg import ShouldCancel, Tools

# How many hook lines each style is built around, and how they are shown.
SHAPES = {
    "bare_minimum": (2, "Line 1 plays over a slow shot, line 2 is the punchline right before the drop."),
    "like_a_taxi": (3, "Line 1 is a quiet setup, line 2 is the key phrase shown big, line 3 is one or two words that stand alone right before the drop."),
    "emotional": (1, "It is the white title bar at the top of the video, up to 8 words, like \"POV: she never got to say goodbye\". Starting with POV: is optional."),
    "flashy": (1, "It is the white title bar at the top of the video, up to 6 words, in the voice of a proud fan, like \"nothing can stop the goat\"."),
}
CUTS = "3 to 5 rows of 1 to 3 words, in capitals, that build on the hook."
CLOSING = "exactly 1 row of 1 to 3 words, in capitals, shown big over the end of the scene right after the last spoken line, like IT'S OVER."
MAX_ROWS = 6

TEXT_SCHEMA = {
    "type": "OBJECT",
    "properties": {"options": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "mood": {"type": "STRING", "description": "one or two words, like cold, tragic, hype"},
        "hook": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "the hook lines in order"},
        "cuts": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "short rows shown during the fast cuts"},
        "end": {"type": "STRING", "description": "short end text"},
    }, "required": ["mood", "hook", "cuts", "end"]}}},
    "required": ["options"],
}


def clean_line(text, max_words: int = 8, max_chars: int = 48) -> str:
    """One screen line: no markup or line breaks, whole *starred* words only."""
    t = re.sub(r"[\r\n/{}\\\"“”#_]+", " ", str(text or ""))
    words = t.split()[:max_words]
    while words and len(" ".join(words)) > max_chars:
        words.pop()
    line = " ".join(words)
    if line.count("*") % 2 or "**" in line:
        line = line.replace("*", "")
    return line.strip()


def clean_options(raw: dict, style: str) -> list[dict]:
    count = SHAPES[style][0]
    out = []
    for o in raw.get("options") or []:
        if not isinstance(o, dict):
            continue
        hook = [x for x in (clean_line(v) for v in o.get("hook") or []) if x][:count]
        if not hook:
            continue
        cuts = [x for x in (clean_line(v, 4, 28) for v in o.get("cuts") or []) if x][:1 if style == "emotional" else MAX_ROWS]
        out.append({"mood": clean_line(o.get("mood"), 3, 24).replace("*", ""), "hook": hook, "cuts": cuts, "end": clean_line(o.get("end"), 6, 40)})
    return out[:6]


def quotes(lines: list[dict] | None, style: str, limit: int = 6) -> list[dict]:
    """Spoken lines short enough to read in the hook, split over the style's hook lines."""
    if style in ("emotional", "flashy"):      # the scene already shows its spoken lines
        return []
    count = SHAPES[style][0]
    out, seen = [], set()
    for ln in lines or []:
        words = str(ln.get("text") or "").split()
        key = " ".join(words).lower()
        if not 3 <= len(words) <= 12 or key in seen:
            continue
        seen.add(key)
        rows = min(count, len(words) // 2)
        size = -(-len(words) // max(rows, 1))
        hook = [clean_line(" ".join(words[i:i + size])) for i in range(0, len(words), size)]
        out.append({"mood": "spoken in the video", "hook": [h for h in hook if h], "cuts": [], "end": "", "at": round(float(ln.get("start") or 0), 2)})
    return out[:limit]


def suggest(src: Path, title: str, style: str, shots: list[dict], transcript: dict | None, idea: str | None, channel: str | None,
            tools: Tools, should_cancel: ShouldCancel, on_retry=None) -> dict:
    """`shots` = style_edit.slots(plan), so the text matches what is really on screen."""
    count, how = SHAPES[style]
    with tempfile.TemporaryDirectory() as tmp:
        frames = gemini._extract_keyframes(src, [s["start"] + s["length"] / 2 for s in shots], tmp, tools)
    if should_cancel():
        raise Cancelled()
    hooks = sum(1 for s in shots if not s["slot"].isdigit())
    spoken = gemini.compact_transcript(transcript)[:6000] if transcript else ""
    prompt = f"""You write the on-screen text for flashy character edits of games on YouTube Shorts.

Video the shots come from: "{title}"
{f'What the editor wants: "{idea}"' if idea else ''}
The {len(frames)} frames below are the edit's shots in order. {"The edit plays one spoken scene almost untouched, then ends on calm shots." if style == "emotional" else "The edit opens on one spoken scene, then cuts through fifteen fast close-ups after the song's drop." if style == "flashy" else f"The first {hooks} play slowly during the hook, the rest are fast cuts after the song's drop."}

Words spoken in the video:
{spoken or '(none available, judge from the frames)'}

Write 5 options with clearly different moods. For each:
- hook: exactly {count} line{"s, at most 5 words each" if count > 1 else ""}. {how}
  Put *stars* around the one or two words that should glow.
- cuts: {CLOSING if style == "emotional" else CUTS}
- end: at most 5 words for the end card{f', it may name the channel {channel}' if channel else ''}.

Rules:
- Match what the character in the frames is feeling or doing. Never describe the picture.
- Sound like a line the character or a fan would say, not like an advert. Simple words, no emojis, no hashtags, no quotation marks.
- Use a character's name only when the title or the spoken words make it certain.
- Base at least one option on a real spoken line when there is a strong one.
- Don't invent story facts."""
    parts: list[dict] = [{"text": prompt}]
    parts += [{"inline_data": {"mime_type": "image/jpeg", "data": b64}} for _, b64 in frames]
    options = clean_options(gemini.generate(parts, schema=TEXT_SCHEMA, on_retry=on_retry), style)
    if not options:
        raise RuntimeError("The AI didn't return usable text. Try again.")
    return {"model": gemini.last_used_model or gemini.model_name(), "options": options}

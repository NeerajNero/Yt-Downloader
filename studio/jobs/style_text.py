"""style_text: on-screen text ideas for the edit the Style edit tab would make
(same style, song, seed and swapped shots). Light lane; the ideas are the job result."""

from __future__ import annotations

from studio.core import dialogue as dlg
from studio.core import gemini, style_text as core
from studio.core import style_edit as edit

from . import JobContext
from .style_edit import _trim, make_plan


def handle(ctx: JobContext) -> dict:
    video = ctx.video()
    p = ctx.payload
    transcript = ctx.asset_json(video, "transcript")
    lines = (ctx.asset_json(video, "dialogue") or {}).get("lines") or (dlg.from_transcript(transcript)["lines"] if transcript else [])
    said = core.quotes(lines, p["style"])
    if not gemini.api_key():
        if said:
            return {"options": said, "note": "Only lines from the video. Add GEMINI_API_KEY to .env for written ideas."}
        raise ValueError("Text ideas need a Gemini key (GEMINI_API_KEY in .env)." if transcript else
                         "Text ideas need a Gemini key (GEMINI_API_KEY in .env), or a transcript from Prepare.")
    src = ctx.source_file(video)
    plan, _ = make_plan(ctx, video, src, _trim(ctx, video, src), ctx.lib.read_beats(p["music"]) if p["music"] else None, exact=False)
    if transcript and edit.STYLES[p["style"]].get("scene") and plan["dialogue"]:      # only what is said in the scene
        spans = [(x["start"], x["start"] + x["length"]) for x in plan["dialogue"].get("pieces") or [{"start": plan["dialogue"]["start"], "length": plan["hook_s"]}]]
        transcript = {**transcript, "segments": [s for a, b in spans for s in transcript["segments"] if s["end"] > a and s["start"] < b]}
    ctx.report(None, "writing ideas")
    out = core.suggest(src, video["title"], p["style"], edit.slots(plan), transcript, p["idea"], p["handle"], ctx.tools, ctx.should_cancel,
                       on_retry=lambda n: ctx.report(None, n))
    note = None if transcript else "Run Prepare to let the ideas use what is said in the video."
    return {"options": [*out["options"], *said[:3]], "model": out["model"], "note": note}

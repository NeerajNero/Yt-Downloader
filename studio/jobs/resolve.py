"""resolve: a finished style edit -> `<folder>/resolve/<name>/` with a timeline DaVinci Resolve can import."""

from __future__ import annotations

import re
import shutil

from studio.core import resolve as core
from studio.core import style_edit as edit
from studio.schemas import validate_payload

from . import JobContext
from .style_edit import _grid, _part, _trim, make_plan


def handle(ctx: JobContext) -> dict:
    video = ctx.video()
    clip = ctx.store.get_clip(ctx.job.get("clip_id") or "")
    made = ((clip or {}).get("render_settings") or {}).get("style_edit")
    if not made or clip["video_id"] != video["id"]:
        raise ValueError("Pick a finished style edit first.")
    p = validate_payload("style_edit", made)
    src = ctx.source_file(video)
    track = ctx.lib.music_dir() / p["music"]
    if not track.is_file():
        raise ValueError(f"{p['music']} is not in the library's music folder.")
    trim = _trim(ctx, video, src)
    plan, _ = make_plan(ctx, video, src, trim, _grid(ctx, track, p["music"]), payload=p)

    song = re.sub(r"[^\w-]+", " ", track.stem).strip()[:30].strip()
    name = f"{edit.STYLES[p['style']]['label']} {song}".strip()
    parent = ctx.lib.join(ctx.folder_rel(video), "resolve")
    # always a new folder: an earlier one may be open in Resolve
    n = 1
    while ctx.lib.resolve(rel := ctx.lib.join(parent, name if n == 1 else f"{name} {n}")).exists():
        n += 1
    folder = ctx.lib.resolve(rel)
    folder.mkdir(parents=True)
    try:
        out = core.export(src, track, folder, folder.name, plan, ctx.tools, ctx.encoder, _part(ctx, 35, 65), ctx.should_cancel, fmt=p["format"],
                          handle=p["handle"] or None, trim=trim, music_gain=p["music_gain"] / 100)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)      # made a moment ago by this job
        raise
    return {"clip_id": clip["id"], "folder": str(folder), "file": out.name, "shots": len(plan["shots"])}

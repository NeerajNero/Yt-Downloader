"""style_edit: a video + a song + a style -> `<folder>/shorts/<name>.mp4`,
recorded as a rendered clip. Works on an unprepared video: missing beat grid,
borders and shot analysis are made here; Gemini tags are used when present."""

from __future__ import annotations

import hashlib
import json
import re

from studio.core import beats as beats_core
from studio.core import cutout
from studio.core import dialogue as dlg
from studio.core import scene_edit
from studio.core import style_edit as core
from studio.core.media import detect_borders

from . import JobContext


def _part(ctx: JobContext, start: float, span: float):
    """Map a step's own 0-100 onto a slice of the job's progress."""
    return lambda p, note=None: ctx.report(start + (p or 0) * span / 100, note)


def _grid(ctx: JobContext, track, name: str) -> dict:
    grid = ctx.lib.read_beats(name)
    if beats_core.is_current(grid):
        return grid
    data = beats_core.analyze_track(track, ctx.tools, ctx.should_cancel, report=_part(ctx, 0, 10), name=name)
    data["drop_s_manual"] = (grid or {}).get("drop_s_manual")
    ctx.put_json(ctx.lib.beats_rel(name), data)
    return data


def _trim(ctx: JobContext, video: dict, src) -> tuple[float, float]:
    borders = ctx.asset_json(video, "borders") or detect_borders(src, ctx.tools)
    return float(borders.get("trim_x") or 0), float(borders.get("trim_y") or 0)


LONG_S = 20 * 60      # longer sources are only searched around the scene


def _analysis(ctx: JobContext, video: dict, src, trim: tuple[float, float], around: tuple[float, float] | None = None) -> dict:
    """`around` = the seconds that must be covered; without it, the whole video."""
    rel = ctx.sidecar_rel(video, "shots")
    path = ctx.lib.resolve(rel)
    stamp = [src.stat().st_size, int(src.stat().st_mtime)]
    if path.is_file():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("version") == core.SHOTS_VERSION and old.get("src") == stamp and old.get("trim") == list(trim):
                span = old.get("span")
                if not span or (around and span[0] <= around[0] and span[1] >= around[1]):
                    return old
        except (OSError, ValueError, AttributeError):
            pass
    length = ctx.tools.probe_duration(src) or 0.0
    span = (max(0.0, around[0] - scene_edit.SPAN_S), min(length, around[1] + scene_edit.SPAN_S)) if around and length > LONG_S else None
    data = core.analyse_source(src, ctx.tools, _part(ctx, 10, 25), ctx.should_cancel, trim, span)
    data["src"] = stamp
    ctx.put_json(rel, data)
    return data


def make_plan(ctx: JobContext, video: dict, src, trim: tuple[float, float], grid: dict | None, exact: bool = True,
              payload: dict | None = None) -> tuple[dict, list[dict]]:
    """(plan, transcript words). `exact` puts a scene's cuts on the right frame; text ideas don't need that.
    `payload`: the edit's choices when they aren't this job's own (jobs/resolve.py)."""
    p = payload or ctx.payload
    transcript = ctx.asset_json(video, "transcript") or {}
    words = [w for s in transcript.get("segments") or [] for w in s.get("words") or []]
    fps = ctx.tools.probe_fps(src)
    shared = {"seed": p["seed"], "tags": (ctx.asset_json(video, "tags") or {}).get("shots"), "src_fps": fps, "picks": p["picks"],
              **{k: p[k] for k in ("text", "look", "text_style", "text_pos", "cut_text", "end_text") if k in p}}
    st = core.STYLES[p["style"]]
    if st.get("sign_off") and not shared.get("end_text"):
        shared["end_text"] = p.get("handle")
    if p.get("opening") == "moments":
        return _own_plan(ctx, video, src, trim, grid, exact, words, shared, p), words
    typed = bool(st.get("typed_hook")) and p.get("opening") == "text"
    if typed or not st.get("scene"):
        dialogue = {"start": p["dialogue_start"], "end": p["dialogue_end"]} if p["dialogue_start"] is not None and not typed else None
        return core.build_plan(_analysis(ctx, video, src, trim), grid, p["style"], dialogue=dialogue, words=words if dialogue else [], **shared), words
    lines = (dlg.from_transcript(transcript)["lines"] if words else None) or (ctx.asset_json(video, "dialogue") or {}).get("lines") or []
    if not lines:
        raise ValueError("This style is built on a spoken scene. Run Prepare on this video first, so the app knows what is said"
                         + (", or open with typed text instead." if st.get("typed_hook") else "."))
    scene = scene_edit.choose_scene(lines, p["scene_s"], p["dialogue_start"], ctx.tools.probe_duration(src),
                                    closing=bool(p.get("cut_text")) and not st.get("moves"), hold=st.get("scene_hold_s", scene_edit.QUIET_END_S))
    analysis = _analysis(ctx, video, src, trim, (scene["start"], scene["end"]))
    segs = scene_edit.segments(analysis, scene["start"], scene["end"])
    if exact:
        segs = scene_edit.exact_cuts(src, segs, ctx.tools)
    return scene_edit.build_plan(analysis, grid, p["style"], scene, segs, words=words, **shared), words


def _own_plan(ctx: JobContext, video: dict, src, trim: tuple[float, float], grid: dict | None, exact: bool, words: list[dict], shared: dict,
              p: dict) -> dict:
    """The edit opens on the user's own moments, in their order; the style's shots follow from the drop."""
    st = core.STYLES[p["style"]]
    story = scene_edit.own_story(p["moments"], words, closing=bool(p.get("cut_text")) and bool(st.get("scene")) and not st.get("moves"),
                                 hold=st.get("scene_hold_s"), duration=ctx.tools.probe_duration(src))
    analysis = _analysis(ctx, video, src, trim, (story["start"], story["end"]) if st.get("scene") else None)
    segs = scene_edit.own_segments(analysis, story)
    if exact:
        segs = [s for i in range(len(story["pieces"])) for s in scene_edit.exact_cuts(src, [x for x in segs if x["piece"] == i], ctx.tools)]
    if st.get("scene"):
        return scene_edit.build_plan(analysis, grid, p["style"], story, segs, words=words, **shared)
    laid = scene_edit.lay_out(story, segs, words, 60.0)
    laid.update(shots=scene_edit.scene_shots(segs, laid, p.get("look") or "dark"), pieces=story["pieces"],
                title=scene_edit.title_bar(p.get("text"), laid["frames"] / 60))
    return core.build_plan(analysis, grid, p["style"], story=laid, **shared)


def _dust(ctx: JobContext):
    out = ctx.lib.work_dir / "style" / "dust-v1.mp4"
    if not out.is_file():
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name("dust-v1.part.mp4")
        core.make_dust(part, ctx.tools, ctx.encoder)
        part.replace(out)
    return out


def handle(ctx: JobContext) -> dict:
    video = ctx.video()
    p = ctx.payload
    src = ctx.source_file(video)
    if not ctx.tools.probe_streams(src, "v"):
        raise ValueError("This item has no picture. Open a video and pick this one as the song.")
    track = ctx.lib.music_dir() / p["music"]
    if not track.is_file():
        raise ValueError(f"{p['music']} is not in the library's music folder.")
    grid = _grid(ctx, track, p["music"])
    trim = _trim(ctx, video, src)
    plan, _ = make_plan(ctx, video, src, trim, grid)

    model = cutout.ensure_model(ctx.lib.work_dir) if p["half_grey"] or (p["text_behind"] and core.behind_spans(plan)) else None
    digest = hashlib.sha1(json.dumps(p, sort_keys=True).encode()).hexdigest()[:8]
    song = re.sub(r"[^\w-]+", "-", track.stem).strip("-")[:40]
    rel = ctx.lib.join(ctx.lib.join(ctx.folder_rel(video), "shorts"), f"{ctx.stem(video)[:60]}_{p['style']}_{song}_{digest}.mp4")
    core.render_plan(src, track, ctx.lib.output_path(rel), plan, ctx.tools, ctx.encoder, _part(ctx, 35, 65), ctx.should_cancel,
                     fmt=p["format"], handle=p["handle"] or None, trim=trim, dust=_dust(ctx), music_gain=p["music_gain"] / 100,
                     codec=p["codec"], behind=p["text_behind"], half_grey=p["half_grey"], cutout_model=model)

    start = plan["shots"][0]["start"]
    fields = {"status": "rendered", "output_path": rel, "render_settings": {"style_edit": p, "shots": core.slots(plan)}, "job_id": ctx.id,
              "title": f"{core.STYLES[p['style']]['label']} edit · {track.stem}"[:120]}
    same = next((c for c in ctx.store.clips_for(video["id"]) if c.get("output_path") == rel), None)
    clip = ctx.store.update_clip(same["id"], **fields) if same else \
        ctx.store.add_clip(video["id"], start, start + plan["hook_s"], origin="style", **fields)
    return {"output_path": rel, "clip_id": clip["id"], "encoder": ctx.encoder, "seconds": plan["total_s"],
            "shots": len(plan["shots"]), "music_anchor": plan["music"]["anchored_on"]}

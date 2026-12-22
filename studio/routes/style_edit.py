"""Swapping shots in a style edit.

  GET /api/videos/{id}/frame?t=            one small still from the source (cached under work/frames)
  GET /api/videos/{id}/moments?length=     other moments worth using, best first
"""

from __future__ import annotations

import json
import threading

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

from studio import context
from studio.core import style_edit as core

from .common import fail, video_or_404

router = APIRouter(prefix="/api/videos", tags=["style-edit"])
_decoders = threading.Semaphore(4)      # a page asks for dozens of stills at once


@router.get("/{video_id}/frame")
def frame(video_id: str, t: float = Query(..., ge=0)):
    app = context.app
    video = video_or_404(video_id)
    try:
        src = app.lib.resolve(video.get("storage_path"))
    except ValueError as e:
        raise fail(str(e), 404)
    if not src.is_file():
        raise fail("The video's file is missing on disk.", 404)
    out = app.lib.work_dir / "frames" / video["id"] / f"{int(src.stat().st_mtime)}-{round(t * 100)}.jpg"
    if not out.is_file():
        with _decoders:
            if not out.is_file() and not core.grab_frame(src, t, out, app.settings.tools):
                raise fail("There is no picture at that time.", 404)
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.get("/{video_id}/moments")
def moments(video_id: str, length: float = Query(0.8, gt=0, le=10), limit: int = Query(60, ge=1, le=200)):
    app = context.app
    video = video_or_404(video_id)
    path = app.lib.resolve(app.lib.sidecar_rel(video, "shots"))
    if not path.is_file():
        raise fail("Make an edit from this video first.", 404)
    try:
        shots = json.loads(path.read_text(encoding="utf-8"))["shots"]
    except (OSError, ValueError, KeyError):
        raise fail("The shot list for this video can't be read. Make an edit again.", 409)
    found = sorted(core.windows(shots, length), key=lambda c: -c["score"])[:limit]
    return [{"start": c["start"], "score": c["score"], "face": c["face"] > 0} for c in found]

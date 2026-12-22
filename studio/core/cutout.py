"""Cut the character out of a finished shot, so text can sit behind them.

RobustVideoMatting (a small video model, GPL-3.0, downloaded once on first use) writes a grey mask video per
shot. It runs in its own process (cutout_worker.py), which gives the graphics memory back when it ends.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

from .ffmpeg import Report, ShouldCancel, Tools

MODEL_URL = "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx"
MODEL_SHA = "88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828"


def ensure_model(work_dir: Path) -> Path:
    out = work_dir / "tools" / "cutout" / "rvm_mobilenetv3_fp32.onnx"
    if out.is_file():
        return out
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=60) as r:
            data = r.read()
    except OSError as e:
        raise RuntimeError("Couldn't download the cutout model (15 MB). Check the internet connection and try again.") from e
    if hashlib.sha256(data).hexdigest() != MODEL_SHA:
        raise RuntimeError("The cutout model didn't download correctly. Try again.")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".part")
    part.write_bytes(data)
    part.replace(out)
    return out


def make_masks(shots: list[dict], w: int, h: int, fps: float, model: Path, scratch: Path, tools: Tools,
               report: Report, should_cancel: ShouldCancel) -> None:
    """`shots`: {"src", "mask", "frames", "half"}. White = the character; `half` keeps only their right side."""
    job = scratch / "cutout.json"
    job.write_text(json.dumps({"shots": [{**s, "src": str(s["src"]), "mask": str(s["mask"])} for s in shots], "w": w, "h": h, "fps": fps,
                               "model": str(model), "ffmpeg": tools.ffmpeg}), encoding="utf-8")
    # -P: the worker's folder holds modules of ours that must not shadow others
    tools.run_progress([sys.executable, "-P", str(Path(__file__).with_name("cutout_worker.py")), str(job)],
                       sum(s["frames"] for s in shots) / fps, report, should_cancel, note="cutting out the character")

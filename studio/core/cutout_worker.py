"""Runs the cutout model over finished shots (started by cutout.py with a job file; imports nothing of ours).

On Windows run.bat puts onnxruntime-directml in venv/cutout, which uses the graphics card. It lives apart from the
app's own onnxruntime because the two overwrite each other. Without it the CPU does the work.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

GPU_PACKAGE = Path(sys.prefix) / "cutout"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _session(model: str):
    if GPU_PACKAGE.is_dir():
        sys.path.insert(0, str(GPU_PACKAGE))
    import onnxruntime as ort

    ort.set_default_logger_severity(3)
    if "DmlExecutionProvider" in ort.get_available_providers():
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = False       # DirectML needs both of these
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        try:
            return ort.InferenceSession(model, opts, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
        except Exception:  # noqa: BLE001 — no usable graphics card
            pass
    return ort.InferenceSession(model, providers=["CPUExecutionProvider"])


def _run(job: dict) -> None:
    import numpy as np

    session = _session(job["model"])
    w, h, done = job["w"], job["h"], 0
    ratio = np.array([min(1.0, 384 / min(w, h))], np.float32)
    xs = np.arange(w, dtype=np.float32)[None]
    weight = np.linspace(1, 0, h, dtype=np.float32)[:, None]      # the head counts more than the shoulders
    for shot in job["shots"]:
        read = subprocess.Popen([job["ffmpeg"], "-v", "error", "-i", shot["src"], "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                stdout=subprocess.PIPE, creationflags=_NO_WINDOW)
        write = subprocess.Popen([job["ffmpeg"], "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-r", f"{job['fps']:.4f}",
                                  "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", shot["mask"]],
                                 stdin=subprocess.PIPE, creationflags=_NO_WINDOW)
        state, middle = None, None
        while len(raw := read.stdout.read(w * h * 3)) == w * h * 3:  # type: ignore[union-attr]
            x = np.frombuffer(raw, np.uint8).reshape(h, w, 3).transpose(2, 0, 1)[None].astype(np.float32) / 255
            for _ in range(1 if state else 3):         # the model needs a few looks at the first frame
                r = state or [np.zeros((1, 1, 1, 1), np.float32)] * 4
                _, mask, *state = session.run(None, {"src": x, **{f"r{i + 1}i": r[i] for i in range(4)}, "downsample_ratio": ratio})
            m = mask[0, 0]
            if shot["half"]:
                mass = m * weight
                if (total := float(mass.sum())) > w * h * 0.01:
                    at = float((mass * xs).sum()) / total
                    middle = at if middle is None else middle * 0.85 + at * 0.15
                m = m * np.clip((xs - (middle if middle is not None else w / 2)) / (w * 0.012) + 0.5, 0, 1)
            write.stdin.write((np.clip(m, 0, 1) * 255).astype(np.uint8).tobytes())  # type: ignore[union-attr]
            done += 1
            if done % 5 == 0:
                print(f"out_time_us={round(done / job['fps'] * 1e6)}", flush=True)
        write.stdin.close()  # type: ignore[union-attr]
        if read.wait() or write.wait():
            raise SystemExit("could not read or write a shot")


if __name__ == "__main__":
    _run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))

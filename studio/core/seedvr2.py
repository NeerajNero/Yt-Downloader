"""Short native-resolution previews using a locally installed SeedVR2 runner."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import encoders
from .enhance import _check_selection, _display_dimensions, _encode, _frames, _verify_native_pair, _video_stream
from .errors import Cancelled
from .ffmpeg import Report, ShouldCancel, Tools

MODEL = "seedvr2_ema_7b-Q4_K_M.gguf"
VAE = "ema_vae_fp16.safetensors"
OPTIONS = ("--batch_size", "5", "--uniform_batch_size", "--temporal_overlap", "1",
           "--attention_mode", "sdpa", "--dit_offload_device", "cpu", "--vae_offload_device", "cpu",
           "--blocks_to_swap", "22", "--swap_io_components", "--vae_encode_tiled", "--vae_decode_tiled",
           "--vae_encode_tile_size", "512", "--vae_decode_tile_size", "512")
REC709 = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"


@dataclass(frozen=True)
class Install:
    python: Path
    runner: Path
    model_dir: Path

    def identity_files(self) -> tuple[Path, ...]:
        return self.python, self.runner, self.model_dir / MODEL, self.model_dir / VAE


def local_install(work_dir: Path) -> Install | None:
    root = work_dir / "seedvr2"
    python = root / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    runner = next(iter(sorted((root / "runner").glob("*/inference_cli.py"))), None)
    if runner is None:
        return None
    install = Install(python, runner, root / "models")
    return install if all(p.is_file() for p in install.identity_files()) else None


def make_preview(src: Path, scratch: Path, start: float, end: float, install: Install, tools: Tools,
                 encoder: str, report: Report, should_cancel: ShouldCancel) -> dict:
    elapsed = time.perf_counter()
    stream, container = _video_stream(src, tools)
    _check_selection(stream, container, end)
    width, height = _display_dimensions(stream)
    if max(width, height) > 2560 or min(width, height) > 1440:
        raise ValueError("SeedVR2 previews accept video up to 1440p. Use Post-edit polish for 4K.")
    try:
        fps = Fraction(stream.get("avg_frame_rate") or "0")
    except (ValueError, ZeroDivisionError):
        fps = Fraction(0)
    length = end - start
    if not 1 <= fps <= 60 or length * fps > 60:
        raise ValueError("SeedVR2 previews support up to 60 frames. Use a shorter range for high frame rates.")

    reference = scratch / "baseline.mp4"
    encode = [*encoders.video_args(encoder, "edit"), *encoders.MP4_ARGS]
    _encode(tools, ["-ss", str(start), "-i", str(src), "-t", str(length), "-map", "0:V:0", "-map", "0:a:0?",
                    "-vf", f"fps={fps}:start_time=0,scale=out_color_matrix=bt709,format=yuv420p,{REC709}",
                    *encode, *encoders.AUDIO_ARGS, str(reference)],
            length, report, should_cancel, 0, 8, "encoding SeedVR2 reference")
    prepared, _ = _video_stream(reference, tools)
    count = _frames(prepared)
    if count > 60:
        raise ValueError("SeedVR2 previews support up to 60 frames. Use a shorter range.")
    frames = scratch / "seed-frames"
    note = "running SeedVR2 7B preview"
    report(8, note)
    tools.run_progress([str(install.python), "-B", "-X", "utf8", str(install.runner), str(reference),
                        "--output", str(frames), "--output_format", "png", "--model_dir", str(install.model_dir),
                        "--dit_model", MODEL, "--resolution", str(min(width, height)),
                        "--max_resolution", str(max(width, height)), "--cuda_device", "0", *OPTIONS],
                       None, report, should_cancel, note=note)
    rendered = {path.name for path in frames.rglob("*.png") if path.stat().st_size}
    expected = {f"baseline_{i:06d}.png" for i in range(count)}
    first_frame = next(frames.rglob("baseline_000000.png"), None)
    if rendered != expected or first_frame is None:
        raise RuntimeError("SeedVR2 did not finish every frame. Try a shorter selection.")
    enhanced = scratch / "enhanced.mp4"
    _encode(tools, ["-framerate", str(fps), "-start_number", "0", "-i", str(first_frame.parent / "baseline_%06d.png"),
                    "-i", str(reference), "-map", "0:V:0", "-map", "1:a:0?", "-vf",
                    f"scale={width}:{height}:flags=lanczos:out_color_matrix=bt709,format=yuv420p,{REC709}",
                    *encode, "-c:a", "copy", str(enhanced)],
            length, report, should_cancel, 90, 99, "encoding SeedVR2 preview")
    info = _verify_native_pair(scratch, tools, width, height)
    if should_cancel():
        raise Cancelled()
    return {**info, "seconds": round(time.perf_counter() - elapsed, 2)}

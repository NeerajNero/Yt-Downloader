"""Local video enhancement with matched comparison clips."""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import encoders
from .errors import Cancelled
from .ffmpeg import Report, ShouldCancel, Tools, _run_text
from .render import _hdr_filter

VERSION = 1
POLISH_FILTER = "format=yuv420p,hqdn3d=0.8:0.6:1.0:0.8,unsharp=5:5:0.42:5:5:0"


@dataclass(frozen=True)
class Preset:
    model: str
    weights: str
    scale: int
    look: str = ""


PRESETS = {
    "fast": Preset("realesr-animevideov3", "realesr-animevideov3-x2", 2),
    "cinematic": Preset("realesr-animevideov3", "realesr-animevideov3-x2", 2, _hdr_filter(15)),
    "detail": Preset("realesrgan-x4plus", "realesrgan-x4plus", 4),
}


def model_files(engine: Path, preset: Preset) -> tuple[Path, Path]:
    model = engine.parent / "models" / preset.weights
    files = model.with_suffix(".param"), model.with_suffix(".bin")
    if not all(file.is_file() for file in files):
        raise ValueError("The Real-ESRGAN models folder must be next to the Vulkan executable.")
    return files


def _video_stream(path: Path, tools: Tools) -> tuple[dict, dict]:
    cmd = [tools.ffprobe, "-v", "error", "-select_streams", "V:0",
           "-show_entries", "stream=width,height,avg_frame_rate,r_frame_rate,color_transfer,nb_frames,duration,time_base:"
           "stream_side_data=rotation:format=duration",
           "-of", "json", str(path)]
    result = _run_text(cmd, timeout=20)
    if result.returncode != 0:
        raise RuntimeError(f"FFprobe could not read {path.name}.")
    data = json.loads(result.stdout)
    if not data.get("streams"):
        raise ValueError("Video enhancement needs a video track.")
    return data["streams"][0], data.get("format", {})


def _frames(stream: dict) -> int:
    count = stream.get("nb_frames", "")
    if not str(count).isdigit() or int(count) < 1:
        raise RuntimeError("Could not verify the number of frames in the enhancement output.")
    return int(count)


def _check_selection(stream: dict, container: dict, end: float) -> None:
    if stream.get("color_transfer") in {"smpte2084", "arib-std-b67"}:
        raise ValueError("Enhancement currently supports SDR video. Select an SDR source.")
    seconds = float(container.get("duration") or stream.get("duration") or 0)
    if seconds and end > seconds + 0.05:
        raise ValueError(f"The selected range ends after the video ({seconds:.2f} s).")


def _encode(tools: Tools, args: list[str], length: float, report: Report, should_cancel: ShouldCancel,
            low: int, high: int, note: str) -> None:
    report(low, note)
    tools.run_progress(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
         *args, "-progress", "pipe:1", "-nostats"], length,
        lambda pct, _: report(low + (high - low) * pct / 100 if pct is not None else None, note),
        should_cancel,
    )


def _display_dimensions(stream: dict) -> tuple[int, int]:
    width, height = stream["width"], stream["height"]
    if width % 2 or height % 2:
        raise ValueError("Enhancement needs even frame dimensions for MP4 delivery.")
    if any(abs(side.get("rotation", 0)) == 90 for side in stream.get("side_data_list", [])):
        return height, width
    return width, height


def _verify_native_pair(scratch: Path, tools: Tools, width: int, height: int) -> dict:
    baseline, _ = _video_stream(scratch / "baseline.mp4", tools)
    output, _ = _video_stream(scratch / "enhanced.mp4", tools)
    frames = _frames(baseline)
    fps = Fraction(output["avg_frame_rate"])
    if (_frames(output) != frames or fps != Fraction(baseline["avg_frame_rate"])
            or any((item["width"], item["height"]) != (width, height) for item in (baseline, output))):
        raise RuntimeError("The enhanced clip changed the comparison dimensions or frame timing.")
    return {"width": width, "height": height, "frames": frames, "fps": float(fps),
            "duration": float(output["duration"])}


def make_polish_comparison(src: Path, scratch: Path, start: float, end: float, tools: Tools,
                           encoder: str, report: Report, should_cancel: ShouldCancel) -> dict:
    """Clean and sharpen the selected frames at their source resolution and timestamps."""
    elapsed = time.perf_counter()
    stream, container = _video_stream(src, tools)
    _check_selection(stream, container, end)
    width, height = _display_dimensions(stream)
    if max(width, height) > 3840 or min(width, height) > 2160:
        raise ValueError("Post-edit polish accepts video up to 4K UHD.")
    length = end - start
    reference = scratch / "baseline.mp4"
    timing = ["-fps_mode", "passthrough", "-enc_time_base", stream["time_base"]]
    source = ["-ss", str(start), "-i", str(src)]
    encode = [*timing, *encoders.video_args(encoder, "edit"), *encoders.MP4_ARGS]
    _encode(tools, [*source, "-t", str(length), "-map", "0:V:0", "-map", "0:a:0?",
                    *encode, *encoders.AUDIO_ARGS, str(reference)],
            length, report, should_cancel, 0, 45, "encoding unfiltered reference")
    polished = scratch / "enhanced.mp4"
    _encode(tools, ["-filter_threads", "2", *source, "-i", str(reference), "-t", str(length),
                    "-map", "0:V:0", "-map", "1:a:0?", "-vf", POLISH_FILTER, *encode, "-c:a", "copy", str(polished)],
            length, report, should_cancel, 45, 99, "cleaning and sharpening video")

    info = _verify_native_pair(scratch, tools, width, height)
    if should_cancel():
        raise Cancelled()
    return {**info, "seconds": round(time.perf_counter() - elapsed, 2)}


def make_comparison(src: Path, scratch: Path, start: float, end: float, engine: Path, tools: Tools,
                    encoder: str, report: Report, should_cancel: ShouldCancel, *, preset: Preset) -> dict:
    """Render two equal-size clips from the same timed frames and audio."""
    elapsed = time.perf_counter()
    stream, container = _video_stream(src, tools)
    _check_selection(stream, container, end)
    width, height = stream["width"], stream["height"]
    if max(width, height) > 1920 or min(width, height) > 1080:
        raise ValueError("Enhancement currently accepts video up to 1080p.")
    rate = stream.get("r_frame_rate") or stream.get("avg_frame_rate") or "0/1"
    try:
        fps = Fraction(rate)
    except (ValueError, ZeroDivisionError):
        fps = Fraction(0)
    if not 1 <= fps <= 60:
        raise ValueError("Enhancement needs a frame rate between 1 and 60 fps.")
    length = end - start
    estimated_bytes = int((1 + preset.scale ** 2) * width * height * 3 * length * fps)
    if shutil.disk_usage(scratch).free < estimated_bytes + 512 * 1024 ** 2:
        raise ValueError("There is too little free space for this selection. Try a shorter range.")

    def ffmpeg(args: list[str], low: int, high: int, note: str) -> None:
        _encode(tools, args, length, report, should_cancel, low, high, note)

    prepared = scratch / "selection.mp4"
    ffmpeg(
        ["-ss", str(start), "-i", str(src), "-t", str(length), "-map", "0:V:0", "-map", "0:a:0?",
         "-vf", f"fps={fps}:start_time=0,scale=trunc(iw/2)*2:trunc(ih/2)*2",
         *encoders.video_args(encoder, "edit"), *encoders.AUDIO_ARGS, str(prepared)],
        0, 6, "preparing selection",
    )
    prepared_stream, _ = _video_stream(prepared, tools)
    frames = _frames(prepared_stream)
    if abs(frames - round(length * fps)) > 1:
        raise RuntimeError("The selected range could not be decoded at the requested length.")

    input_frames = scratch / "frames"
    enhanced_frames = scratch / "upscaled"
    input_frames.mkdir()
    enhanced_frames.mkdir()
    pattern = "%06d.png"
    ffmpeg(
        ["-i", str(prepared), "-map", "0:V:0", "-fps_mode", "passthrough", "-pix_fmt", "rgb24",
         "-compression_level", "1", "-start_number", "0", str(input_frames / pattern)],
        6, 15, "extracting frames",
    )
    names = {frame.name for frame in input_frames.glob("*.png")}
    if len(names) != frames:
        raise RuntimeError("The frame extraction was incomplete.")

    note = "enhancing with Real-ESRGAN"
    report(15, note)
    inference_started = time.perf_counter()
    completed = 0

    def model_progress(line: str) -> None:
        nonlocal completed
        if line.rstrip().endswith(" done"):
            completed += 1
            report(15 + 65 * min(completed, frames) / frames, note)

    try:
        tools.run_progress(
            [str(engine), "-i", str(input_frames), "-o", str(enhanced_frames), "-m", str(engine.parent / "models"),
             "-n", preset.model, "-s", str(preset.scale), "-j", "1:1:1", "-f", "png", "-v"],
            None, report, should_cancel, stderr_sink=model_progress,
        )
    except OSError as exc:
        raise RuntimeError(f"Could not start Real-ESRGAN: {exc}") from exc
    except RuntimeError as exc:
        raise RuntimeError("Real-ESRGAN stopped while processing frames. Try a shorter selection.") from exc
    inference_seconds = time.perf_counter() - inference_started
    if {frame.name for frame in enhanced_frames.glob("*.png") if frame.stat().st_size} != names:
        raise RuntimeError("Real-ESRGAN did not finish every frame.")

    # Both streams use the same numbered frames, frame rate and selected soundtrack.
    w, h = (1920, 1080) if prepared_stream["width"] >= prepared_stream["height"] else (1080, 1920)
    scaling = (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2"
               ":flags=lanczos:out_color_matrix=bt709")
    enhanced_filters = f"{scaling},format=yuv420p,{preset.look}" if preset.look else scaling
    baseline = input_frames, "baseline", scaling, 80, 90
    enhanced = enhanced_frames, "enhanced", enhanced_filters, 90, 99
    outputs = []
    for pictures, name, filters, low, high in (baseline, enhanced):
        out = scratch / f"{name}.mp4"
        ffmpeg(
            ["-framerate", str(fps), "-start_number", "0", "-i", str(pictures / pattern), "-i", str(prepared),
             "-map", "0:V:0", "-map", "1:a:0?", "-vf", filters, "-colorspace", "bt709",
             "-color_primaries", "bt709", "-color_trc", "bt709", *encoders.video_args(encoder, "edit"),
             "-c:a", "copy", *encoders.MP4_ARGS, str(out)],
            low, high, f"encoding {name} comparison",
        )
        verified, _ = _video_stream(out, tools)
        if _frames(verified) != frames or Fraction(verified["avg_frame_rate"]) != fps:
            raise RuntimeError("The comparison changed the selected frame timing. No comparison was saved.")
        outputs.append((verified["width"], verified["height"]))
    if outputs[0] != outputs[1]:
        raise RuntimeError("The comparison clips have different dimensions. No comparison was saved.")
    if should_cancel():
        raise Cancelled()
    return {"width": outputs[0][0], "height": outputs[0][1], "frames": frames,
            "fps": float(fps), "duration": float(Fraction(frames) / fps),
            "model_fps": round(frames / inference_seconds, 2), "seconds": round(time.perf_counter() - elapsed, 2)}

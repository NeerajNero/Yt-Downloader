"""faster-whisper transcription — ported from v1 `run_transcribe` (server/downloader.py).

Output JSON shape is identical to v1 so existing `.transcript.json` sidecars
stay compatible:

    {"src": <library-relative path>, "language": "en", "duration": 19.02,
     "model": "small", "segments": [{"start", "end", "text",
                                     "words": [{"w", "s", "e"}, ...]}, ...]}
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Callable

from .errors import Cancelled
from .gpu import load_cuda_libraries

log = logging.getLogger("studio.transcribe")
Report = Callable[[float | None, str | None], None]
ShouldCancel = Callable[[], bool]


@dataclass(frozen=True)
class WhisperConfig:
    model: str = "small"
    device: str = "cpu"            # "cpu" | "cuda"
    compute_type: str = "int8"     # cpu: int8; cuda: float16
    language: str | None = None    # None = auto-detect
    beam_size: int = 5


def transcribe_file(
    audio_path: str,
    cfg: WhisperConfig,
    report: Report,
    should_cancel: ShouldCancel,
    duration: float | None = None,
) -> dict:
    """Transcribe one media file with word timestamps.

    `duration` (seconds) drives the progress percentage; when None the value
    reported by faster-whisper is used. Raises Cancelled between segments.
    A GPU that fails (memory full, driver trouble) falls back to the CPU.
    """
    if cfg.device == "cuda":
        try:
            load_cuda_libraries()
            return _transcribe(audio_path, cfg, report, should_cancel, duration)
        except Cancelled:
            raise
        except (RuntimeError, ValueError, OSError) as e:
            log.warning("Whisper failed on the GPU, using the CPU: %s", e)
            report(None, "the graphics card failed, using the processor")
            cfg = replace(cfg, device="cpu", compute_type="int8", model="small" if cfg.model.startswith("large") else cfg.model)
    return _transcribe(audio_path, cfg, report, should_cancel, duration)


def _transcribe(audio_path: str, cfg: WhisperConfig, report: Report, should_cancel: ShouldCancel, duration: float | None) -> dict:
    from faster_whisper import WhisperModel  # heavy import, keep it lazy

    if should_cancel():
        raise Cancelled()

    report(None, f"loading whisper {cfg.model} ({'graphics card' if cfg.device == 'cuda' else 'processor'})")
    model = WhisperModel(cfg.model, device=cfg.device, compute_type=cfg.compute_type)

    report(0.0, "transcribing")
    segments, info = model.transcribe(
        audio_path,
        word_timestamps=True,
        language=cfg.language,
        beam_size=cfg.beam_size,
    )
    total = duration or getattr(info, "duration", None) or None

    seg_list = []
    for seg in segments:  # generator: decoding happens as we iterate
        if should_cancel():
            raise Cancelled()
        seg_list.append({
            "start": round(seg.start, 2),
            "end": round(seg.end, 2),
            "text": seg.text.strip(),
            "words": [
                {"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)}
                for w in (seg.words or [])
            ],
        })
        if total:
            report(min(seg.end / total * 100.0, 99.0), f"{len(seg_list)} segments")

    return {
        "src": None,  # the adapter fills in the library-relative source path
        "language": info.language,
        "duration": total,
        "model": cfg.model,
        "device": cfg.device,
        "segments": seg_list,
    }


def word_count(transcript: dict) -> int:
    return sum(len(seg.get("words") or []) for seg in transcript.get("segments", []))


def has_speech(transcript: dict, min_words: int = 20) -> bool:
    """v1's `_has_speech`: Whisper hallucinates a few stray words on music/CG
    footage, so only a substantial transcript counts as speech."""
    return word_count(transcript) >= min_words

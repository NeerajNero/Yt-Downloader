"""H.264 encoder arguments keyed by worker config — never hardcode libx264.

Profiles (what v1 used, now per-encoder):
  final : deliverable renders (v1: libx264 crf 18 preset medium)
  fast  : intermediates re-encoded later — clip packs, tighten (crf 18 veryfast)
  edit  : high-quality edit copy for Resolve (crf 16 preset slow)
  proxy : tiny, fast copy for sending to Gemini (style analysis only) —
          the caller scales to 720p max; quality is deliberately low

AMF (RX 6750 XT) quality at the same bitrate is below libx264; it is the
default on the gaming PC for speed, and `-b:v`-free CQP keeps it predictable.
"""

from __future__ import annotations

ENCODERS = ("libx264", "h264_amf", "h264_nvenc", "h264_videotoolbox")

_X264 = {
    "final": ["-c:v", "libx264", "-crf", "18", "-preset", "medium"],
    "fast": ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast"],
    "edit": ["-c:v", "libx264", "-crf", "16", "-preset", "slow"],
    "proxy": ["-c:v", "libx264", "-crf", "30", "-preset", "veryfast"],
}
_AMF = {
    "final": ["-c:v", "h264_amf", "-usage", "transcoding", "-quality", "quality",
              "-rc", "cqp", "-qp_i", "18", "-qp_p", "20", "-qp_b", "22"],
    "fast": ["-c:v", "h264_amf", "-usage", "transcoding", "-quality", "speed",
             "-rc", "cqp", "-qp_i", "20", "-qp_p", "22", "-qp_b", "24"],
    "edit": ["-c:v", "h264_amf", "-usage", "transcoding", "-quality", "quality",
             "-rc", "cqp", "-qp_i", "16", "-qp_p", "18", "-qp_b", "20"],
    "proxy": ["-c:v", "h264_amf", "-usage", "transcoding", "-quality", "speed",
              "-rc", "cqp", "-qp_i", "30", "-qp_p", "32", "-qp_b", "34"],
}
_NVENC = {
    "final": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "constqp", "-qp", "19"],
    "fast": ["-c:v", "h264_nvenc", "-preset", "p2", "-rc", "constqp", "-qp", "21"],
    "edit": ["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "constqp", "-qp", "17"],
    "proxy": ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "constqp", "-qp", "30"],
}
_VT = {  # macOS dev box
    "final": ["-c:v", "h264_videotoolbox", "-q:v", "65"],
    "fast": ["-c:v", "h264_videotoolbox", "-q:v", "55"],
    "edit": ["-c:v", "h264_videotoolbox", "-q:v", "75"],
    "proxy": ["-c:v", "h264_videotoolbox", "-q:v", "35"],
}
_TABLE = {"libx264": _X264, "h264_amf": _AMF, "h264_nvenc": _NVENC, "h264_videotoolbox": _VT}


CODECS = ("h264", "hevc", "av1")
# Finished videos can also be HEVC or AV1: smaller files at the same look, but fewer players open them.
_OTHER = {
    ("h264_nvenc", "hevc"): ["-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "constqp", "-qp", "22"],
    ("h264_nvenc", "av1"): ["-c:v", "av1_nvenc", "-preset", "p5", "-rc", "constqp", "-qp", "90"],      # AV1 counts 0-255
    ("h264_amf", "hevc"): ["-c:v", "hevc_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "21", "-qp_p", "23"],
    ("h264_videotoolbox", "hevc"): ["-c:v", "hevc_videotoolbox", "-q:v", "60"],
    ("", "hevc"): ["-c:v", "libx265", "-crf", "20", "-preset", "medium", "-x265-params", "log-level=error"],
    ("", "av1"): ["-c:v", "libsvtav1", "-crf", "24", "-preset", "7"],
}


def decode_args(encoder: str) -> list[str]:
    """Goes before a source's `-i`: read it on the NVIDIA card, which leaves the CPU to the filters. Formats the
    card can't read fall back to the CPU by themselves."""
    return ["-hwaccel", "cuda"] if encoder == "h264_nvenc" else []


def video_args(encoder: str, profile: str = "final", codec: str = "h264") -> list[str]:
    """ffmpeg video-encoder arguments for the configured encoder + profile.
    Always yuv420p (phones, browsers, YouTube)."""
    if codec != "h264":
        if codec not in CODECS:
            raise ValueError(f"unknown codec {codec!r}")
        args = _OTHER.get((encoder, codec)) or _OTHER["", codec]
        return [*args, "-pix_fmt", "yuv420p", *(["-tag:v", "hvc1"] if codec == "hevc" else [])]
    table = _TABLE.get(encoder)
    if table is None:
        raise ValueError(f"unknown encoder {encoder!r}; one of {', '.join(ENCODERS)}")
    if profile not in table:
        raise ValueError(f"unknown encode profile {profile!r}")
    return [*table[profile], "-pix_fmt", "yuv420p"]


AUDIO_ARGS = ["-c:a", "aac", "-b:a", "192k"]
MP4_ARGS = ["-movflags", "+faststart"]

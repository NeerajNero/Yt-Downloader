"""Job payload schemas (pydantic). The api validates `enqueue_job` Action input
against these; adapters parse the row's payload with them. Unknown keys on a
render payload are rejected so a typo can't silently drop a setting."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class NoopPayload(BaseModel):
    seconds: float = 10
    fail: bool = False


class TranscribePayload(BaseModel):
    model: str | None = None
    language: str | None = None


class DownloadPayload(BaseModel):
    url: str
    quality: str = "best"           # best | audio | hdr | <height>


class ScenesPayload(BaseModel):
    threshold: float = Field(0.30, ge=0.05, le=0.95)


class BordersPayload(BaseModel):
    pass


class ConvertPayload(BaseModel):
    pass


ENHANCEMENT_MAX_SECONDS = 30
POLISH_MAX_SECONDS = 180
SEEDVR2_MAX_SECONDS = 2


class EnhancePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    start: float = Field(ge=0)
    end: float = Field(gt=0)
    preset: Literal["fast", "cinematic", "detail", "polish", "seedvr2"] = "fast"

    @model_validator(mode="after")
    def _range(self):
        duration = self.end - self.start
        if self.preset == "seedvr2":
            if not 0.5 <= duration <= SEEDVR2_MAX_SECONDS:
                raise ValueError(f"Select between 0.5 and {SEEDVR2_MAX_SECONDS} seconds for a SeedVR2 preview.")
            return self
        limit = POLISH_MAX_SECONDS if self.preset == "polish" else ENHANCEMENT_MAX_SECONDS
        if not 1 <= duration <= limit:
            raise ValueError(f"Select between 1 and {limit} seconds to enhance.")
        return self


class Watermark(BaseModel):
    file: str                       # image in <library>/.overlays/
    position: Literal["top_left", "top_right", "bottom_left", "bottom_right", "top_center", "bottom_center"] = "top_right"
    scale: float = Field(0.15, ge=0.03, le=0.6)     # fraction of frame width
    opacity: float = Field(0.85, ge=0.05, le=1.0)
    margin: float = Field(0.03, ge=0, le=0.3)       # fraction of the short side


class SfxLayer(BaseModel):
    file: str                       # audio in <library>/.music/
    at: float = Field(0.0, ge=0)    # seconds from clip start
    gain: int = Field(80, ge=0, le=100)


class ZoomMarker(BaseModel):
    at: float = Field(ge=0)         # seconds from clip start
    duration: float = Field(0.5, ge=0.1, le=10)
    zoom: float = Field(1.15, ge=1.0, le=3.0)


class ShakeMarker(BaseModel):
    """Camera shake: the frame jitters for `duration` seconds from `at`, easing
    out. `intensity` 1-100 = how far it moves (100 ≈ 6 % of the frame)."""
    at: float = Field(ge=0)
    duration: float = Field(0.4, ge=0.1, le=5)
    intensity: int = Field(50, ge=1, le=100)


TRANSITION_TYPES = Literal["cut", "fade", "fadeblack", "fadewhite", "dissolve", "wipeleft", "wiperight",
                           "wipeup", "wipedown", "slideleft", "slideright", "slideup", "slidedown",
                           "smoothleft", "smoothright", "zoomin", "circleopen", "circleclose", "radial",
                           "pixelize", "hblur", "squeezeh", "squeezev"]


class Transition(BaseModel):
    type: TRANSITION_TYPES = "cut"
    duration: float = Field(0.35, ge=0.1, le=2.0)


PLAYBACK = Literal["forward", "reverse", "bounce"]   # bounce = forward, then rewind
SOURCE_AUDIO = Literal["keep", "mute"]
DUCK = Literal["off", "light", "medium", "heavy"]      # sidechain presets, see render.DUCK_PRESETS


def _duck_value(v):
    """The old boolean `duck` maps onto the presets: true = medium, false = off."""
    if v is True:
        return "medium"
    if v is False or v is None:
        return "off"
    return v


class Segment(BaseModel):
    """One shot of a sequence render. Times in source seconds; zoom / shake
    markers are relative to the shot's own (retimed) start. `transition` is
    the transition INTO THE NEXT shot; None = the montage's default."""
    start: float = Field(ge=0)
    end: float
    speed: float = Field(1.0, ge=0.1, le=4.0)
    reverse: bool = False          # play this shot backwards (same output length as forward at this speed)
    smooth: bool = False           # slow-mo (< 1x) with motion interpolation on the final render only
    zoom_markers: list[ZoomMarker] = Field(default_factory=list, max_length=20)
    shake_markers: list[ShakeMarker] = Field(default_factory=list, max_length=20)
    transition: Transition | None = None
    playback: PLAYBACK = "forward"
    reverse_speed: float = Field(1.0, ge=1.0, le=4.0)   # speed of the rewind leg (reverse / bounce)
    source_audio: SOURCE_AUDIO = "keep"                  # this shot's own sound (music is global)
    source_gain_db: float = Field(0.0, ge=-30, le=6)

    @model_validator(mode="after")
    def _range(self):
        if self.end <= self.start:
            raise ValueError("End time must be after start time.")
        if self.reverse and self.end - self.start > 6.0:
            raise ValueError(f"A reversed shot can be at most 6 s of source ({self.end - self.start:.1f} s).")
        return self


LETTERBOX = Literal["none", "thin", "cinema", "wide"]   # bar height: 6 % / 12 % / 20 % of the frame, top and bottom


class Effects(BaseModel):
    """Generated looks layered on the framed picture (before captions). 0 = off."""
    model_config = ConfigDict(extra="forbid")

    vignette: int = Field(0, ge=0, le=100)     # darkened corners
    grain: int = Field(0, ge=0, le=100)        # film grain
    glow: int = Field(0, ge=0, le=100)         # bloom on the highlights
    aberration: int = Field(0, ge=0, le=100)   # chromatic aberration (red/blue fringes)
    halation: int = Field(0, ge=0, le=100)     # warm red glow around highlights
    sharpen: int = Field(0, ge=0, le=100)
    vhs: bool = False                          # soft, bleeding, scanlined tape look
    letterbox: LETTERBOX = "none"


FX_BLENDS = Literal["screen", "addition", "lighten", "overlay", "softlight"]


class FxLayer(BaseModel):
    """An overlay clip (lens flare, light leak, dust…) from <library>/.fx,
    blended over the picture from `at` seconds for the clip's own length.
    Black in the overlay disappears with screen / addition / lighten."""
    file: str
    at: float = Field(0.0, ge=0)
    opacity: int = Field(80, ge=5, le=100)
    blend: FX_BLENDS = "screen"
    flip: bool = False        # mirror horizontally (a second use of the same flare)
    speed: float = Field(1.0, ge=0.25, le=4.0)


class RenderPayload(BaseModel):
    """v1 ExportBody minus `path` (the job's video_id / clip_id say what to render),
    plus the Phase 3 recipe extras. Either start/end (one range) or `segments`
    (a sequence with transitions, per-shot speed and punch-ins)."""
    model_config = ConfigDict(extra="forbid")

    start: float | None = Field(None, ge=0)
    end: float | None = None
    segments: list[Segment] = Field(default_factory=list, max_length=60)
    transition: Transition = Field(default_factory=Transition)
    style: Literal["crop", "blur"] = "blur"
    vivid_amount: int = Field(0, ge=0, le=100)
    trim_x: float = Field(0.0, ge=0, le=40)
    trim_y: float = Field(0.0, ge=0, le=40)
    fg_crop: float = Field(0.0, ge=0, le=40)
    captions: bool = False
    caption_source: Literal["auto", "manual"] = "auto"
    caption_pos: Literal["bottom", "middle", "top"] = "bottom"
    caption_style: Literal["karaoke", "typewriter", "pop", "minimal"] = "karaoke"
    resolution: Literal["1080", "4k"] = "1080"
    codec: Literal["h264", "hevc", "av1"] = "h264"
    orientation: Literal["portrait", "landscape"] = "portrait"
    rotate: Literal["none", "right", "left", "180"] = "none"
    rotate_captions: bool = False
    loudness: bool = False
    zoom: Literal["none", "in"] = "none"
    look: Literal["none", "hdr"] = "none"
    look_sharp: int = Field(50, ge=0, le=100)
    grade: Literal["none", "teal_orange", "moody", "warm", "cool", "bw"] = "none"
    music: str = ""
    music_gain: int = Field(60, ge=0, le=100)
    duck: DUCK = "medium"                     # how hard the music ducks under the (mixed, post-gain) source audio
    source_audio: SOURCE_AUDIO = "keep"       # a plain range's own sound; per-shot for a montage (Segment)
    source_gain_db: float = Field(0.0, ge=-30, le=6)
    watermark: Watermark | None = None
    sfx: list[SfxLayer] = Field(default_factory=list, max_length=20)
    zoom_markers: list[ZoomMarker] = Field(default_factory=list, max_length=50)
    shake_markers: list[ShakeMarker] = Field(default_factory=list, max_length=50)
    playback: PLAYBACK = "forward"
    reverse_speed: float = Field(1.0, ge=1.0, le=4.0)
    crop_x: float = Field(0.5, ge=0.0, le=1.0)      # where the crop window sits (0 = left/top, 1 = right/bottom)
    crop_y: float = Field(0.5, ge=0.0, le=1.0)
    crop_zoom: float = Field(1.0, ge=1.0, le=3.0)   # zoom into the crop window
    effects: Effects = Field(default_factory=Effects)
    fx: list[FxLayer] = Field(default_factory=list, max_length=12)
    recipe_id: str | None = None    # recorded on the clips row when set
    peak_s: float | None = Field(None, ge=0)   # the moment (source seconds); recorded on the clip, never in a recipe
    hook_text: str | None = Field(None, max_length=160)    # burned on frame 1; from the clip, never a recipe
    payoff_text: str | None = Field(None, max_length=160)  # burned on the peak

    @field_validator("duck", mode="before")
    @classmethod
    def _duck(cls, v):
        return _duck_value(v)

    @model_validator(mode="after")
    def _range(self):
        if self.segments:
            return self
        if self.start is None or self.end is None:
            raise ValueError("Give a start and end, or a list of segments.")
        if self.end <= self.start:
            raise ValueError("End time must be after start time.")
        return self


class RecipeSettings(RenderPayload):
    """A recipe = a render payload without start/end (they come from the clip).
    `auto_trim` / `captions_if_speech` are auto-apply hints, not ffmpeg settings."""
    model_config = ConfigDict(extra="forbid")

    start: float | None = None
    end: float | None = None
    auto_trim: bool = False              # fill trim_x/trim_y from the borders asset
    captions_if_speech: bool = False     # only burn captions when the transcript has ≥20 words

    @model_validator(mode="after")
    def _range(self):  # start/end are placeholders here
        return self


class ClipPackPayload(BaseModel):
    start: float = Field(0.0, ge=0)
    end: float = Field(0.0, ge=0)     # 0 = to the end of the video
    max_len: float = Field(3.0, ge=1.0, le=5.0)
    min_len: float = Field(0.6, ge=0.2, le=3.0)

    @model_validator(mode="after")
    def _range(self):
        if self.end and self.end <= self.start:
            raise ValueError("End time must be after start time.")
        return self


class TightenPayload(BaseModel):
    threshold_db: float = -30.0
    min_silence: float = Field(0.5, ge=0.1, le=5.0)
    pad: float = Field(0.06, ge=0, le=1)


class SuggestPayload(BaseModel):
    count: int = Field(5, ge=1, le=12)


class DialoguePayload(BaseModel):
    """Speech runs from the transcript's word timing (or silence detection
    when there is no transcript)."""
    gap: float = Field(0.8, ge=0.2, le=5.0)        # a pause longer than this ends a line
    min_len: float = Field(0.6, ge=0.1, le=10.0)   # drop lines shorter than this


class TagsPayload(BaseModel):
    """Gemini labels every scene interval (closeup / gameplay / cutscene ...)."""
    pass


class PostkitPayload(BaseModel):
    pass


class StylePayload(BaseModel):
    style_id: str
    url: str | None = None


class OwnMoment(BaseModel):
    """One piece of the user's own story, in source seconds. `text` is only for showing it in the app."""
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    text: str | None = Field(None, max_length=400)

    @model_validator(mode="after")
    def _ok(self):
        if not 0.3 <= self.end - self.start <= 30:
            raise ValueError("Each moment must be between 0.3 and 30 seconds.")
        return self


def check_moments(opening: str, moments: list[OwnMoment]) -> None:
    if opening == "moments" and not moments:
        raise ValueError("Add at least one moment first.")
    if opening == "moments" and not 1.5 <= sum(m.end - m.start for m in moments) <= 60:
        raise ValueError("Your moments must add up to between 1.5 and 60 seconds.")


class StyleEditPayload(BaseModel):
    """A finished short in a fixed style (studio/core/style_edit.py STYLES)."""
    style: Literal["bare_minimum", "like_a_taxi", "emotional", "flashy"] = "bare_minimum"
    music: str                                   # file name in <library>/.music
    seed: int = Field(0, ge=0, le=1_000_000)     # 0 = the best shots; others trade some for runners-up
    format: Literal["square", "tall", "portrait"] = "square"
    text: str | None = Field(None, max_length=200)   # hook lines split by / or a new line; *word* = coloured
    text_style: Literal["line", "word"] = "line"     # the line builds up | one word at a time in changing colours
    text_pos: Literal["middle", "low"] = "middle"
    cut_text: str | None = Field(None, max_length=400)   # one line per row, spread over the beat cuts
    end_text: str | None = Field(None, max_length=80)    # shown on black at the end
    look: Literal["dark", "colour", "cool", "faded", "steel"] = "dark"
    opening: Literal["scene", "text", "moments"] = "scene"      # flashy: a spoken scene, or slow shots with typed text; any style: own moments
    moments: list[OwnMoment] = Field(default_factory=list, max_length=20)      # in the order they play
    scene_s: float = Field(30, ge=12, le=50)         # emotional, flashy: about how long the spoken scene runs
    # swapped shots: slot (hook1.., cover1.., 1..15) -> source second it starts at
    picks: dict[Literal["hook1", "hook2", "hook3", "1", "2", "3", "4", "5", "6", "7", "8",
                        "9", "10", "11", "12", "13", "14", "15",
                        "cover1", "cover2", "cover3", "cover4", "cover5", "cover6"], Annotated[float, Field(ge=0)]] = Field(default_factory=dict)
    dialogue_start: float | None = Field(None, ge=0)  # source seconds: a spoken line as the hook
    dialogue_end: float | None = Field(None, ge=0)
    handle: str | None = Field(None, max_length=40)
    text_behind: bool = False                        # cut text (or the closing words) goes behind the character
    half_grey: bool = False                          # one close-up half grey, half colour
    codec: Literal["h264", "hevc", "av1"] = "h264"
    music_gain: float = Field(100, ge=0, le=100)

    @model_validator(mode="after")
    def _check(self):
        if not self.music or self.music != Path(self.music).name or self.music.startswith("."):
            raise ValueError("Pick a song first.")
        if (self.dialogue_start is None) != (self.dialogue_end is None):
            raise ValueError("Give both a start and an end for the spoken line.")
        if self.dialogue_start is not None and self.dialogue_end <= self.dialogue_start:
            raise ValueError("The spoken line must end after it starts.")
        self.text = (self.text or "").strip() or None
        self.handle = (self.handle or "").strip() or None
        self.end_text = (self.end_text or "").strip() or None
        rows = [r.strip() for r in (self.cut_text or "").splitlines() if r.strip()]
        most = {"bare_minimum": 16, "like_a_taxi": 12, "emotional": 2, "flashy": 15}[self.style]
        if len(rows) > most and self.style == "emotional":
            raise ValueError("The closing words can have at most 2 rows.")
        if len(rows) > most:
            raise ValueError(f"Text during the cuts can have at most {most} rows, one per cut.")
        self.cut_text = "\n".join(rows) or None
        check_moments(self.opening, self.moments)
        return self


class StyleTextPayload(BaseModel):
    """Text ideas for the style edit these choices would make."""
    style: Literal["bare_minimum", "like_a_taxi", "emotional", "flashy"] = "bare_minimum"
    music: str | None = None
    seed: int = Field(0, ge=0, le=1_000_000)
    # swapped shots: slot (hook1.., cover1.., 1..15) -> source second it starts at
    picks: dict[Literal["hook1", "hook2", "hook3", "1", "2", "3", "4", "5", "6", "7", "8",
                        "9", "10", "11", "12", "13", "14", "15",
                        "cover1", "cover2", "cover3", "cover4", "cover5", "cover6"], Annotated[float, Field(ge=0)]] = Field(default_factory=dict)
    dialogue_start: float | None = Field(None, ge=0)
    dialogue_end: float | None = Field(None, ge=0)
    opening: Literal["scene", "text", "moments"] = "scene"
    moments: list[OwnMoment] = Field(default_factory=list, max_length=20)
    scene_s: float = Field(30, ge=12, le=50)
    idea: str | None = Field(None, max_length=200)     # what the editor is after, in their words
    handle: str | None = Field(None, max_length=40)

    @model_validator(mode="after")
    def _check(self):
        if self.music and self.music != Path(self.music).name:
            raise ValueError("music must be a file in the music folder.")
        if self.dialogue_start is None or self.dialogue_end is None or self.dialogue_end <= self.dialogue_start:
            self.dialogue_start = self.dialogue_end = None
        check_moments(self.opening, self.moments)
        self.idea = (self.idea or "").strip() or None
        return self


class ResolvePayload(BaseModel):
    """A finished style edit (the job's clip_id) as a DaVinci Resolve timeline with its media."""


class BeatsPayload(BaseModel):
    """Beat grid for one track in <library>/.music (file name, no path)."""
    name: str

    @model_validator(mode="after")
    def _plain_name(self):
        n = self.name.strip()
        if not n or n != Path(n).name or n.startswith("."):
            raise ValueError("name must be a file in the music folder.")
        self.name = n
        return self


class PlanPayload(BaseModel):
    target_length: float = Field(30.0, ge=8, le=180)
    max_shots: int = Field(8, ge=2, le=12)
    style_id: str | None = None      # plan "in the style of" an analysed Short


PAYLOADS: dict[str, type[BaseModel]] = {
    "noop": NoopPayload,
    "transcribe": TranscribePayload,
    "download": DownloadPayload,
    "scenes": ScenesPayload,
    "borders": BordersPayload,
    "convert": ConvertPayload,
    "enhance": EnhancePayload,
    "render": RenderPayload,
    "style_edit": StyleEditPayload,
    "style_text": StyleTextPayload,
    "resolve": ResolvePayload,
    "clippack": ClipPackPayload,
    "tighten": TightenPayload,
    "suggest": SuggestPayload,
    "postkit": PostkitPayload,
    "style": StylePayload,
    "plan": PlanPayload,
    "dialogue": DialoguePayload,
    "tags": TagsPayload,
    "beats": BeatsPayload,
    "preview": RenderPayload,   # a draft of a render: same payload, 540 px output under work/preview
}

# Job types that need a video_id.
NEEDS_VIDEO = {"style_edit", "style_text", "resolve", "transcribe", "scenes", "borders", "convert", "render", "clippack",
               "tighten", "suggest", "postkit", "plan", "dialogue", "tags", "preview", "enhance"}


def _explain(e: ValidationError) -> str:
    """One plain-words line: 'vivid: Extra inputs are not permitted'."""
    errs = e.errors()
    if not errs:
        return "invalid payload"
    first = errs[0]
    loc = ".".join(str(x) for x in first.get("loc", ()) if x != "__root__")
    msg = str(first.get("msg", "invalid")).replace("Value error, ", "")
    return f"{loc}: {msg}" if loc else msg


def validate_payload(job_type: str, payload: dict | None) -> dict:
    """Parse + normalise a payload for `job_type`; raises ValueError."""
    model = PAYLOADS.get(job_type)
    if model is None:
        raise ValueError(f"unknown job type {job_type!r}")
    try:
        return model.model_validate(payload or {}).model_dump()
    except ValidationError as e:
        raise ValueError(_explain(e)) from e


def validate_recipe(settings: dict | None) -> dict:
    """Recipe settings as stored in `recipes.settings`; raises ValueError."""
    try:
        return RecipeSettings.model_validate(settings or {}).model_dump(exclude={"start", "end", "recipe_id", "segments", "peak_s", "hook_text", "payoff_text",
                                                                           "source_audio", "source_gain_db"})
    except ValidationError as e:
        raise ValueError(_explain(e)) from e

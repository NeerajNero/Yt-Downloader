"""Pure-function tests for studio.core: caption writers, filter builders,
encoder table, payload schemas, and the Gemini adapters with the API mocked."""

import json
import re
from pathlib import Path
from unittest import mock

import pytest

from studio.config import encoder_works
from studio.schemas import validate_payload, validate_recipe
from studio.core import captions, encoders, gemini, render
from studio.core.ffmpeg import Tools

TRANSCRIPT = {
    "language": "en", "duration": 10.0, "model": "small",
    "segments": [{"start": 1.0, "end": 3.0, "text": "hello there world",
                  "words": [{"w": "hello", "s": 1.0, "e": 1.4}, {"w": "there", "s": 1.5, "e": 1.9},
                            {"w": "world", "s": 2.2, "e": 3.0}]},
                 {"start": 6.0, "end": 8.0, "text": "second line",
                  "words": [{"w": "second", "s": 6.0, "e": 6.5}, {"w": "line", "s": 6.6, "e": 8.0}]}],
}


def test_hardware_encoder_probe_uses_a_supported_frame_size(monkeypatch):
    monkeypatch.setattr(Tools, "has_encoder", lambda *_: True)

    def encode(command, **kwargs):
        source = command[command.index("-i") + 1]
        width, height = map(int, re.search(r"s=(\d+)x(\d+)", source).groups())
        return mock.Mock(returncode=0 if min(width, height) >= 256 else 1)

    monkeypatch.setattr("studio.config.subprocess.run", encode)
    assert encoder_works(Tools("ffmpeg"), "h264_nvenc")


def test_captions_karaoke_shifts_to_clip_start(tmp_path):
    out = tmp_path / "c.ass"
    n = captions.write_captions_ass(TRANSCRIPT, 0.5, 5.0, out)
    text = out.read_text()
    assert n == 1  # second line is outside the clip
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text
    assert "Dialogue: 0,0:00:00.50,0:00:02.50,Cap" in text
    assert "{\\k39}hello {\\k39}there {\\k79}world" in text  # int() truncation, as v1
    # Cap sits inside the safe area; Hook / Payoff styles are always declared
    assert "Style: Cap,Arial,88,&H003CA3F2,&H00FFFFFF,&H00101317,&H80101317,1,0,0,0,100,100,1,0,1,6,2,2,54,162,384,1" in text
    assert "Style: Hook,Arial,141,&H00FFFFFF,&H00FFFFFF,&H00101317,&H80101317,1,0,0,0,100,100,1,0,1,9,3,8,54,162,192,1" in text
    assert "Style: Payoff,Arial,114,&H00FFFFFF,&H00FFFFFF,&H00101317,&H80101317,1,0,0,0,100,100,1,0,1,9,3,5,54,162,0,1" in text
    # a hook on frame 1 (0 → peak-0.5) suppresses the karaoke line it overlaps; the payoff sits on the peak
    n = captions.write_captions_ass(TRANSCRIPT, 0.5, 5.0, out, hook_text="Watch this", payoff_text="Boom", peak_out_s=2.0)
    text = out.read_text()
    assert n == 2 and "{\\k" not in text and "Cap,,0,0,0,,{" not in text
    assert "Dialogue: 2,0:00:00.00,0:00:01.50,Hook,,0,0,0,,{\\fs141}Watch this" in text   # fits at the ceiling
    assert "Dialogue: 2,0:00:02.00,0:00:03.80,Payoff,,0,0,0,,{\\fs114}Boom" in text
    n = captions.write_captions_ass(TRANSCRIPT, 0.5, 5.0, out, hook_text="Watch this", payoff_text="Boom", peak_out_s=2.0,
                                    suppress_during_hook_payoff=False)
    assert n == 3 and "{\\k39}hello" in out.read_text()


def test_captions_pop_uppercase_and_two_layers(tmp_path):
    out = tmp_path / "c.ass"
    n = captions.write_captions_ass(TRANSCRIPT, 0, 10, out, style="pop", orientation="landscape")
    text = out.read_text()
    assert n == 4  # 2 lines x (glow + text)
    assert "HELLO THERE WORLD" in text and "PlayResX: 1920" in text
    assert text.count("Dialogue: 1,") == 2


def test_manual_captions(tmp_path):
    out = tmp_path / "m.ass"
    manual = {"speed": 2.0, "items": [{"text": "first youtube video", "start": 1.0, "duration": 4.0},
                                      {"text": "outside", "start": 30, "duration": 2}]}
    n = captions.write_manual_captions_ass(manual, 0, 10, out, style="minimal", position="top")
    text = out.read_text()
    assert n == 1 and "first youtube video" in text and ",3,2,8,54,162,192,1" in text
    assert "Style: Hook,Arial,102," in text and ",6,3,8,54,162,192,1" in text and "Style: Payoff,Arial,83," in text   # outline never under 6
    # the manual item (1 → 5 s) overlaps the payoff window (4 → 5.8): suppressed; the hook (0 → 3) stays
    n = captions.write_manual_captions_ass(manual, 0, 10, out, style="minimal", position="top",
                                           hook_text="the start", payoff_text="the hit", peak_out_s=4.0)
    text = out.read_text()
    assert n == 2 and "first youtube video" not in text
    assert "Dialogue: 2,0:00:00.00,0:00:03.00,Hook,,0,0,0,,{\\fs102}the start" in text and "0:00:04.00,0:00:05.80,Payoff,,0,0,0,,{\\fs83}the hit" in text
    # overlay only (captions off in the recipe)
    n = captions.write_overlay_ass("Only a hook", None, None, 10.0, out, style="pop", orientation="landscape")
    text = out.read_text()
    assert n == 1 and "PlayResX: 1920" in text and "Hook,,0,0,0,,{\\fs154}Only a hook" in text and "Payoff,,0" not in text
    assert "Style: Hook,Arial,154," in text and ",12,6,8,96,288,108,1" in text and "Style: Payoff,Arial,125," in text   # shadow never over 6


def test_safe_margins_every_position_both_orientations():
    assert captions.safe_margins("bottom", "portrait") == (2, 54, 162, 384)
    assert captions.safe_margins("middle", "portrait") == (5, 54, 162, 0)
    assert captions.safe_margins("top", "portrait") == (8, 54, 162, 192)
    assert captions.safe_margins("bottom", "landscape") == (2, 96, 288, 216)
    assert captions.safe_margins("middle", "landscape") == (5, 96, 288, 0)
    assert captions.safe_margins("top", "landscape") == (8, 96, 288, 108)
    assert captions.safe_margins("weird", "nope") == (2, 54, 162, 384)   # falls back to bottom / portrait
    for style, cap, hook, hook_floor, payoff, payoff_floor, outline, shadow in (
            ("karaoke", 88, 141, 79, 114, 70, 9.0, 3.0), ("pop", 96, 154, 86, 125, 77, 12.0, 6.0), ("minimal", 64, 102, 58, 83, 51, 6.0, 3.0)):
        hp = captions.hp_sizes(style)
        assert (hp["cap"], hp["hook"], hp["hook_floor"], hp["payoff"], hp["payoff_floor"], hp["outline"], hp["shadow"]) == \
            (cap, hook, hook_floor, payoff, payoff_floor, outline, shadow)
    assert (captions.max_text_px("portrait"), captions.max_text_px("landscape")) == (864, 1536)


def test_hook_payoff_events_timing():
    ev = captions.hook_payoff_events("Hook", "Payoff", 4.0, 10.0)
    assert [(e["style"], e["start"], e["end"]) for e in ev] == [("Hook", 0.0, 3.0), ("Payoff", 4.0, 5.8)]
    # no peak: hook runs the full 3 s, no payoff
    assert [(e["style"], e["start"], e["end"]) for e in captions.hook_payoff_events("Hook", "Payoff", None, 10.0)] == [("Hook", 0.0, 3.0)]
    # peak near the start: the hook ends 0.5 s before it (shorter than 1 s); too close = no hook at all
    assert [(e["style"], e["end"]) for e in captions.hook_payoff_events("Hook", "P", 1.2, 10.0)] == [("Hook", 0.7), ("Payoff", 3.0)]
    assert [e["style"] for e in captions.hook_payoff_events("Hook", "P", 0.4, 10.0)] == ["Payoff"]
    # payoff clamped at the end of the clip; hook clamped by a very short clip
    assert captions.hook_payoff_events(None, "P", 9.0, 10.0)[0]["end"] == 10.0
    assert captions.hook_payoff_events("H", None, None, 2.0)[0]["end"] == 2.0
    # empty / whitespace texts give nothing
    assert captions.hook_payoff_events("  ", "", 4.0, 10.0) == []


def test_fit_font_size_by_pixels():
    short, eight, overlong = "Watch this", "the boss shows up and we all die", "the boss finally shows up and we all die here"
    # a short hook lands at the ceiling on one line
    assert captions.fit_font_size(short, 864, 141, 79) == (141, ["Watch this"], True)
    # eight words: two balanced lines (17 chars max) fit from 89 px down (17 * 89 * 0.55 = 832 <= 864; 93 would be 870)
    f = captions.fit_font_size(eight, 864, 141, 79)
    assert f == (89, ["the boss shows", "up and we all die"], True)
    # landscape is wide enough for the same text at the ceiling
    f = captions.fit_font_size(eight, 1536, 141, 79)
    assert f.size == 141 and len(f.lines) == 2 and f.fits
    # overlong: even the floor needs three lines -> floor, three balanced lines, fits=False
    f = captions.fit_font_size(overlong, 864, 141, 79)
    assert f.size == 79 and len(f.lines) == 3 and not f.fits and max(len(x) for x in f.lines) <= 19
    assert captions.fit_font_size(overlong, 1536, 141, 79).fits   # ... but two lines in landscape (at 125 px)
    assert captions.fit_font_size("", 864, 141, 79) == (141, [], True)
    assert captions.fit_font_size("x", 864, 79, 79).size == 79   # ceiling == floor
    # the warning the render result carries
    assert captions.fit_warning(overlong, "Boom") == "hook needs 3 lines"
    assert captions.fit_warning(overlong, overlong) == "hook needs 3 lines"   # the payoff's 70 px floor still fits two lines
    assert captions.fit_warning(overlong, overlong + " tonight") == "hook needs 3 lines; payoff needs 3 lines"
    assert captions.fit_warning(overlong, None, "karaoke", "landscape") is None and captions.fit_warning("hi", "ok") is None
    # the events carry the chosen size, lines joined with \N, braces neutralised
    ev = captions.hook_payoff_events(eight, "a {b}", 5.0, 10.0)
    assert (ev[0]["fs"], ev[0]["lines"], ev[0]["fits"]) == (89, 2, True)
    assert captions._hp_dialogue(ev[0]).endswith("Hook,,0,0,0,,{\\fs89}the boss shows\\Nup and we all die")
    assert captions._hp_dialogue(ev[1]).endswith("Payoff,,0,0,0,,{\\fs114}a (b)")
    ev = captions.hook_payoff_events(eight, None, None, 10.0, orientation="landscape")
    assert ev[0]["fs"] == 141
    s = render.RenderSettings(start=0, end=5, hook_text=overlong, caption_style="karaoke")
    assert render.captions_warning(s) == "hook needs 3 lines"
    s.rotate, s.rotate_captions = "right", True     # captions are built landscape, then rotated with the frame
    assert render.captions_warning(s) is None
    assert render.captions_warning(render.RenderSettings(start=0, end=5)) is None


def test_render_burns_hook_without_transcript_or_captions(tmp_path):
    src = tmp_path / "src.mkv"; src.write_bytes(b"x")
    seen = {}

    def fake_run(self, cmd, duration, report, should_cancel, note=None, stderr_sink=None):
        graph = cmd[cmd.index("-filter_complex") + 1]
        m = re.search(r"subtitles=filename='([^']+)'", graph)
        seen["graph"] = graph
        seen["ass"] = Path(m.group(1).replace("\\:", ":")).read_text() if m else None

    with mock.patch.object(Tools, "run_progress", fake_run), mock.patch.object(Tools, "probe_fps", return_value=30.0), \
         mock.patch.object(Tools, "has_subtitles_filter", return_value=True):
        s = render.RenderSettings(start=10, end=20, captions=False, hook_text="Watch this", payoff_text="Boom", peak_s=14)
        render.run_export(src, tmp_path / "o.mp4", s, Tools("ffmpeg"), "libx264", lambda *_: None, lambda: False)
    assert seen["ass"] and "Hook,,0,0,0,,{\\fs141}Watch this" in seen["ass"] and "0:00:04.00,0:00:05.80,Payoff,,0,0,0,,{\\fs114}Boom" in seen["ass"]
    assert "Cap,,0,0,0,," not in seen["ass"]
    # a montage: the peak maps through the shots (shot 2 at 2x from offset 2.6 → 10 s lands at 3.6 s)
    with mock.patch.object(Tools, "run_progress", fake_run), mock.patch.object(Tools, "probe_fps", return_value=30.0), \
         mock.patch.object(Tools, "has_subtitles_filter", return_value=True):
        s = render.RenderSettings(segments=[{"start": 1, "end": 4}, {"start": 8, "end": 12, "speed": 2}], transition={"type": "fade", "duration": 0.4},
                                  style="crop", payoff_text="Boom", peak_s=10)
        render.run_export(src, tmp_path / "o.mp4", s, Tools("ffmpeg"), "libx264", lambda *_: None, lambda: False)
    assert "0:00:03.60,0:00:04.60,Payoff,,0,0,0,,{\\fs114}Boom" in seen["ass"]   # clamped at the 4.6 s montage end
    # no text at all: no subtitles filter
    with mock.patch.object(Tools, "run_progress", fake_run), mock.patch.object(Tools, "probe_fps", return_value=30.0):
        render.run_export(src, tmp_path / "o.mp4", render.RenderSettings(start=0, end=5), Tools("ffmpeg"), "libx264", lambda *_: None, lambda: False)
    assert seen["ass"] is None
    assert render.output_name("X", render.RenderSettings(start=0, end=5, hook_text="h"), False) == "X_9x16_0s-5s_blur_hook.mp4"
    assert render.output_name("X", render.RenderSettings(start=0, end=5, captions=True, payoff_text=" p "), False) == "X_9x16_0s-5s_blur_cap_hook.mp4"
    assert "_hook" not in render.output_name("X", render.RenderSettings(start=0, end=5, hook_text="  "), False)


def test_export_filter_blur_and_crop():
    blur = render.export_filter("blur", 60, trim_x=2, fg_crop=10, width=1080, height=1920, look="hdr", grade="warm")
    assert blur.startswith("[0:v]crop=") and "split=2[bgin][fgin]" in blur
    assert "gblur=sigma=24.0" in blur and "vibrance=intensity=0.6" in blur
    assert "unsharp=7:7:" in blur and "colorbalance=rs=0.07" in blur
    crop = render.export_filter("crop", 0, width=1920, height=1080, rotate="right")
    assert crop.startswith("transpose=1,crop=min(iw\\,ih*1.77778)")
    assert "scale=1920:1080" in crop


def test_crop_window_position_and_zoom():
    """The Frame step's draggable box: crop window placed by crop_x/crop_y, divided by crop_zoom."""
    moved = render.export_filter("crop", 0, width=1080, height=1920, crop_x=0.2, crop_y=0.5)
    assert moved.startswith("crop=w=min(iw\\,ih*0.56250):h=min(ih\\,iw/0.56250):x=(iw-out_w)*0.200:y=(ih-out_h)*0.500,scale=1080:1920")
    zoomed = render.export_filter("crop", 0, width=1080, height=1920, crop_x=1.0, crop_y=0.0, crop_zoom=1.5)
    assert "crop=w=(min(iw\\,ih*0.56250))/1.5000:h=(min(ih\\,iw/0.56250))/1.5000:x=(iw-out_w)*1.000:y=(ih-out_h)*0.000" in zoomed
    pad = render.export_filter("blur", 0, fg_crop=10, width=1080, height=1920, crop_x=0.3, crop_y=0.7, crop_zoom=2)
    assert "[fgin]crop=w=(iw)/2.0000:h=(ih)/2.0000:x=(iw-out_w)*0.300:y=(ih-out_h)*0.700,crop=trunc(iw*0.8000/2)*2:ih,scale=" in pad
    assert render.export_filter("blur", 0, width=1080, height=1920, crop_x=0.1) == render.export_filter("blur", 0, width=1080, height=1920)  # no zoom on the pad = whole picture, position irrelevant
    s = render.RenderSettings(start=0, end=3, style="crop", crop_x=0.25, crop_zoom=1.5)
    s.validate()
    assert render.output_name("X", s, False) == "X_9x16_0s-3s_crop_win25-50x150.mp4"
    with pytest.raises(ValueError, match="zoom"):
        render.RenderSettings(start=0, end=3, crop_zoom=5).validate()
    pl = validate_payload("render", {"start": 0, "end": 3, "crop_x": 0.1, "crop_zoom": 2})
    assert pl["crop_x"] == 0.1 and pl["crop_y"] == 0.5 and pl["crop_zoom"] == 2.0
    rec = validate_recipe({"style": "crop", "crop_zoom": 1.2})
    assert rec["crop_zoom"] == 1.2


def test_output_name_matches_v1_pattern():
    s = render.RenderSettings(start=157, end=183, style="blur", vivid_amount=60, fg_crop=20,
                              captions=True, caption_style="typewriter")
    assert render.output_name("Batman", s, False) == "Batman_9x16_157s-183s_blur_vivid60_z20_cap-type.mp4"


def test_render_settings_validation():
    with pytest.raises(ValueError):
        render.RenderSettings(start=5, end=2).validate()
    with pytest.raises(ValueError):
        render.RenderSettings(start=0, end=2, grade="nope").validate()
    render.RenderSettings(start=0, end=2, rotate="left", resolution="4k").validate()


def test_encoders_table():
    assert encoders.video_args("libx264", "final")[:4] == ["-c:v", "libx264", "-crf", "18"]
    assert "h264_amf" in encoders.video_args("h264_amf", "fast")
    assert encoders.video_args("h264_videotoolbox", "edit")[-2:] == ["-pix_fmt", "yuv420p"]
    for enc in encoders.ENCODERS:  # proxy profile exists everywhere and is the cheap one
        assert enc in encoders.video_args(enc, "proxy")
    assert encoders.video_args("libx264", "proxy")[2:6] == ["-crf", "30", "-preset", "veryfast"]
    with pytest.raises(ValueError):
        encoders.video_args("libx265", "final")


def test_payload_schemas():
    p = validate_payload("render", {"start": 1, "end": 5, "caption_style": "pop"})
    assert p["style"] == "blur" and p["caption_style"] == "pop"
    with pytest.raises(ValueError):
        validate_payload("render", {"start": 1, "end": 5, "grade": "vhs"})
    with pytest.raises(ValueError):
        validate_payload("clippack", {"max_len": 9})
    with pytest.raises(ValueError, match="after start"):
        validate_payload("render", {"start": 5, "end": 2})
    with pytest.raises(ValueError):
        validate_payload("teleport", {})
    assert validate_payload("download", {"url": "https://x"})["quality"] == "best"
    # peak_s rides on a render payload but never into a recipe
    assert validate_payload("render", {"start": 1, "end": 5, "peak_s": 3.25})["peak_s"] == 3.25
    assert validate_payload("render", {"start": 1, "end": 5})["peak_s"] is None
    with pytest.raises(ValueError):
        validate_payload("render", {"start": 1, "end": 5, "peak_s": -1})
    assert "peak_s" not in validate_recipe({"style": "crop", "peak_s": 3.0})
    p = validate_payload("render", {"start": 1, "end": 5, "hook_text": "Watch", "payoff_text": "Boom"})
    assert (p["hook_text"], p["payoff_text"]) == ("Watch", "Boom")
    r = validate_recipe({"style": "crop", "hook_text": "x", "payoff_text": "y"})
    assert "hook_text" not in r and "payoff_text" not in r


def test_suggest_clips_with_mocked_gemini(tmp_path):
    fake = {"clips": [{"start": 1, "end": 12, "title": "T", "hook": "H", "reason": "R"},
                      {"start": 8, "end": 9, "title": "too short", "hook": "", "reason": ""},
                      {"start": 5, "end": 500, "title": "clamped", "hook": "", "reason": ""}]}
    tools = Tools("ffmpeg")
    with mock.patch.object(gemini, "generate", return_value=fake) as gen, \
         mock.patch.object(gemini, "_extract_keyframes", return_value=[(2.0, "AAAA")]), \
         mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}):
        out = gemini.suggest_clips(Path("x.mkv"), "Title", 20.0, TRANSCRIPT, {"scenes": [4.0], "duration": 20.0},
                                   tools, lambda: False, count=2)
    prompt = gen.call_args.args[0][0]["text"]
    assert "Pick the 2 best segments" in prompt and "[1-3s] hello there world" in prompt
    assert [c["end"] for c in out["clips"]] == [12.0, 20.0]


def test_post_kit_with_mocked_gemini():
    with mock.patch.object(gemini, "generate", return_value={"title": "T", "description": "D",
                                                              "hashtags": ["#a", "b", " "]}):
        out = gemini.post_kit("Title", TRANSCRIPT)
    assert out["hashtags"] == ["a", "b"] and out["title"] == "T"


def test_transcribe_has_speech_threshold():
    from studio.core.transcribe import has_speech, word_count
    assert word_count(TRANSCRIPT) == 5 and not has_speech(TRANSCRIPT) and has_speech(TRANSCRIPT, min_words=5)


def test_punch_filter_and_watermark_chain():
    f = render._punch_filter(1080, 1920, 30, 8.0, [{"at": 2, "duration": 0.5, "zoom": 1.2}], base_target=None)
    assert f.startswith("zoompan=z='1+(0.2000*between(in_time,2.000,2.500)")
    frag, label = render._watermark_chain(1080, 1920, {"position": "top_left", "scale": 0.1, "opacity": 0.5}, "vbase", 3)
    assert label == "vwm" and "[3:v]format=rgba,scale=108:-1,colorchannelmixer=aa=0.500[wm]" in frag
    assert "overlay=32:32" in frag


def test_output_name_recipe_extras():
    s = render.RenderSettings(start=0, end=5, watermark={"file": "l.png"}, sfx=[{"file": "a.mp3"}],
                              zoom_markers=[{"at": 1}, {"at": 2}])
    assert render.output_name("X", s, True).endswith("_music_wm_sfx_punch2.mp4")
    # an aligned drop gets its own name so it never overwrites the unaligned render
    assert render.output_name("X", s, True, aligned=True).endswith("_music_drop_wm_sfx_punch2.mp4")
    assert "_drop" not in render.output_name("X", s, False, aligned=True)  # no music, no drop
    assert "_drop" not in render.output_name("X", s, True, aligned=False)


def test_music_offset_aligns_drop():
    assert render.music_offset(10.0, 4.0) == (6.0, 0)        # drop after the peak: seek into the track
    assert render.music_offset(4.0, 4.0) == (0.0, 0)         # drop on the peak: play from the top
    assert render.music_offset(1.5, 4.0) == (0.0, 2500)      # drop before the peak: delay the track
    assert render.music_offset(0.0004, 4.0) == (0.0, 4000)   # rounded to whole milliseconds


def test_source_to_output():
    one = render.RenderSettings(start=10, end=20).layout()
    assert one[0]["offset"] == 0.0 and one[0]["len"] == 10.0
    assert render.source_to_output(14, one) == 4.0
    assert render.source_to_output(9.9, one) is None and render.source_to_output(20, one) == 10.0
    fast = [{"start": 10.0, "end": 20.0, "speed": 1.5, "offset": 0.0}]
    assert render.source_to_output(14, fast) == pytest.approx(2.6667, abs=1e-3)
    # two shots with a gap between them (hard cut): the gap maps to nothing
    s = render.RenderSettings(segments=[{"start": 0, "end": 4}, {"start": 8, "end": 12, "speed": 2}], transition={"type": "cut"})
    layout = s.layout()
    assert [L["offset"] for L in layout] == [0.0, 4.0]
    assert render.source_to_output(2, layout) == 2.0 and render.source_to_output(10, layout) == 5.0
    assert render.source_to_output(6, layout) is None and render.source_to_output(13, layout) is None


def test_music_plan_and_inputs():
    m = Path("bed.mp3")
    # aligned: seek, no loop, apad, fade-out, no adelay when the drop is later than the peak
    args, chain = render._music_inputs(m, 1, 0.72, 12.0, seek_s=2.5, delay_ms=0)
    assert args == ["-ss", "2.500", "-i", "bed.mp3"]
    assert chain == "[1:a]apad,volume=0.72,afade=t=out:st=11.920:d=0.08[mus]"
    # aligned with the drop before the peak: adelay first
    args, chain = render._music_inputs(m, 2, 0.72, 12.0, seek_s=0.0, delay_ms=1500)
    assert args == ["-ss", "0.000", "-i", "bed.mp3"] and chain == "[2:a]adelay=1500|1500,apad,volume=0.72,afade=t=out:st=11.920:d=0.08[mus]"
    # unaligned: the old infinite loop, no seek / adelay / apad, still the fade-out
    args, chain = render._music_inputs(m, 1, 0.72, 12.0)
    assert args == ["-stream_loop", "-1", "-i", "bed.mp3"] and chain == "[1:a]volume=0.72,afade=t=out:st=11.920:d=0.08[mus]"
    assert "adelay" not in chain and "apad" not in chain and "-ss" not in args
    # music_plan: the pure decision the adapter and the renderer share
    s = render.RenderSettings(start=10, end=20, music="bed.mp3", peak_s=14)
    p = render.music_plan(s, 9.0)
    assert p["aligned"] and (p["seek_s"], p["delay_ms"], p["drop_at_output_s"]) == (5.0, 0, 4.0)
    p = render.music_plan(s, 1.0)
    assert p["aligned"] and (p["seek_s"], p["delay_ms"], p["drop_at_output_s"]) == (0.0, 3000, 4.0)
    assert render.music_plan(s, None)["reason"].startswith("the track has no drop")
    assert render.music_plan(render.RenderSettings(start=10, end=20, music="bed.mp3"), 9.0)["reason"] == "the clip has no peak"
    assert render.music_plan(s, 9.0, has_music=False)["reason"] == "no music track"
    assert render.music_plan(render.RenderSettings(start=10, end=20, music="bed.mp3", peak_s=25), 9.0)["reason"] == "the peak is outside the range"
    with pytest.raises(ValueError, match="peak"):
        render.RenderSettings(start=0, end=5, peak_s=-1).validate()


def test_recipe_validation():
    from studio.schemas import validate_recipe
    r = validate_recipe({"style": "crop", "auto_trim": True, "watermark": {"file": "l.png", "scale": 0.2}})
    assert r["auto_trim"] is True and r["watermark"]["position"] == "top_right" and "start" not in r
    with pytest.raises(ValueError):
        validate_recipe({"zoom_markers": [{"at": -1}]})


def test_sequence_layout_and_graph():
    s = render.RenderSettings(segments=[{"start": 1, "end": 4}, {"start": 8, "end": 12, "speed": 2},
                                        {"start": 14, "end": 18, "speed": 0.5, "zoom_markers": [{"at": 1}]}],
                              transition={"type": "fade", "duration": 0.4}, style="crop")
    s.validate()
    layout, total, bounds = render.sequence_layout(s.segments, s.transition)
    assert [round(L["len"], 2) for L in layout] == [3.0, 2.0, 8.0]
    assert [round(L["offset"], 2) for L in layout] == [0.0, 2.6, 4.2] and round(total, 2) == 12.2
    assert [b["d"] for b in bounds] == [0.4, 0.4] and bounds[0]["kind"] == "fade"
    inputs, graph, v, a = render.sequence_graph(s, layout, bounds, 30.0, 1080, 1920, "none")
    assert inputs.count("{SRC}") == 3 and inputs[:4] == ["-ss", "1.000", "-to", "4.000"]
    assert "[1:v]setpts=(PTS-STARTPTS)/2.0000,fps=30.0000,crop=" in graph
    assert "[1:a]asetpts=PTS-STARTPTS,atempo=2.0000" in graph and "atempo=0.5000" in graph
    assert "zoompan=z='1+(0.1500*between(in_time,1.000,1.500)" in graph
    assert "xfade=transition=fade:duration=0.400:offset=2.600[vx1]" in graph
    assert "[vx1][v2]xfade=transition=fade:duration=0.400:offset=4.200[vseq]" in graph
    assert "acrossfade=d=0.400" in graph and (v, a) == ("vseq", "aseq")
    # the peak maps through the same layout (shot 2 runs at 2x from offset 2.6); gaps map to nothing
    assert render.source_to_output(10, layout) == pytest.approx(3.6) and render.source_to_output(16, layout) == pytest.approx(8.2)
    assert render.source_to_output(6, layout) is None
    s.music, s.peak_s = "bed.mp3", 10
    p = render.music_plan(s, 7.0)
    assert p["aligned"] and (p["seek_s"], p["delay_ms"], p["drop_at_output_s"]) == (3.4, 0, 3.6)
    s.peak_s = 6   # in the gap between shot 1 and shot 2
    p = render.music_plan(s, 7.0)
    assert p["aligned"] is False and p["reason"] == "the peak falls outside every shot"


def test_sequence_cut_uses_concat_and_short_shots_clamp_transition():
    s = render.RenderSettings(segments=[{"start": 0, "end": 1}, {"start": 5, "end": 9}], transition={"type": "cut"})
    layout, total, bounds = render.sequence_layout(s.segments, s.transition)
    assert bounds == [{"type": "cut", "kind": None, "d": 0.0}] and total == 5.0
    _, graph, _, _ = render.sequence_graph(s, layout, bounds, 30.0, 1080, 1920, "none")
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vseq][aseq]" in graph
    _, _, b2 = render.sequence_layout(s.segments, {"type": "fade", "duration": 2.0})
    assert b2[0]["d"] == 0.5  # half of the 1 s shot


def test_sequence_per_shot_transitions_and_shake():
    """Each shot can carry the transition INTO the next shot (+ its length);
    unset shots use the montage default. Cuts and xfades mix in one chain."""
    segs = [{"start": 0, "end": 3},                                   # → default fade 0.4
            {"start": 5, "end": 8, "transition": {"type": "cut"}},    # → hard cut
            {"start": 10, "end": 12, "transition": {"type": "wipeleft", "duration": 1.5},  # clamped to 1.0 (half of 2 s)
             "shake_markers": [{"at": 0.2, "duration": 0.4, "intensity": 50}]},
            {"start": 14, "end": 18}]
    s = render.RenderSettings(segments=segs, transition={"type": "fade", "duration": 0.4}, style="crop",
                              shake_markers=[{"at": 1, "duration": 0.3, "intensity": 100}])
    s.validate()
    layout, total, bounds = render.sequence_layout(s.segments, s.transition)
    assert [(b["type"], b["d"]) for b in bounds] == [("fade", 0.4), ("cut", 0.0), ("wipeleft", 1.0)]
    assert [round(L["offset"], 2) for L in layout] == [0.0, 2.6, 5.6, 6.6] and round(total, 2) == 10.6
    _, graph, _, _ = render.sequence_graph(s, layout, bounds, 30.0, 1080, 1920, "none")
    assert "[v0][v1]xfade=transition=fade:duration=0.400:offset=2.600[vx1]" in graph
    assert "[vx1][ax1][v2][a2]concat=n=2:v=1:a=1[vx2][ax2]" in graph
    assert "[vx2][v3]xfade=transition=wipeleft:duration=1.000:offset=6.600[vseq]" in graph
    assert "setsar=1,settb=AVTB[v2]" in graph and "crop=w=1080:h=1920:x='" in graph and "between(t,0.200,0.600)" in graph
    assert render.output_name("X", s, False) == "X_9x16_seq4_0s-18s_mix_crop_shake1.mp4"
    # shake filter: amplitude scales with the strongest marker, weaker ones are relative to it
    f = render._shake_filter(1080, 1920, 30.0, [{"at": 0, "duration": 0.5, "intensity": 100}, {"at": 2, "duration": 0.5, "intensity": 25}])
    assert f.startswith("scale=1208:2152,crop=w=1080:h=1920:x='64+64*(") and "*0.250*(0.6*sin" in f and f.endswith(",setsar=1")
    with pytest.raises(ValueError, match="Segment 1: unknown transition"):
        render.RenderSettings(segments=[{"start": 0, "end": 2, "transition": {"type": "morph"}}, {"start": 3, "end": 5}]).validate()
    with pytest.raises(ValueError, match="transition length"):
        render.RenderSettings(segments=[{"start": 0, "end": 2, "transition": {"type": "fade", "duration": 5}}, {"start": 3, "end": 5}]).validate()
    p = validate_payload("render", {"segments": [{"start": 0, "end": 3, "transition": {"type": "fadewhite"}, "shake_markers": [{"at": 0}]}, {"start": 4, "end": 6}],
                                    "shake_markers": [{"at": 1, "intensity": 70}]})
    assert p["segments"][0]["transition"] == {"type": "fadewhite", "duration": 0.35} and p["segments"][1]["transition"] is None
    assert p["segments"][0]["shake_markers"][0] == {"at": 0.0, "duration": 0.4, "intensity": 50} and p["shake_markers"][0]["intensity"] == 70
    with pytest.raises(ValueError):
        validate_payload("render", {"start": 0, "end": 3, "shake_markers": [{"at": 0, "intensity": 0}]})


def test_playback_reverse_and_bounce():
    """bounce = forward then a rewind leg at reverse_speed; reverse = rewind only."""
    assert render.playback_len(4, 1, "forward", 2) == 4 and render.playback_len(4, 1, "bounce", 2) == 6 and render.playback_len(4, 2, "reverse", 2) == 1
    segs = [{"start": 0, "end": 4, "playback": "bounce", "reverse_speed": 2}, {"start": 10, "end": 12, "playback": "reverse"}, {"start": 14, "end": 16}]
    s = render.RenderSettings(segments=segs, transition={"type": "cut"}, style="crop")
    s.validate()
    layout, total, bounds = render.sequence_layout(s.segments, s.transition)
    assert [L["len"] for L in layout] == [6.0, 2.0, 2.0] and total == 10.0
    _, graph, _, _ = render.sequence_graph(s, layout, bounds, 30.0, 1080, 1920, "none")
    assert "[p0f];[p0f]split[p0a][p0b];[p0b]reverse,setpts=(PTS-STARTPTS)/2.0000,fps=30.0000[p0r];[p0a][p0r]concat=n=2:v=1:a=0,format=yuv420p" in graph
    assert "[q0]asplit[q0a][q0b];[q0b]areverse,atempo=2.0000[q0r];[q0a][q0r]concat=n=2:v=0:a=1[r0]" in graph
    assert ",reverse,setpts=(PTS-STARTPTS)/1.0000,fps=30.0000,format=yuv420p" in graph and "[1:a]asetpts=PTS-STARTPTS[q1];[q1]areverse[r1]" in graph
    assert render.output_name("X", s, False) == "X_9x16_seq3_0s-16s_cut_crop_bounce.mp4"
    with pytest.raises(ValueError, match="10 seconds or less"):
        render.RenderSettings(segments=[{"start": 0, "end": 12, "playback": "bounce"}]).validate()
    with pytest.raises(ValueError, match="Captions can't"):
        render.RenderSettings(start=0, end=3, playback="reverse", captions=True).validate()
    one = render.RenderSettings(start=0, end=3, playback="bounce", reverse_speed=3)
    one.validate()
    assert render.output_name("X", one, False) == "X_9x16_0s-3s_blur_bounce.mp4"
    p = validate_payload("render", {"start": 0, "end": 3, "playback": "bounce"})
    assert p["playback"] == "bounce" and p["reverse_speed"] == 1.0
    with pytest.raises(ValueError):
        validate_payload("render", {"segments": [{"start": 0, "end": 3, "playback": "loop"}]})


def test_effects_filter_and_payload():
    fx = {"vignette": 50, "grain": 100, "glow": 40, "aberration": 25, "halation": 60, "sharpen": 50, "vhs": True, "letterbox": "cinema"}
    f = render.effects_filter(fx, 1080, 1920)
    assert f.startswith(",rgbashift=rh=4:bh=-4,format=gbrp,split[fxg0][fxg1];[fxg1]colorlevels=rimin=0.55")
    assert "blend=all_mode=screen:all_opacity=0.550" in f and "colorchannelmixer=rr=1:gg=0.35:bb=0.2[fxhb]" in f
    assert ",noise=alls=50:allf=t+u," in f and "drawgrid=w=iw:h=4:t=1:c=black@0.28" in f
    assert "unsharp=5:5:1.00:5:5:0" in f and "vignette=angle=0.525" in f
    assert f.count(",format=yuv420p") == 2      # glow and halation blend in RGB, then go back
    strength = [float(render.effects_filter({"vignette": v}, 1080, 1920).split("angle=")[1]) for v in (1, 50, 100)]
    assert strength == sorted(strength) and strength[0] < 0.2      # more slider = darker corners (a bigger lens angle)
    assert f.endswith("drawbox=x=0:y=0:w=iw:h=230:color=black:t=fill,drawbox=x=0:y=ih-230:w=iw:h=230:color=black:t=fill")
    assert render.effects_filter({}, 1080, 1920) == "" and render.effects_filter({"letterbox": "none", "grain": 0}, 1080, 1920) == ""
    assert not render.effects_active(None) and render.effects_active({"vhs": True})
    s = render.RenderSettings(start=0, end=3, effects={"grain": 30, "letterbox": "thin"})
    s.validate()
    assert render.output_name("X", s, False) == "X_9x16_0s-3s_blur_fx-grai-lett.mp4"
    with pytest.raises(ValueError, match="Letterbox"):
        render.RenderSettings(start=0, end=3, effects={"letterbox": "huge"}).validate()
    p = validate_payload("render", {"start": 0, "end": 3, "effects": {"glow": 20}})
    assert p["effects"]["glow"] == 20 and p["effects"]["vhs"] is False and p["effects"]["letterbox"] == "none"
    with pytest.raises(ValueError):
        validate_payload("render", {"start": 0, "end": 3, "effects": {"sparkle": 1}})
    assert validate_recipe({"effects": {"vignette": 40}})["effects"]["vignette"] == 40


def test_fx_overlay_chain_and_payload(tmp_path):
    flare = tmp_path / "flare.mp4"; flare.write_bytes(b"x")
    frag, out, inputs = render._fx_chain(1080, 1920, 30.0, [(flare, 1.5, 70, "screen", True, 1.0), (flare, 0, 100, "weird", False, 2.0)], "vpre", 1)
    assert inputs == ["-i", str(flare), "-i", str(flare)] and out == "vfxout"
    assert frag.startswith("[vpre]format=gbrp[fxbase];[1:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,hflip,setpts=(PTS-STARTPTS)/1.0000,fps=30.0000,format=gbrp,tpad=start_duration=1.500")
    assert "[fxbase][fx0]blend=all_mode=screen:all_opacity=0.700:shortest=1[vfx0]" in frag and frag.endswith("[vfx1]format=yuv420p[vfxout]")
    assert "[2:v]scale" in frag and "setpts=(PTS-STARTPTS)/2.0000" in frag and "[vfx0][fx1]blend=all_mode=screen:all_opacity=1.000:shortest=1[vfx1]" in frag
    # overlays go before the watermark, and the graph still ends in [v]
    s = render.RenderSettings(start=0, end=3, style="crop", fx=[{"file": "flare.mp4"}], watermark={"file": "w.png"})
    inputs = ["-i", "src"]
    logo = tmp_path / "w.png"; logo.write_bytes(b"x")
    g, n = render._finish_video("[0:v]crop=1:1", inputs, 1, 1080, 1920, 30.0, s, logo, [(flare, 0, 80, "screen", False, 1.0)])
    assert g.startswith("[0:v]crop=1:1[vpre];[vpre]format=gbrp[fxbase];[1:v]scale") and "[vfxout][wm]overlay=" in g and g.endswith("[v]") and n == 3
    g2, _ = render._finish_video("[0:v]crop=1:1", ["-i", "src"], 1, 1080, 1920, 30.0, s, None, [(flare, 0, 80, "screen", False, 1.0)])
    assert g2.endswith(";[vfxout]null[v]")
    g3, _ = render._finish_video("[0:v]crop=1:1", ["-i", "src"], 1, 1080, 1920, 30.0, render.RenderSettings(start=0, end=3), None, [])
    assert g3 == "[0:v]crop=1:1[v]"
    assert render.output_name("X", s, False).endswith("_wm_ovl1.mp4")
    p = validate_payload("render", {"start": 0, "end": 3, "fx": [{"file": "flare.mp4", "at": 2, "blend": "addition"}]})
    assert p["fx"][0] == {"file": "flare.mp4", "at": 2.0, "opacity": 80, "blend": "addition", "flip": False, "speed": 1.0}
    with pytest.raises(ValueError):
        validate_payload("render", {"start": 0, "end": 3, "fx": [{"file": "f.mp4", "blend": "multiply"}]})


def test_dialogue_lines_and_tag_shots(tmp_path):
    from studio.core import dialogue
    tr = {"duration": 30.0, "segments": [
        {"start": 1, "end": 3, "text": "", "words": [{"w": "hi", "s": 1.0, "e": 1.3}, {"w": "there", "s": 1.5, "e": 1.9}]},
        {"start": 4, "end": 6, "text": "", "words": [{"w": "go", "s": 4.0, "e": 4.2}, {"w": "now", "s": 4.3, "e": 4.9}]},
        {"start": 10, "end": 11, "text": "", "words": [{"w": "x", "s": 10.0, "e": 10.1}]}]}
    d = dialogue.from_transcript(tr, gap=0.8, min_len=0.6)
    assert [(l["start"], l["end"], l["text"]) for l in d["lines"]] == [(1.0, 1.9, "hi there"), (4.0, 4.9, "go now")]
    assert dialogue.from_transcript(tr, gap=3.0)["lines"][0]["text"] == "hi there go now"
    sil = dialogue.from_silences([(2.0, 4.0), (9.0, 10.0)], 12.0)
    assert [(l["start"], l["end"]) for l in sil["lines"]] == [(0.0, 2.0), (4.0, 9.0), (10.0, 12.0)] and sil["source"] == "silence"
    assert dialogue.overlap(0, 5, d["lines"]) == pytest.approx(1.8)
    # scene intervals: slivers dropped, shortest neighbours merged down to the cap
    assert gemini.scene_intervals([1, 1.2, 5, 9], 12, cap=3) == [(0.0, 5.0), (5.0, 9.0), (9.0, 12.0)]
    assert gemini.scene_intervals([], 8) == [(0.0, 8.0)]
    # tag_shots: one Gemini call per batch of frames; labels mapped back by index, dialogue overlap measured locally
    fake = {"shots": [{"index": 0, "kind": "closeup", "closeup": True, "subject": "hero face", "energy": 2},
                      {"index": 1, "kind": "GAMEPLAY", "closeup": False, "subject": "fight", "energy": 5},
                      {"index": 7, "kind": "menu", "closeup": False, "subject": "stray", "energy": 1}]}
    with mock.patch.object(gemini, "generate", return_value=fake) as gen, \
         mock.patch.object(gemini, "_extract_keyframes", side_effect=lambda src, times, d, t: [(x, "AAAA") for x in times]), \
         mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}):
        out = gemini.tag_shots(Path("x.mkv"), "T", 12.0, {"scenes": [4.0, 8.0]}, d["lines"], Tools("ffmpeg"), lambda: False)
    assert gen.call_count == 1
    assert [(s["kind"], s["closeup"], s["dialogue"]) for s in out["shots"]] == [("closeup", True, True), ("gameplay", False, True), ("other", False, False)]
    assert out["shots"][0]["speech"] == pytest.approx(0.9) and out["shots"][1]["energy"] == 5
    assert validate_payload("dialogue", {}) == {"gap": 0.8, "min_len": 0.6} and validate_payload("tags", None) == {}


def test_sequence_validation_and_naming():
    with pytest.raises(ValueError, match="Segment 2"):
        render.RenderSettings(segments=[{"start": 0, "end": 2}, {"start": 5, "end": 4}]).validate()
    with pytest.raises(ValueError, match="transition"):
        render.RenderSettings(segments=[{"start": 0, "end": 2}], transition={"type": "morph"}).validate()
    with pytest.raises(ValueError):
        render.RenderSettings().validate()
    s = render.RenderSettings(segments=[{"start": 3, "end": 5}, {"start": 9, "end": 12}], transition={"type": "wipeleft"})
    assert render.output_name("X", s, False) == "X_9x16_seq2_3s-12s_wipeleft_blur.mp4"
    assert s.range_start == 3 and s.range_end == 12
    p = validate_payload("render", {"segments": [{"start": 0, "end": 3}], "transition": {"type": "zoomin"}})
    assert p["start"] is None and p["segments"][0]["speed"] == 1.0
    with pytest.raises(ValueError, match="start and end"):
        validate_payload("render", {"style": "crop"})


def test_remap_transcript_and_manual_captions():
    layout, _, _ = render.sequence_layout([{"start": 0, "end": 5}, {"start": 10, "end": 14, "speed": 2}], {"type": "cut"})
    tr = {"segments": [{"start": 0, "end": 20, "text": "", "words": [
        {"w": "a", "s": 1.0, "e": 1.5}, {"w": "gap", "s": 7.0, "e": 7.5}, {"w": "b", "s": 12.0, "e": 13.0}]}]}
    out = render.remap_transcript(tr, layout)
    assert [w["w"] for w in out["segments"][0]["words"]] == ["a", "b"]
    assert out["segments"][0]["words"][1] == {"w": "b", "s": 6.0, "e": 6.5}
    man = render.remap_manual({"speed": 2, "items": [{"text": "x", "start": 11, "duration": 2}, {"text": "y", "start": 8, "duration": 1}]}, layout)
    assert man["items"] == [{"text": "x", "start": 5.5, "duration": 1.0}]


def test_gemini_retries_then_falls_through_models(monkeypatch):
    import io
    import urllib.error
    calls: list[str] = []
    notes: list[str] = []

    def fake_urlopen(req, timeout=0):
        model = req.full_url.split("/models/")[1].split(":")[0]
        calls.append(model)
        if model == "gemini-2.5-flash":
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b'{"error":{"message":"high demand"}}'))
        if model == "gemini-2.5-flash-lite":
            raise urllib.error.HTTPError(req.full_url, 404, "nope", {}, io.BytesIO(b'{"error":{"message":"not found"}}'))
        body = json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"ok": 1})}]}}]}).encode()
        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return R(body)

    monkeypatch.setattr(gemini.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    monkeypatch.setattr(gemini, "RETRY_DELAYS", (0, 0))
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    out = gemini.generate([{"text": "hi"}], schema={"type": "OBJECT"}, on_retry=notes.append)
    assert out == {"ok": 1} and gemini.last_used_model == "gemini-2.0-flash"
    assert calls == ["gemini-2.5-flash"] * 3 + ["gemini-2.5-flash-lite", "gemini-2.0-flash"]
    assert any("busy (503)" in n for n in notes) and any("trying the next model" in n for n in notes)


def test_gemini_model_chain_env(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "gemini-2.5-pro, gemini-2.5-flash")
    assert gemini.model_chain() == ["gemini-2.5-pro", "gemini-2.5-flash"]
    monkeypatch.delenv("GEMINI_MODELS")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.0-flash")
    assert gemini.model_chain()[0] == "gemini-2.0-flash" and "gemini-2.5-flash" in gemini.model_chain()


def test_whisper_falls_back_to_the_cpu_when_the_gpu_fails(monkeypatch):
    from studio.core import transcribe as T
    tried = []

    def fake(path, cfg, report, should_cancel, duration):
        tried.append((cfg.device, cfg.compute_type))
        if cfg.device == "cuda":
            raise RuntimeError("CUDA out of memory")
        return {"device": cfg.device}

    monkeypatch.setattr(T, "_transcribe", fake)
    monkeypatch.setattr(T, "load_cuda_libraries", lambda: True)
    notes = []
    out = T.transcribe_file("a.wav", T.WhisperConfig(device="cuda", compute_type="float16"), lambda p, n: notes.append(n), lambda: False)
    assert out["device"] == "cpu" and tried == [("cuda", "float16"), ("cpu", "int8")] and "graphics card" in notes[0]


def test_whisper_device_is_picked_automatically(monkeypatch):
    from studio import config
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.setattr(config, "pick_encoder", lambda *_: "libx264")
    for k in ("WHISPER_DEVICE", "WHISPER_COMPUTE", "WHISPER_MODEL"):
        monkeypatch.delenv(k, raising=False)
    for gpu, want in ((True, ("cuda", "float16", "large-v3-turbo")), (False, ("cpu", "int8", "small"))):
        monkeypatch.setattr(config, "whisper_gpu", lambda gpu=gpu: gpu)
        w = config.load_settings().whisper
        assert (w.device, w.compute_type, w.model) == want
    monkeypatch.setenv("WHISPER_DEVICE", "cpu")
    monkeypatch.setattr(config, "whisper_gpu", lambda: True)
    assert config.load_settings().whisper.device == "cpu"


def test_codecs_and_gpu_decoding():
    from studio.core import encoders as E
    assert "h264_nvenc" in E.video_args("h264_nvenc")
    assert "hevc_nvenc" in E.video_args("h264_nvenc", codec="hevc") and "hvc1" in E.video_args("h264_nvenc", codec="hevc")
    assert "av1_nvenc" in E.video_args("h264_nvenc", codec="av1")
    assert "libsvtav1" in E.video_args("h264_videotoolbox", codec="av1") and "libx265" in E.video_args("libx264", codec="hevc")
    assert E.decode_args("h264_nvenc") == ["-hwaccel", "cuda"] and E.decode_args("libx264") == []
    with pytest.raises(ValueError):
        E.video_args("libx264", codec="vp9")

"""Scene styles (Emotional): choosing the passage, its cuts, the captions and the plan."""

from __future__ import annotations

from pathlib import Path

import pytest

from studio.core import scene_edit as C
from studio.core import style_edit as S
from studio.schemas import validate_payload
from studio.tests.test_app import client  # noqa: F401
from studio.tests.test_style_edit import _analysis, _grid

LINES = [{"start": 10, "end": 14, "text": "open the gate quickly now"}, {"start": 40, "end": 44, "text": "I lost my son"},
         {"start": 45, "end": 50, "text": "please forgive me I love you"}, {"start": 90, "end": 93, "text": "fire at will"}]


def _words(text, start=40.0, step=0.4):
    return [{"w": w, "s": round(start + i * step, 2), "e": round(start + i * step + 0.3, 2)} for i, w in enumerate(text.split())]


def _plan(analysis=None, closing="it's over", **kw):
    a = analysis or _analysis()
    scene = C.choose_scene(LINES, 20, duration=a["duration"], closing=bool(closing))
    return C.build_plan(a, _grid(), "emotional", scene, C.segments(a, scene["start"], scene["end"]), words=_words("I lost my son"),
                        src_fps=60, cut_text=closing, **kw), scene


def test_scene_is_the_emotional_passage_or_the_line_you_pick():
    s = C.choose_scene(LINES, 20)
    assert s["start"] == 39.7 and s["said_end"] == 50
    assert C.choose_scene(LINES, 20, start=90)["said_end"] == 93
    assert C.choose_scene([{"start": 0, "end": 300, "text": "x"}], 20)["end"] <= 20.5      # one endless line is cut to length
    with pytest.raises(RuntimeError, match="no speech"):
        C.choose_scene([], 20)
    with pytest.raises(RuntimeError, match="earlier"):
        C.choose_scene(LINES, 20, start=95)


def test_plan_keeps_voice_and_picture_together_and_lands_on_the_beat():
    plan, scene = _plan()
    at = 0
    for sh in plan["shots"]:
        if sh["part"] == "scene":
            assert sh["start"] == pytest.approx(scene["start"] + at / 60, abs=0.001) and sh["speed"] == 1.0
        at += sh["frames"]
    calm = [s for s in plan["shots"] if s["part"] == "calm"]
    assert [s["slot"] for s in calm] == ["1", "2", "3", "4", "5"]
    assert plan["hook_s"] == pytest.approx(scene["end"] - scene["start"], abs=0.02)
    assert all(s["start"] >= scene["end"] or s["start"] < scene["start"] for s in calm)
    assert plan["total_s"] == pytest.approx((at + plan["tail_frames"]) / 60, abs=0.01)


def test_black_stretches_get_another_shot_and_can_be_swapped():
    a = _analysis()
    for r in a["shots"][7]["rows"]:       # 42-48 s
        r[0], r[5] = 2, 1.0
    plan, _ = _plan(a)
    cover = next(s for s in plan["shots"] if s["slot"] == "cover1")
    assert cover["part"] == "calm" and not 42 <= cover["start"] < 48
    swapped, _ = _plan(a, picks={"cover1": 97.0})
    assert next(s for s in swapped["shots"] if s["slot"] == "cover1")["start"] == pytest.approx(97.0, abs=0.01)


def test_captions_break_at_pauses_and_never_end_on_a_lead_in():
    words = [*_words("then I failed them there was a vision", 0), *_words("I saw him die", 4.5)]
    lines = [" ".join(w["w"] for w in c["words"]) for c in C.caption_lines(words, 0, 10)]
    assert " ".join(lines) == "THEN I FAILED THEM THERE WAS A VISION I SAW HIM DIE"
    assert lines[-1] == "I SAW HIM DIE" and not any(ln.split()[-1] in ("I", "THERE", "A") for ln in lines)


def test_text_file_has_title_bar_closing_words_and_filters_build(tmp_path: Path):
    plan, _ = _plan(text="POV: you {lost}", end_text="more soon", look="faded")
    S.write_text_ass(plan, tmp_path / "t.ass", 1080, 1920, "@me")
    ass = (tmp_path / "t.ass").read_text(encoding="utf-8")
    assert ass.count("\\p1}m 0 0") == 3 and "&H2814D2&}POV:" in ass and "{lost}" not in ass
    assert ass.count("\\fsp") == 2 * len("IT'S OVER")
    assert S._duck([[0.0, 1.0]]).startswith("volume='0.3+0.70*min(1,clip(") and S._duck([]) == ""
    for sh in plan["shots"]:
        assert "curves=master" in S.shot_filter(sh, 1080, 1244, 60)


def test_payload():
    p = validate_payload("style_edit", {"style": "emotional", "music": "a.mp3", "look": "faded", "cut_text": "it's over", "picks": {"cover2": 3}})
    assert p["scene_s"] == 30
    with pytest.raises(ValueError, match="closing words"):
        validate_payload("style_edit", {"style": "emotional", "music": "a.mp3", "cut_text": "a\nb\nc"})


def test_without_speech_the_job_says_what_to_do(client, monkeypatch):  # noqa: F811
    from studio.jobs import style_edit as job
    monkeypatch.setattr(job, "_analysis", lambda *a: pytest.fail("must stop before the slow part"))

    class Ctx:
        payload = {"style": "emotional", "seed": 0, "picks": {}, "dialogue_start": None, "scene_s": 30}
        asset_json = staticmethod(lambda video, kind: None)

        class tools:
            probe_fps = staticmethod(lambda src: 60.0)
    with pytest.raises(ValueError, match="Run Prepare"):
        job.make_plan(Ctx(), {}, None, (0, 0), None)


def _flashy(**kw):
    a = _analysis()
    scene = C.choose_scene(LINES, 20, duration=a["duration"], hold=S.STYLES["flashy"]["scene_hold_s"])
    return C.build_plan(a, _grid(), "flashy", scene, C.segments(a, scene["start"], scene["end"]), words=_words("I lost my son", 48.0),
                        src_fps=60, look="steel", **kw), scene


def test_flashy_scene_ends_on_the_drop_then_fifteen_fast_shots(tmp_path: Path):
    plan, scene = _flashy(end_text="@me", cut_text="NO\nMERCY", picks={"9": 97.0})
    fast = [s for s in plan["shots"] if s["part"] == "clean"]
    assert [s["slot"] for s in fast] == [str(i) for i in range(1, 16)] and all(s["speed"] == 1.0 for s in fast)
    assert fast[8]["start"] == pytest.approx(97.0, abs=0.01)
    assert max(fast[7]["frames"], fast[8]["frames"]) < 0.7 * min(s["frames"] for i, s in enumerate(fast) if i not in (7, 8))
    assert scene["end"] - scene["said_end"] < 0.2
    assert plan["shatter"]["text"] == "I LOST MY SON" and plan["shatter"]["at"] == pytest.approx(plan["hook_s"], abs=0.02)
    texts = [" ".join(w["w"] for w in c["words"]) for c in plan["captions"]]
    assert "NO" in texts and "MERCY" in texts and texts[-1] == "@me"
    S.write_text_ass(plan, tmp_path / "t.ass", 1080, 1080, "@me")
    assert (tmp_path / "t.ass").read_text(encoding="utf-8").count("\\move(") == len("ILOSTMYSON")
    graphs = [S.shot_filter(s, 1080, 1080, 60) for s in fast]
    assert any("hstack=3" in g for g in graphs) and any("rotate=" in g for g in graphs)


def test_flashy_also_opens_with_typed_text():
    plan = S.build_plan(_analysis(), _grid(), "flashy", text="they said no\nhe said *more*", src_fps=60, look="steel", end_text="@me")
    assert plan["dialogue"] is None and plan["shatter"]["text"].upper() == "HE SAID MORE"
    assert len([s for s in plan["shots"] if s["part"] == "clean"]) == 15
    assert validate_payload("style_edit", {"style": "flashy", "music": "a.mp3", "look": "steel", "opening": "text", "picks": {"15": 3}})["opening"] == "text"


def test_text_behind_the_character_is_split_from_the_rest(tmp_path: Path):
    plan, _ = _flashy(end_text="@me", cut_text="NO\nMERCY")
    assert [a for a, _ in S.behind_spans(plan)][0] == pytest.approx(plan["hook_s"], abs=0.02)
    for layer, has in (("behind", {"NO": True, "@me": False}), ("front", {"NO": False, "@me": True}), ("all", {"NO": True, "@me": True})):
        S.write_text_ass(plan, tmp_path / "t.ass", 1080, 1080, "@me", layer)
        events = [ln for ln in (tmp_path / "t.ass").read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue")]
        assert all(any(ln.endswith("}" + text) for ln in events) == want for text, want in has.items()), layer
    emotional, _ = _plan()
    assert S.behind_spans(emotional) == [(emotional["closing"]["start"], emotional["closing"]["end"])]


def test_masks_are_made_once_per_shot_and_half_grey_takes_the_clearest_face(tmp_path: Path, monkeypatch):
    plan, _ = _flashy(cut_text="NO\nMERCY")
    for i, s in enumerate(plan["shots"]):
        s["face"] = 0.5 if s["slot"] == "4" else 0.1
    parts = [tmp_path / f"{i}.mp4" for i in range(len(plan["shots"]))]
    parts[-1] = parts[-2]                       # the same shot twice
    seen, runs = [], []
    monkeypatch.setattr(S.cutout, "make_masks", lambda shots, *a: seen.extend(shots))

    class T:
        ffmpeg = "ffmpeg"
        run_progress = staticmethod(lambda cmd, *a, **k: runs.append(cmd))
    out, masks = S._cut_out(plan, parts, 1080, 1080, True, True, tmp_path / "m", tmp_path, T(), "libx264", lambda *_: None, lambda: False)
    clear = next(i for i, s in enumerate(plan["shots"]) if s["slot"] == "4")
    assert len(masks) == 15 and masks[len(parts) - 1] == masks[len(parts) - 2]
    assert len([s for s in seen if not s["half"]]) == 14 and [s["src"] for s in seen if s["half"]] == [parts[clear]]
    assert out[clear].name == "half-grey.mp4" and len(runs) == 1 and out[0] == parts[0]

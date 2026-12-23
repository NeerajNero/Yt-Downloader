"""Your own moments as the story of a style edit, and the DaVinci Resolve timeline."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest

from studio.core import resolve as R
from studio.core import scene_edit as C
from studio.core import style_edit as S
from studio.schemas import validate_payload
from studio.tests.test_scene_edit import _words
from studio.tests.test_style_edit import _analysis, _grid

MOMENTS = [{"start": 60.0, "end": 63.0}, {"start": 40.0, "end": 42.0}, {"start": 13.0, "end": 14.5}]     # not in source order
WORDS = [*_words("I lost my son", 40.0), *_words("please forgive me now", 60.2)]


def _own(style, hold=None, closing=False, **kw):
    a = _analysis()
    story = C.own_story(MOMENTS, WORDS, closing=closing, hold=hold, duration=a["duration"])
    segs = C.own_segments(a, story)
    if S.STYLES[style].get("scene"):
        return C.build_plan(a, _grid(), style, story, segs, words=WORDS, src_fps=60, **kw)
    laid = C.lay_out(story, segs, WORDS, 60.0)
    laid.update(shots=C.scene_shots(segs, laid, "dark"), pieces=story["pieces"], title=C.title_bar(kw.pop("text", None), laid["frames"] / 60))
    return S.build_plan(a, _grid(), style, story=laid, src_fps=60, **kw)


@pytest.mark.parametrize("style", list(S.STYLES))
def test_moments_play_in_your_order_with_their_own_words(style):
    plan = _own(style, text="POV: *you*")
    scene = [s for s in plan["shots"] if s["part"] == "scene"]
    assert sum(s["frames"] for s in scene) == round(6.5 * 60) and plan["hook_s"] == 6.5
    assert scene[0]["start"] == 60 and any(abs(s["start"] - 40) < 0.01 for s in scene) and scene[-1]["start"] == pytest.approx(13)
    assert [s["start"] for s in plan["shots"][:len(scene)]] == [s["start"] for s in scene]
    said = [(w["w"], w["s"]) for c in plan["captions"] if c["start"] < 6.5 for w in c["words"]]
    assert [w for w, _ in said][:8] == "PLEASE FORGIVE ME NOW I LOST MY SON".split()
    assert dict(said)["SON"] == pytest.approx(3 + 1.2, abs=0.02)      # 1.2 s into the second moment, which starts at 3 s
    assert [p["length"] for p in plan["dialogue"]["pieces"]] == [3.0, 2.0, 1.5] and plan["title"]
    others = [s for s in plan["shots"] if s["part"] != "scene"]
    assert others and not any(m["start"] <= s["start"] < m["end"] for s in others for m in MOMENTS)
    inputs, chain = S._voice(plan, Path("a.mp4"), 3)
    assert inputs.count("-i") == 3 and "[5:a:0]" in chain and "concat=n=3" in chain


def test_last_moment_ends_on_the_drop_or_leaves_room_for_closing_words():
    m = [{"start": 40.0, "end": 42.0}]
    assert C.own_story(m, WORDS, hold=0.12)["pieces"][0]["end"] == pytest.approx(41.62)
    assert C.own_story(m, WORDS, closing=True)["pieces"][0]["end"] == pytest.approx(41.5 + C.CLOSING_S)
    with pytest.raises(RuntimeError, match="outside"):
        C.own_story([{"start": 500.0, "end": 502.0}], [], duration=120)


def test_moment_rules():
    ok = {"music": "a.mp3", "opening": "moments", "moments": MOMENTS}
    assert validate_payload("style_edit", ok)["moments"][0]["start"] == 60
    for bad in ([], [{"start": 5, "end": 4}], [{"start": 5, "end": 6}], [{"start": i * 30, "end": i * 30 + 25} for i in range(3)]):
        with pytest.raises(ValueError):
            validate_payload("style_edit", {**ok, "moments": bad})


def _secs(v):
    return Fraction(v.rstrip("s"))


@pytest.mark.parametrize("style", ["flashy", "bare_minimum"])
def test_resolve_timeline_has_every_shot_on_its_frame(tmp_path: Path, style):
    plan = _own(style, end_text="more <soon>", cut_text="NO MERCY\nNO *FEAR*")
    shots = [{"clean": tmp_path / f"c {i}.mp4", "handle": 30, "clean_frames": s["frames"] + 60, "fx": tmp_path / f"f{i}.mp4"} for i, s in enumerate(plan["shots"])]
    sounds = [{"name": "Song", "role": "music", "path": tmp_path / "song.wav"}]
    texts = R.titles(plan, 1080, 1080, "@me & co")
    root = ET.fromstring(R.build_xml("a & b", plan, shots, sounds, texts, 1080, 1080, (2160, 2160)))
    spine = root.find(".//spine")
    at = 0
    for sh, el in zip(plan["shots"], spine):
        assert el.tag == "asset-clip" and _secs(el.get("offset")) == Fraction(at, 60) and _secs(el.get("duration")) == Fraction(sh["frames"], 60)
        fx = next(x for x in el if x.get("lane") == "1")
        assert _secs(fx.get("offset")) == _secs(el.get("start")) and fx.get("duration") == el.get("duration")
        at += sh["frames"]
    assert spine[-1].tag == "gap" and at + _secs(spine[-1].get("duration")) * 60 == round(plan["total_s"] * 60)
    ids = {a.get("id") for a in root.iter("asset")}
    assert all(c.get("ref") in ids for c in root.iter("asset-clip")) and all("%20" in a.get("src") for a in root.iter("asset") if a.get("name").startswith("c "))
    # titles sit where the app shows them, and never overlap on one track
    seen, tracks = [], {}
    for parent in spine:
        for x in parent.findall("title"):
            a = _secs(parent.get("offset")) + _secs(x.get("offset")) - _secs(parent.get("start"))
            seen.append((float(a), "".join(s.text for s in x.find("text"))))
            tracks.setdefault(x.get("lane"), []).append((a, a + _secs(x.get("duration"))))
            assert _secs(parent.get("start")) <= _secs(x.get("offset")) < _secs(parent.get("start")) + _secs(parent.get("duration"))
    assert len(seen) == len(texts) and any(t == "more <soon>" for _, t in seen)
    assert sorted(round(a, 1) for a, _ in seen) == sorted(round(t["start"], 1) for t in texts)
    for spans in tracks.values():
        spans.sort()
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))
    assert "00:00:00" in R.build_srt(texts) and "-->" in R.build_srt(texts)

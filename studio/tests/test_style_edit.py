"""Style edits: shot picking, beat cuts, hook text (pure) and the music endpoint."""

from __future__ import annotations

from pathlib import Path

import pytest

from studio.core import style_edit as S
from studio.schemas import validate_payload

from studio.tests.test_app import client  # noqa: F401


def _analysis(n=20, seconds=6.0, face_in=()):
    shots, t = [], 0.0
    for i in range(n):
        rows = [[90, 50, 8, 3, [0.3, 0.4, 0.5] if i in face_in else None, 0.0] for _ in range(int(seconds * S.AN_FPS))]
        shots.append({"start": t, "end": t + seconds, "rows": rows})
        t += seconds
    return {"version": S.SHOTS_VERSION, "duration": t, "trim": [0, 0], "shots": shots}


def _grid(bpm=90.0, drop=20.0, n=400):
    step = 60 / bpm
    beats = [round(drop % step + i * step, 4) for i in range(n)]
    return {"bpm": bpm, "beats": beats, "downbeats": beats[::4], "drop_s": drop, "drop_s_manual": None}


@pytest.mark.parametrize("bpm", [70, 95.7, 128, 172])
def test_cuts_land_on_beats_and_the_drop_ends_the_hook(bpm):
    grid = _grid(bpm)
    plan = S.build_plan(_analysis(), grid)
    at, seek = 0, plan["music"]["seek_s"] - plan["music"]["delay_s"]
    for sh in plan["shots"]:
        if sh["part"] != "hook":
            track_t = at / plan["fps"] + seek
            assert min(abs(track_t - b) for b in grid["beats"]) < 0.02      # about one frame
        at += sh["frames"]
    assert abs(plan["hook_s"] + seek - 20.0) < 0.02
    assert (at + plan["tail_frames"]) / plan["fps"] == pytest.approx(plan["total_s"], abs=0.01)
    assert 0.4 < plan["shots"][5]["frames"] / plan["fps"] < 1.0


def test_same_eight_shots_repeat_heavier():
    shots = S.build_plan(_analysis(), _grid())["shots"]
    clean, heavy = ([s for s in shots if s["part"] == p] for p in ("clean", "heavy"))
    assert len(clean) == len(heavy) == 8
    assert [s["start"] for s in clean] == [s["start"] for s in heavy]
    assert len({s["start"] for s in clean}) == 8


def test_shots_stay_inside_one_source_shot_and_faces_win():
    a = _analysis(face_in={2, 5, 9})
    shots = S.build_plan(a, _grid())["shots"]
    for s in shots:
        end = s["start"] + s["frames"] / 60 * s["speed"]
        assert any(x["start"] <= s["start"] and end <= x["end"] for x in a["shots"])
    used = {int(s["start"] // 6) for s in shots}
    assert {2, 5, 9} <= used


def test_seed_changes_the_picks_and_is_repeatable():
    a = _analysis(30)
    pick = lambda seed: [s["start"] for s in S.build_plan(a, _grid(), seed=seed)["shots"]]  # noqa: E731
    assert pick(3) == pick(3) != pick(4)


def test_early_drop_moves_to_a_later_downbeat_and_no_grid_still_works():
    plan = S.build_plan(_analysis(), _grid(drop=1.0))
    assert plan["music"]["anchored_on"] == "downbeat" and plan["music"]["delay_s"] == 0
    assert S.build_plan(_analysis(), None)["music"]["anchored_on"] == "start"


def test_short_sources_repeat_shots_and_blank_ones_explain():
    assert len(S.build_plan(_analysis(3), _grid())["shots"]) == 18
    a = _analysis(4)
    for s in a["shots"]:
        s["rows"] = [[2, 1, 0, 0, None, 1.0] for _ in s["rows"]]
    with pytest.raises(RuntimeError, match="clear shots"):
        S.build_plan(a, _grid())


def test_hook_text_words_and_colours(tmp_path: Path):
    plan = S.build_plan(_analysis(), _grid(), text="a *ring* with {my} name / that's the *bare minimum*")
    first, last = plan["captions"]
    assert [w["w"] for w in first["words"] if w["key"]] == ["ring"]
    assert [w["colour"] for w in last["words"]] == [None, None, S.PUNCH_COLOUR, S.PUNCH_COLOUR]
    times = [w["s"] for w in first["words"] + last["words"]]
    assert times == sorted(times) and times[-1] < plan["hook_s"]
    out = tmp_path / "t.ass"
    S.write_text_ass(plan, out, 1080, 1080, "@me")
    assert "{my}" not in out.read_text(encoding="utf-8")       # braces would be read as ASS tags


def test_spoken_hook_uses_the_line_and_its_word_times():
    words = [{"w": w, "s": 30 + i * 0.4, "e": 30.3 + i * 0.4} for i, w in enumerate("she gave me a chance".split())]
    plan = S.build_plan(_analysis(), _grid(), dialogue={"start": 30, "end": 32}, words=words)
    assert plan["shots"][0]["start"] == 29.75 and plan["shots"][0]["speed"] == 1.0
    assert plan["captions"][0]["words"][0]["s"] == pytest.approx(0.25)
    longer = [{"w": w, "s": 30 + i * 0.3, "e": 30.2 + i * 0.3} for i, w in enumerate("I am not leaving without her.".split())]
    plan = S.build_plan(_analysis(), _grid(), dialogue={"start": 30, "end": 32}, words=longer)
    assert [len(c["words"]) for c in plan["captions"]] == [6]      # no lonely last word


def test_one_word_at_a_time_and_text_on_the_cuts(tmp_path: Path):
    plan = S.build_plan(_analysis(), _grid(), text="this world / needs change", text_style="word",
                        cut_text="NO MERCY\nNO *FEAR*\nONLY LEON", end_text="follow for more", look="colour")
    hook = [c for c in plan["captions"] if c["end"] <= plan["hook_s"] + 0.01]
    assert [c["words"][0]["w"] for c in hook] == ["this", "world", "needs", "change"]
    assert all(a["end"] <= b["start"] + 1e-6 for a, b in zip(plan["captions"], plan["captions"][1:]))
    cuts, at = set(), 0
    for sh in plan["shots"]:
        cuts.add(round(at / plan["fps"], 4))
        at += sh["frames"]
    rows = plan["captions"][4:7]
    assert all(round(r["start"], 4) in cuts for r in rows) and rows[-1]["end"] == pytest.approx(at / plan["fps"])
    end = plan["captions"][-1]
    assert end["start"] > at / plan["fps"] and plan["tail_frames"] / plan["fps"] > 1.5
    assert "saturation=1.18" in S.shot_filter(plan["shots"][3], 1080, 1080, 60)
    S.write_text_ass(plan, tmp_path / "t.ass", 1080, 1080, "@me")
    with pytest.raises(ValueError, match="16 rows"):
        validate_payload("style_edit", {"music": "a.mp3", "cut_text": "x\n" * 17})


def test_swapping_one_shot_leaves_the_rest_alone():
    a = _analysis(30, face_in={25})
    before = S.build_plan(a, _grid())["shots"]
    after = S.build_plan(a, _grid(), picks={"3": 25 * 6 + 5.9, "hook2": 100.0})["shots"]
    changed = {s["slot"] for s, o in zip(after, before) if s["start"] != o["start"]}
    assert changed == {"3", "hook2"}
    assert [s["frames"] for s in after] == [s["frames"] for s in before]
    third = [s for s in after if s["slot"] == "3"]
    assert len(third) == 2 and third[0]["start"] == third[1]["start"]
    end = third[0]["start"] + third[0]["frames"] / 60
    assert 25 * 6 <= third[0]["start"] and end <= 26 * 6 and third[0]["cx"] == 0.3      # nudged off the cut, framed on the face
    assert [x["slot"] for x in S.slots(S.build_plan(a, _grid()))] == ["hook1", "hook2", *"12345678"]
    assert S.build_plan(a, _grid(), picks={"1": 9999})["shots"][2]["start"] < 180


def test_moments_need_an_analysed_video(client):  # noqa: F811
    from studio import context
    v = client.get("/api/videos").json()[0]
    assert client.get(f"/api/videos/{v['id']}/moments").status_code == 404
    lib = context.app.lib
    lib.put_json(lib.sidecar_rel(context.app.store.get_video(v["id"]), "shots"), _analysis(5, face_in={4}))
    got = client.get(f"/api/videos/{v['id']}/moments?length=1").json()
    assert len(got) == 5 and got[0]["face"] and 24 <= got[0]["start"] < 30


@pytest.mark.parametrize("bpm", [80.75, 95.7, 128, 161.5])
def test_like_a_taxi_rhythm_repeats_exactly_on_the_beat(bpm):
    grid = _grid(bpm)
    plan = S.build_plan(_analysis(face_in={3, 7}), grid, "like_a_taxi", text="same stench as / *raccoon city* / why?", look="cool")
    beat = [s for s in plan["shots"] if s["part"] != "hook"]
    assert len(plan["shots"]) == 15 and len(beat) == 12 and all(s["part"] == "clean" for s in beat)
    assert [s["start"] for s in beat[:6]] == [s["start"] for s in beat[6:]]
    half = 60 / bpm / 2
    at = 0
    for s in beat:
        at += s["frames"] / 60
        assert abs(at / half - round(at / half)) * half < 0.02       # a beat or a half beat
    long, short = beat[0]["frames"], beat[2]["frames"]
    assert long / short == pytest.approx(1.5, abs=0.06) and 0.4 < short / 60 < 1.1
    hook_starts = {int(s["start"] // 6) for s in plan["shots"][:3]}
    assert not hook_starts & {3, 7}             # places first, faces after the drop
    stack, alone = plan["captions"]
    assert [w["w"] for w in stack["words"]] == ["SAME", "STENCH", "AS", "RACCOON", "CITY"]
    assert stack["words"][3]["br"] and stack["words"][3]["colour"] == S.STACK_COLOUR
    assert alone["start"] == stack["end"] and alone["end"] == pytest.approx(plan["hook_s"])


def test_soft_cuts_are_found_but_steady_motion_is_not():
    assert S._soft_cuts([0, 2, 2, 12, 2, 2, 2]) == [3]
    assert S._soft_cuts([0, 11, 12, 11, 13, 12, 11, 12]) == []


def test_payload_rules():
    assert validate_payload("style_edit", {"music": "a.mp3"})["style"] == "bare_minimum"
    for bad in ({"music": ""}, {"music": "../a.mp3"}, {"music": "a.mp3", "dialogue_start": 3},
                {"music": "a.mp3", "picks": {"16": 1}}, {"music": "a.mp3", "picks": {"1": -1}},
                {"music": "a.mp3", "dialogue_start": 3, "dialogue_end": 2}):
        with pytest.raises(ValueError):
            validate_payload("style_edit", bad)


def test_downloaded_song_becomes_music(client, monkeypatch):  # noqa: F811
    from studio import context, pipeline
    app = context.app
    folder = app.lib.root / "Song"
    folder.mkdir()
    (folder / "Song.mp3").write_bytes(b"x" * 500)
    (folder / "Song.info.json").write_text('{"title": "Song"}')
    client.post("/api/library/rescan")
    song = next(v for v in client.get("/api/videos").json() if v["title"] == "Song")
    monkeypatch.setattr(pipeline, "ensure_beats", lambda names=None: [])
    for _ in range(2):       # asking twice doesn't make a second copy
        assert client.post(f"/api/music/from-video/{song['id']}").json()["name"] == "Song.mp3"
    assert client.get("/api/music").json() == ["Song.mp3"]
    movie = next(v for v in client.get("/api/videos").json() if v["title"] == "First video")
    assert client.post(f"/api/music/from-video/{movie['id']}").status_code == 400

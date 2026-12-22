"""Text ideas for style edits: cleaning what the AI returns, quotes, and the job with Gemini faked."""

from __future__ import annotations

from studio.core import gemini
from studio.core import style_edit, style_text as T
from studio.tests.test_app import client, wait_for  # noqa: F401
from studio.tests.test_style_edit import _analysis


def test_ai_text_is_cleaned_to_fit_the_screen():
    raw = {"options": [
        {"mood": "cold", "hook": ["He *never", "came\nback / {\\b1}home", "ever", "extra"], "cuts": ["NO MERCY"] * 9 + [""], "end": '"follow" #now'},
        {"mood": "x", "hook": ["", None], "cuts": [], "end": ""}, "junk"]}
    out = T.clean_options(raw, "bare_minimum")
    assert out == [{"mood": "cold", "hook": ["He never", "came back b1 home"], "cuts": ["NO MERCY"] * 6, "end": "follow now"}]
    assert T.clean_line("one two three four five six seven eight nine ten") == "one two three four five six seven eight"
    assert T.clean_line("the *bare minimum*") == "the *bare minimum*"


def test_quotes_fit_each_style():
    lines = [{"start": 3, "text": "You should not have come here"}, {"start": 9, "text": "No."}, {"start": 12, "text": "you should not have come here"}]
    assert [q["hook"] for q in T.quotes(lines, "bare_minimum")] == [["You should not", "have come here"]]
    assert [q["hook"] for q in T.quotes(lines, "like_a_taxi")] == [["You should", "not have", "come here"]]


def test_every_style_has_a_text_shape():
    assert set(T.SHAPES) == set(style_edit.STYLES)


def _prepare(client):
    from studio import context
    app = context.app
    video = app.store.get_video(client.get("/api/videos").json()[0]["id"])
    app.lib.put_json(app.lib.sidecar_rel(video, "dialogue"), {"lines": [{"start": 1, "end": 3, "text": "You should not have come here"}]})
    app.store.invalidate_assets(video["id"])
    return video["id"]


def _run(client, vid, **payload):
    r = client.post("/api/jobs", json={"type": "style_text", "video_id": vid, "payload": payload})
    assert r.status_code == 200, r.text
    return wait_for(client, r.json()["job_id"])


def test_without_a_key_only_spoken_lines(client, monkeypatch):  # noqa: F811
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    job = _run(client, _prepare(client))
    assert job["status"] == "done" and job["result"]["options"][0]["hook"] == ["You should not", "have come here"]


def test_ideas_look_at_the_shots_the_edit_uses(client, monkeypatch):  # noqa: F811
    from studio.core.ffmpeg import Tools
    from studio.jobs import style_edit as job_mod
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(job_mod, "_trim", lambda *a: (0.0, 0.0))
    monkeypatch.setattr(job_mod, "_analysis", lambda *a: _analysis(20))
    monkeypatch.setattr(Tools, "probe_fps", lambda self, src: 60.0)
    asked = {}

    def frames(src, times, tmp, tools):
        asked["times"] = times
        return [(t, "aGk=") for t in times]

    def generate(parts, schema=None, **kw):
        asked["prompt"] = parts[0]["text"]
        asked["images"] = len(parts) - 1
        return {"options": [{"mood": "cold", "hook": ["they left her", "*alone*", "wrong"], "cuts": ["NO WAY OUT"], "end": "more soon"}]}
    monkeypatch.setattr(gemini, "_extract_keyframes", frames)
    monkeypatch.setattr(gemini, "generate", generate)
    job = _run(client, _prepare(client), style="like_a_taxi", idea="revenge", picks={"2": 60.5}, handle="@me")
    assert job["status"] == "done", job
    assert job["result"]["options"][0]["hook"] == ["they left her", "*alone*", "wrong"]
    assert len(job["result"]["options"]) == 2                      # plus the spoken line
    assert asked["images"] == 9 and "exactly 3 lines" in asked["prompt"] and "revenge" in asked["prompt"]
    assert any(60.5 < t < 62 for t in asked["times"])             # the swapped shot is the one it sees

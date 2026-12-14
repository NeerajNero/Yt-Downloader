# YT Studio — plan

## Where things stand (2026-09-28)

**v1** (single-machine FastAPI + React, filesystem state) worked but had a 979-line player monolith
and no recipes/montage/AI plan. **v2** (Phases 0–3.6) rebuilt everything as a three-machine job
system: Postgres + Hasura + FastAPI brain on an always-on Ubuntu laptop, worker agents on the
Windows machines, Wake-on-LAN, a phone PWA on GraphQL subscriptions. It worked locally but the
always-on brain was the wrong trade: the laptop was slow for encodes, and a tool used a few hours
a week doesn't need a queue that survives restarts or machines that wake each other.

**v3** (this tree) keeps everything valuable from v2 — the ported and extended media code in
`studio/core` (sequence renders with transitions, recipes with watermark/SFX/punch-ins, AI edit
plan, style clone, review flow, the redesigned video page) — and throws away the infrastructure:

| v2 | v3 |
|---|---|
| Postgres + Hasura, migrations, metadata | JSON files under `<library>/.ytstudio/` + `<stem>.clips.json` sidecars |
| `assets` table | a file exists ⇒ the asset exists |
| worker agents, claim loop, heartbeats, watchdog, machines page | one in-memory queue with a heavy lane (1 ffmpeg/whisper job) and a light lane (downloads, Gemini) |
| Hasura event triggers | `studio/pipeline.py` called when a job finishes |
| Actions + `/api` split across Hasura and FastAPI | one JSON API (`studio/routes`) |
| GraphQL subscriptions, codegen | `usePoll()` every second + `invalidate()` after writes |
| Docker Compose, Caddy, tailscale serve, WoL | `run.bat` → `python -m studio`; `HOST=0.0.0.0` for the phone |
| HTTP file transfer between machines | the library is local |

The old code is at git tag `v2-multimachine` (and `v1-last` for the original app).

## Local enhancement update (2026-12-14)

**Tools → Enhance video** now processes short SDR ranges with Real-ESRGAN. The app saves both
versions for a synchronized A/B comparison and gives enhancement its own single-worker lane.

The standalone SeedVR2 7B Q4 trial completed a 30-frame 1080p upscale on the RTX 5070 Ti.
The test took about 148 seconds and peaked at 14.6 GiB of total VRAM use. Longer-clip timing and
temporal quality still need testing before integrating SeedVR2 as a queued preset.
See the [enhancement guide](docs/ENHANCEMENT.md).

## How it is used

1. `run.bat` on the gaming PC. Browser opens at `http://127.0.0.1:8765`.
2. Add a link (or upload / drop a folder into the library + Rescan). Pick *Just download*,
   *Prepare* (transcript, scenes, dialogue lines, shot tags, AI clip picks, edit plan, post kit) or
   *Auto Shorts* (also render every pick with each auto-apply recipe).
3. Open the video: **Prepare** checklist → **Clips** (AI picks, plan, your own ranges) → **Edit**,
   one step at a time: Cut → Frame (draggable crop box + zoom on the player) → Motion →
   Transitions (montage) → Look → Captions → Sound → Brand → Render (summary + recipe). Only Cut
   is required; More → "Everything on one page" restores the collapsible-groups layout. The montage
   builder takes shots from scene cuts, dialogue lines, tagged scenes (closeups / dialogue /
   gameplay / cutscenes), the clip pack, the AI plan or suggested clips; each shot has speed,
   punch, shake and its own transition + length into the next shot. **Help** (header) explains
   every feature with live demos.
4. **Review**: approve / reject / tweak / mark posted; post kit ready to paste.
5. Resolve hand-off: FCPXML timeline of the clips from **Tools**.

Manual by choice: judging clips, real editing in Resolve, posting.
Automatic: everything the pipelines do. Nothing runs while the app is closed.

## Phase 1: beat-locked structure (shipped 2026-10-20, branch `feat/phase1-beats`)

The rules are in `docs/PLAYBOOK.md`. What landed:

- **Beat grid per track** — `beats` job (librosa, decoded through ffmpeg) writes
  `.music/<name>.beats.json`: bpm, beats, downbeats (4/4 phase guess, flagged as such), a detected
  drop and a manual `drop_s_manual` that survives re-analysis. Queued on upload and by Rescan;
  "Set drop at playhead" in Sound. Silence, ambient and <4 s tracks give an empty grid.
- **Peak on the clip** (`peak_s`) — "Peak at playhead" in Clips sets it and the default range
  (peak−2 .. peak+3, snapped to beats, 8–20 s) unless the range was edited by hand.
- **Drop aligned to the peak** — renders seek or delay the bed so the drop lands on the peak
  (`music_seek_s`, `music_delay_ms`, `drop_at_output_s` in the job result; `_drop` in the file
  name), with an 80 ms fade-out. Montage: the peak is mapped through the shot layout; outside every
  shot the bed loops as before and the result says why.
- **Hook / payoff captions** — typed per clip (Gemini's hook/title only as placeholders), burned
  on frame 1 and on the peak even with captions off, sized by fit, inside the safe area; regular
  captions step aside while they show. `captions_warning` when a block needs three lines.
- **Safe area everywhere** — all caption presets clamp to it; the player shades the bands and the
  subject zone; Review can show the same bands over renders.
- **Montage snapping** — beat ticks on the timeline (downbeats stronger, the drop labelled), dragged
  cuts snap to the nearest beat (Shift bypasses), "Snap all to beats", ◉ on shots that start on a
  downbeat.
- Proxy encoder profile for the style-clone copy (no more hardcoded libx264).

Gate before Phase 2: five shorts posted through this flow; compare swipe-away at 2 s against the
previous ten. Verification steps: `docs/pr/phase1.md`.

## Phase 2: motion without Resolve (placeholder)

Three effects the renderer can do itself, so the plan's "resolve_notes" shrink:

- **trackzoom** — a punch-in that follows the subject instead of the frame centre.
- **lock** — hold the subject in the centre 60 % across a shot (crop window keyframed per frame).
- **ramp** — the playbook's speed ramp into the drop: 4–8 frames slow before `drop_s`, snap to full
  speed on it (segment-level retime curve instead of one speed per shot).

All three need a subject box over time. Idea: ask Gemini for a subject bounding box on the
keyframes it already sees (one per scene interval, `gemini.tag_shots`), interpolate between them,
and let the Frame step show the track so it can be corrected by dragging.

## Next

- **Phone outbox** — when the PC is off, the PWA keeps pasted links + notes in the browser and
  submits them when the app is reachable again (Background Sync or on open).
- **OBS watch folder** — new recordings in a configured folder become library videos automatically.
- **Laptop transcribe helper** (only if CPU whisper becomes the bottleneck): a tiny HTTP service on
  the NVIDIA laptop; the app posts the audio to it when reachable, else transcribes locally.
- **Idea engine** (was Phase 4) as buttons, not cron: YouTube Data API trending / channel RSS →
  Gemini ranking → "use this" creates a download.
- **Feedback loop** (was Phase 5): link posted Shorts to clips, fetch analytics on demand, feed
  performance into the ranking prompt.
- Cleanup job: purge sources, keep renders + sidecars, when the disk fills.

## Risks

- yt-dlp breakage is chronic — nightly channel (`pip install -U --pre yt-dlp`), keep `cookies.txt`.
- AMF quality < libx264 at equal bitrate; `ENCODER=libx264` for a final pass if it matters.
- The single `videos.json` is rewritten on every change (atomic replace). Fine at hundreds of
  videos; if it ever isn't, split per folder like clips.
- The PWA only installs over HTTPS. Over plain http on the LAN it works as a web page; for an
  installable phone app use `tailscale serve` on the PC (see docs/PHONE.md).

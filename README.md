# YT Studio

A personal Shorts pipeline for gaming footage: download or import a video, transcribe it, find the
best moments (with Gemini), and render captioned 9:16 clips — or whole montages — with saved looks.
Review the results, approve, post. One machine, one command, nothing running when you're not using it.

## Quickstart

Needs Python 3.11+, ffmpeg (Windows: `winget install Gyan.FFmpeg` — the *full* build;
macOS: `brew install ffmpeg-full`) and Node/npm once to build the web app.

```sh
./run.sh          # macOS / Linux
run.bat           # Windows
```

First run creates `venv/`, installs Python packages, builds `web/`, then opens
`http://127.0.0.1:8765`. After pulling changes to the web app, run `npm run build` from
`web/` and restart YT Studio. The launchers reuse an existing build.

Copy [`.env.example`](.env.example) to `.env` to configure the library folder, port, Whisper
model, encoder, or optional Gemini and local enhancement features.

Your library is `downloads/` (or `LIBRARY_DIR`): one folder per video with the source, its sidecars
(transcript, scenes, captions, plan, clips) and a `shorts/` folder of renders. Copy a folder from
another machine and tap **Rescan** in the Library to index it. Everything the app knows lives in
those folders plus `<library>/.ytstudio/` — no database.

## What it does

- **Add**: paste a YouTube link (best / 4K / HDR / audio) or upload a file. Choose what happens
  next: just download, *Prepare* (transcript, scene cuts, AI clip picks, AI edit plan, post kit) or
  *Auto Shorts* (prepare, then render every AI pick with each auto-apply recipe).
- **Video page**: Prepare checklist → Clips (AI picks, your ranges) → Edit → Tools.
  Edit covers one range or a montage of shots (speed, punch-ins, 23 transitions), 9:16 / 16:9 framing
  (crop or blurred pad), rotation, bar trimming, colour grades, vivid, HDR look, slow zoom, four
  caption styles (word-timed from the transcript or hand-typed), music bed with ducking, sound
  effects, loudness normalisation, watermark. Save any setup as a recipe.
- **Review**: rendered clips as cards — approve, reject, tweak and re-render, mark posted, post kit
  (title / description / hashtags) ready to paste.
- **Styles**: paste a Short you like; the app measures it and has Gemini break the edit down into a
  recipe plus DaVinci Resolve notes.
- **Tools** includes local video enhancement, scene-based shot cutting, silence removal and
  FCPXML export for Resolve.
- **Jobs** shows live progress and offers cancel and retry. Downloads, draft previews and local
  enhancement have separate queue lanes. The app clears job history on exit.

See [phone setup](docs/PHONE.md), the [roadmap](PLAN.md), and the [repository agent guide](AGENTS.md).

## Local video enhancement

For a finished DaVinci Resolve Short, import the MP4 or MOV from **Add → Upload a file from this
device**. Open **Tools → Enhance video** and choose **Post-edit polish** for gentle noise
reduction and sharpening at the original resolution. It handles 1–180 seconds of SDR video up
to 4K UHD, including 1440p and 4K portrait exports. Compare both versions at the same playback
position and download the polished clip if you prefer it.

An optional **SeedVR2 7B preview** tests AI restoration on up to two seconds of SDR video
through 1440p when the local runtime and checkpoints are installed. Start with one second.

The Real-ESRGAN presets process 1–30 seconds of SDR video up to 1080p. The app compares the AI
result with a Lanczos upscale at the same resolution. For both kinds of comparison, the app
saves the two clips under the video's `enhanced/` folder.

Install the [portable Real-ESRGAN Vulkan release](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0)
by extracting it to `work/tools/realesrgan/` with the executable and `models/` folder side by side.
If you already have the CLI installed elsewhere, set `REALESRGAN_PATH` to the executable in `.env`.
**Cinematic** combines the 2× video model with a stronger SDR look. **Detail recovery** uses the
slower 4× general-purpose model. **Fast cleanup** applies the 2× video model with a lighter look.
The output fits in a 1080p frame and carries the selected audio. The comparison uses a shared
constant frame rate based on the source.

See the [enhancement guide](docs/ENHANCEMENT.md) for a quick test and the standalone SeedVR2 7B
benchmark on an RTX 5070 Ti.

## Download quality and troubleshooting

The quality menu lists the resolutions yt-dlp detects for the exact upload. A numeric selection
sets an upper limit, so check the downloaded file's dimensions if a particular resolution
matters. Two uploads of the same trailer can offer different resolutions.

For 403 errors, sign-in prompts, or missing formats, check your installed yt-dlp version and
JavaScript runtime. See the [yt-dlp EJS setup guide](https://github.com/yt-dlp/yt-dlp/wiki/EJS).

```sh
venv/bin/pip install -U --pre yt-dlp        # Windows: venv\Scripts\pip install -U --pre yt-dlp
```

For age-restricted videos export your browser cookies (Netscape format) to `cookies.txt` in the
project folder (or set `COOKIES_FILE`).

## Data files per video

| File | What |
|---|---|
| `<title>.mkv/.mp4` + `.info.json` + `.webp` | source, yt-dlp metadata, thumbnail |
| `<title>.transcript.json` | faster-whisper segments with word timestamps |
| `<title>.scenes.json` / `.borders.json` | scene-cut times / measured black bars |
| `<title>.captions.json` | hand-typed captions |
| `<title>.suggestions.json` / `.plan.json` / `.postkit.json` | Gemini outputs |
| `<title>.clips.json` | the clip list with review status and render settings |
| `<title>_edit.mp4` / `_tight.mp4` | preview/edit copy, silences removed |
| `shorts/*.mp4` | renders (name encodes range + settings) |
| `clips/` + `clippack.json` | shredded shots |
| `<title>.enhancement.json` + `enhanced/<key>/` | latest enhancement reference and saved A/B comparisons |

Library-level: `.ytstudio/` (index, recipes, styles), `.music/`, `.overlays/`, `.refs/` (style
references), `.cache/`.

## Tests

From the project root on Windows:

```powershell
.\venv\Scripts\python.exe -m pip install pytest httpx
.\venv\Scripts\python.exe -m pytest studio/tests -q
cd web
npm.cmd ci
npm.cmd run build
```

From the project root on macOS or Linux:

```sh
venv/bin/python -m pip install pytest httpx
venv/bin/python -m pytest studio/tests -q
cd web
npm ci
npm run build
```

## Older versions

`git tag v1-last` is the original single-machine app; `v2-multimachine` is the three-machine
Postgres/Hasura job system that this version replaced.

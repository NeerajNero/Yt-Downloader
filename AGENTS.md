# YT Studio repository guide

YT Studio is a local FastAPI and React/Vite application. Start with [README.md](README.md)
for setup and [PLAN.md](PLAN.md) for current feature scope.

## Implementation

- Put media processing in `studio/core/`, job orchestration in `studio/jobs/`, and automatic
  follow-up jobs in `studio/pipeline.py`.
- Validate job payloads in `studio/schemas.py`. Update the corresponding frontend types when an
  API response changes.
- Keep persisted paths library-relative and resolve them through `studio/library.py`. Preserve
  compatibility with existing sidecars and the `.ytstudio/` index.
- Use the configured FFmpeg encoder and the existing progress and cancellation callbacks.

## Verification

- Run `python -m pytest studio/tests -q` with the project virtual environment. Run
  `npm run build` from `web/` when web code changes. Use `npm.cmd` in Windows PowerShell
  if the PowerShell npm shim is unavailable.
- Use the [YT Studio media skill](.agents/skills/yt-studio-media/SKILL.md) when diagnosing
  YouTube formats or changing the download and enhancement workflows.
- Keep credentials, cookies, media, model weights, generated builds and benchmark outputs in
  the ignored local paths. Check staged files before committing.

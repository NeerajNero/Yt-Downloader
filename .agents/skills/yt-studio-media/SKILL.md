---
name: yt-studio-media
description: Diagnose YouTube download quality or change and verify download and local enhancement workflows in the YT Studio repository.
---

# YT Studio media

## Diagnose YouTube downloads

- Reproduce with the exact video ID and the app's yt-dlp configuration. Compare the
  watch page's Quality menu with `POST /api/probe`. A successful 4K test on another
  upload confirms the machine can handle 4K but says nothing about the affected upload's streams.
- Use the job status to distinguish missing formats, download failures, merge failures
  and playback failures. Check the actual output dimensions with FFprobe when a job
  finishes below the requested resolution. Numeric choices in `format_for` cap the height.
- Keep format checks metadata-only when that answers the question. For a download
  smoke test, use a short public clip in a temporary library. Keep cookie contents and
  signed stream URLs out of logs.
- Downloads stage files before publishing them. On library rescan, storage paths
  distinguish separate copies of the same YouTube video.

## Work on local enhancement

- Read [the enhancement guide](../../../docs/ENHANCEMENT.md) for setup, preset behavior
  and the standalone SeedVR2 benchmark. The app's existing enhancement job uses
  Real-ESRGAN through its Vulkan CLI.
- Follow the job from `EnhancePayload` to `studio/jobs/enhance.py` and
  `studio/core/enhance.py`. Keep the same selected frames, output dimensions, timing
  and soundtrack for both comparison files. Apply creative grading to the enhanced
  video only. Preserve compatibility with saved comparisons and include any settings
  that affect the output in the cache identity.
- Verify a short SDR clip through the job API. Check both output files, frame count,
  dimensions, audio and synced A/B switching. Keep real GPU inference separate from
  the ordinary pytest suite. Measure runtime and peak VRAM on the same range when
  comparing models, and check playback for shimmer as well as paused-frame detail.

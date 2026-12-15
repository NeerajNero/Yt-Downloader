# Local video enhancement

## Polish a finished Short

1. Export an SDR MP4 or MOV from DaVinci Resolve at the original frame rate. Portrait
   exports can be 1440 × 2560 or 2160 × 3840.
2. In YT Studio, open **Add**, choose **Just download** to skip the automatic editing
   pipeline, and use **Upload a file from this device**.
3. Go to **Tools → Enhance video → Post-edit polish**. Try a 3–5 second range with motion,
   captions, and fine textures. Choose **Select entire video** for a full export of up to
   180 seconds.
4. Switch between **Unfiltered reference** and **Polished** as the scene plays. Both
   clips can be downloaded for a matched comparison after upload to YouTube.

Post-edit polish uses FFmpeg for mild noise reduction and sharpening. Both variants use
the same encoding settings, source dimensions and video timestamps. The app encodes
the selected soundtrack to AAC once and shares it between both files.

For an AI comparison, select **SeedVR2 7B preview** and **Select 1 second**. The preset
accepts 0.5–2 seconds of SDR video up to 1440p, with a limit of 60 frames. It creates
matched constant-frame-rate clips at the source dimensions. Run Post-edit polish and
download its result first if you want to keep both comparisons handy. The player shows
the latest successful comparison.

## Real-ESRGAN in YT Studio

1. Extract the [portable Vulkan release](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.5.0)
   under `<WORK_DIR>/tools/realesrgan/`, with the executable and `models/` next to each other.
   `WORK_DIR` defaults to `work/`. To use another location, set `REALESRGAN_PATH` to the
   executable in `.env` and restart YT Studio.
2. In **Tools → Enhance video**, choose a range of 1–30 seconds from an SDR source up to
   1080p. For a quick check, use a short 720p range with motion and fine detail.
3. Choose **Cinematic** for the 2× video model with stronger contrast and colour,
   **Detail recovery** for the slower 4× general model, or **Fast cleanup** for a lighter
   2× pass. Start with a second or two when judging Detail recovery.
4. Switch between **Standard upscale** and **AI enhanced** in the comparison player.
   Inspect the same moment while paused, then play it to check for shimmer and audio sync.

The standard reference uses Lanczos scaling. Both outputs fit inside a 1080p frame, keep
the aspect ratio and use the same encoded frame rate and selected soundtrack. The app publishes
completed files to `enhanced/<key>/` inside the source folder and records the latest result in
`<stem>.enhancement.json`.

## SeedVR2 setup and benchmarks

The SeedVR2 trial used the [standalone runner v2.5.23](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler/releases/tag/v2.5.23)
in an isolated Python environment with PyTorch 2.9.1 + CUDA 12.8, the
[7B Q4_K_M GGUF checkpoint](https://huggingface.co/AInVFX/SeedVR2_comfyUI/blob/12db851cd1defced7ad37d9ff499800669187b86/seedvr2_ema_7b-Q4_K_M.gguf),
and the [FP16 VAE checkpoint](https://huggingface.co/numz/SeedVR2_comfyUI/blob/main/ema_vae_fp16.safetensors).
Keep the runtime, checkpoints and test assets under ignored `work/seedvr2/`.
The app enables the preview when it finds the runner under `seedvr2/runner/`, the
Python environment at `seedvr2/venv/` and both checkpoints under `seedvr2/models/`
inside the configured work directory.

On December 14, 2026, the RTX 5070 Ti trial restored a one-second 1280 × 720 SDR Wildlife excerpt
to 1920 × 1080 at 30000/1001 fps. All 30 frames decoded successfully. The decoded waveform
matched the source excerpt after remuxing its AAC stream. The run took **148 seconds**, including
startup, with **14.6 GiB peak total GPU memory use**. These numbers describe one short run on
the test machine.

On December 15, a 15-frame portrait sample restored at 1440 × 2560 took **178 seconds**
and peaked at **8.8 GiB** of total GPU memory on the same PC. This was a 15 fps test
using a center crop from the Wildlife excerpt scaled up to 1440p before inference.
The preview uses its memory settings of five-frame batches, 22 swapped blocks,
512-pixel VAE tiles and one frame of overlap. Runtime depends on resolution and frame count.

For a comparable run, use the CLI on one short shot at a time. With the standalone environment
and runner installed under `work/seedvr2/`, run the CLI with the settings from the first trial below.

```powershell
$seedRoot = (Resolve-Path .\work\seedvr2).Path
$seedPython = Join-Path $seedRoot 'venv\Scripts\python.exe'
$seedRunner = (Get-ChildItem (Join-Path $seedRoot 'runner') -Filter inference_cli.py -File -Recurse |
    Select-Object -First 1).FullName
$seedArgs = @(
    '-X', 'utf8', $seedRunner, '.\work\seedvr2\trial\wildlife-input.mp4',
    '--output', '.\work\seedvr2\trial\wildlife-7b-video.mp4',
    '--model_dir', '.\work\seedvr2\models', '--dit_model', 'seedvr2_ema_7b-Q4_K_M.gguf',
    '--resolution', '1080', '--max_resolution', '1920', '--batch_size', '5',
    '--uniform_batch_size', '--temporal_overlap', '1', '--cuda_device', '0',
    '--attention_mode', 'sdpa', '--video_backend', 'ffmpeg',
    '--dit_offload_device', 'cpu', '--vae_offload_device', 'cpu',
    '--blocks_to_swap', '16', '--swap_io_components',
    '--vae_encode_tiled', '--vae_decode_tiled',
    '--vae_encode_tile_size', '768', '--vae_decode_tile_size', '768'
)
& $seedPython @seedArgs
```

Make FFmpeg available on `PATH` for the standalone CLI. Create the input excerpt before running
the example. After inference, use FFmpeg to remux the source audio and FFprobe to compare the
output frame count, frame rate and duration against the excerpt.

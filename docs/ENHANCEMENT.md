# Local video enhancement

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

## Standalone SeedVR2 7B trial

The built-in presets use Real-ESRGAN. The SeedVR2 trial used the [standalone runner v2.5.23](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler/releases/tag/v2.5.23)
in an isolated Python environment with PyTorch 2.9.1 + CUDA 12.8, the
[7B Q4_K_M GGUF checkpoint](https://huggingface.co/AInVFX/SeedVR2_comfyUI/blob/12db851cd1defced7ad37d9ff499800669187b86/seedvr2_ema_7b-Q4_K_M.gguf),
and the [FP16 VAE checkpoint](https://huggingface.co/numz/SeedVR2_comfyUI/blob/main/ema_vae_fp16.safetensors).
Keep the runtime, checkpoints and test assets under ignored `work/seedvr2/`.

On December 14, 2026, the RTX 5070 Ti trial restored a one-second 1280 × 720 SDR Wildlife excerpt
to 1920 × 1080 at 30000/1001 fps. All 30 frames decoded successfully. The decoded waveform
matched the source excerpt after remuxing its AAC stream. The run took **148 seconds**, including
startup, with **14.6 GiB peak total GPU memory use**. These numbers describe one short run on
the test machine.

For a comparable run, use the CLI on one short shot at a time. With the standalone environment
and runner installed under `work/seedvr2/`, run the CLI with the tested settings below.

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

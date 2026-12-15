"""Create or reuse an enhancement comparison without changing the source."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from studio.core import enhance, seedvr2
from studio.core.errors import Cancelled

from . import JobContext


def handle(ctx: JobContext) -> dict:
    video = ctx.video()
    src = ctx.source_file(video)
    payload = ctx.payload
    start, end = payload["start"], payload["end"]
    source_stat = src.stat()
    preset_name = payload["preset"]
    if preset_name == "polish":
        model, processing, engine_identity = "ffmpeg", enhance.POLISH_FILTER, []
        cache_payload = payload
    elif preset_name == "seedvr2":
        install = seedvr2.local_install(ctx.settings.work_dir)
        if install is None:
            raise ValueError("The local SeedVR2 runtime and model files are missing.")
        model, processing = seedvr2.MODEL, seedvr2.OPTIONS
        engine_stats = [p.stat() for p in install.identity_files()]
        engine_identity = [(stat.st_size, stat.st_mtime_ns) for stat in engine_stats]
        cache_payload = payload
    else:
        preset = enhance.PRESETS[preset_name]
        engine = ctx.settings.realesrgan
        if engine is None:
            raise ValueError("Real-ESRGAN is unavailable. Set REALESRGAN_PATH to the Vulkan executable.")
        model, processing = preset.model, preset.scale
        model_files = enhance.model_files(engine, preset)
        engine_stats = [p.stat() for p in (engine, *model_files)]
        engine_identity = [(stat.st_size, stat.st_mtime_ns) for stat in engine_stats]
        # The original jobs used the fast model and had no preset field in their cache key.
        cache_payload = {k: v for k, v in payload.items() if k != "preset" or v != "fast"}
        if preset.look:
            cache_payload["look"] = preset.look
    fingerprint = [enhance.VERSION, model, processing, ctx.source_rel(video), source_stat.st_size,
                   source_stat.st_mtime_ns, engine_identity, ctx.encoder, cache_payload]
    key = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:20]
    root = ctx.lib.output_dir(ctx.lib.join(ctx.folder_rel(video), "enhanced"))
    folder = root / key
    manifest = folder / "comparison.json"
    baseline = folder / "baseline.mp4"
    enhanced = folder / "enhanced.mp4"

    if manifest.is_file() and baseline.is_file() and enhanced.is_file():
        result = json.loads(manifest.read_text(encoding="utf-8"))
    else:
        with TemporaryDirectory(prefix="enhance-", dir=ctx.lib.work_dir) as scratch:
            stage = Path(scratch)
            if preset_name == "polish":
                info = enhance.make_polish_comparison(src, stage, start, end,
                                                      ctx.tools, ctx.encoder, ctx.report, ctx.should_cancel)
            elif preset_name == "seedvr2":
                info = seedvr2.make_preview(src, stage, start, end, install,
                                            ctx.tools, ctx.encoder, ctx.report, ctx.should_cancel)
            else:
                info = enhance.make_comparison(src, stage, start, end, engine,
                                               ctx.tools, ctx.encoder, ctx.report, ctx.should_cancel, preset=preset)
            if ctx.should_cancel():
                raise Cancelled()
            current = src.stat()
            if (current.st_size, current.st_mtime_ns) != (source_stat.st_size, source_stat.st_mtime_ns):
                raise RuntimeError("The source changed during enhancement. Try again on the current file.")
            # Finish both copies before replacing files on the library volume.
            with TemporaryDirectory(prefix=".publish-", dir=root) as publish:
                for target in (baseline, enhanced):
                    shutil.copyfile(stage / target.name, Path(publish) / target.name)
                if ctx.should_cancel():
                    raise Cancelled()
                folder.mkdir(exist_ok=True)
                for target in (baseline, enhanced):
                    (Path(publish) / target.name).replace(target)
        result = {**info, **payload, "key": key, "model": model,
                  "baseline_path": ctx.lib.relative(baseline), "enhanced_path": ctx.lib.relative(enhanced)}
        ctx.lib.put_json(ctx.lib.relative(manifest), result)
    if ctx.should_cancel():
        raise Cancelled()
    ctx.register_asset(video, "enhancement", data=result)
    return result

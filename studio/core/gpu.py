"""Is there an NVIDIA GPU that Whisper can run on? The CUDA libraries it needs come from pip
(requirements-gpu.txt), so no CUDA toolkit has to be installed."""

from __future__ import annotations

import ctypes
import functools
import os
import sys
import sysconfig
from pathlib import Path


def _library_files() -> list[Path]:
    root = Path(sysconfig.get_paths()["purelib"]) / "nvidia"
    pattern = "bin/*.dll" if sys.platform == "win32" else "lib/*.so.*"
    return [f for name in ("cublas", "cudnn") for f in sorted((root / name).glob(pattern))]


@functools.lru_cache(maxsize=1)
def load_cuda_libraries() -> bool:
    """Load cuBLAS (and cuDNN) into this process, so CTranslate2 finds them by name. True when cuBLAS is usable."""
    files = _library_files()
    if sys.platform == "win32":
        folders = list(dict.fromkeys(str(f.parent) for f in files))
        for folder in folders:
            os.add_dll_directory(folder)
        os.environ["PATH"] = os.pathsep.join([*folders, os.environ.get("PATH", "")])
        needed = "cublas64_12.dll"
    else:
        needed = "libcublas.so.12"
    try:
        ctypes.CDLL(next((str(f) for f in files if f.name == needed), needed))
        return True
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def whisper_gpu() -> bool:
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0 and load_cuda_libraries()
    except Exception:  # noqa: BLE001 — no GPU build, no driver: the CPU always works
        return False

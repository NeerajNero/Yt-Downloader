#!/usr/bin/env bash
# YT Studio launcher (macOS/Linux). First run sets everything up;
# after that it just starts the app. Usage: ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

# --- pick a Python 3.11+ ---------------------------------------------------
PY=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
      PY="$candidate"; break
    fi
  fi
done
if [ -z "$PY" ]; then
  echo "error: Python 3.11+ not found. On macOS: brew install python@3.12" >&2
  exit 1
fi

# --- ffmpeg ----------------------------------------------------------------
if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg ]; then
  echo "error: ffmpeg not found. On macOS: brew install ffmpeg-full" >&2
  echo "       (ffmpeg-full includes libass, needed for burned-in captions)" >&2
  exit 1
fi

# --- Python env ------------------------------------------------------------
if [ ! -x venv/bin/python ]; then
  echo "Creating venv with $PY..."
  "$PY" -m venv venv
fi
if ! venv/bin/python -c 'import fastapi, uvicorn, yt_dlp, faster_whisper, pydantic, librosa, cv2' 2>/dev/null; then
  echo "Installing Python dependencies..."
  venv/bin/pip install --no-cache-dir -q -r requirements.txt
fi

# --- NVIDIA GPU: libraries that let Whisper run on it (optional) -------------
if command -v nvidia-smi >/dev/null 2>&1 && ! ls venv/lib/python3*/site-packages/nvidia/cublas/lib/libcublas.so.12 >/dev/null 2>&1; then
  echo "Installing the NVIDIA libraries for faster transcripts (about 1.2 GB, once only)..."
  venv/bin/pip install --no-cache-dir -q -r requirements-gpu.txt || echo "Could not install them. Transcripts will use the processor instead."
fi

# --- web app build ---------------------------------------------------------
if [ ! -f web/dist/index.html ]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "error: Node/npm not found — needed once to build the web app. On macOS: brew install node" >&2
    exit 1
  fi
  echo "Building the web app (first run only)..."
  (cd web && npm install --no-fund --no-audit && npm run build)
fi

# --- go --------------------------------------------------------------------
exec venv/bin/python -m studio

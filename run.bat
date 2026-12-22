@echo off
rem YT Studio launcher (Windows). First run sets everything up;
rem after that it just starts the app. Usage: run.bat
setlocal
cd /d "%~dp0"

rem --- Python env --------------------------------------------------------------
if exist venv\Scripts\python.exe goto :python_ready

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3"
if not defined PY_CMD (
  python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY_CMD=python"
)
if not defined PY_CMD (
  echo error: Python 3.11+ required. Install with: winget install Python.Python.3.12
  echo        Then reopen the terminal and run run.bat again.
  exit /b 1
)
echo Creating venv...
%PY_CMD% -m venv venv
if errorlevel 1 exit /b 1

:python_ready

rem --- ffmpeg ------------------------------------------------------------------
rem The app also auto-finds WinGet's install, so only warn if truly absent.
where ffmpeg >nul 2>nul
if errorlevel 1 (
  if not exist "%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*" (
    if not exist "C:\ffmpeg\bin\ffmpeg.exe" (
      echo error: ffmpeg not found. Install with: winget install Gyan.FFmpeg
      echo        Then reopen the terminal and run run.bat again.
      exit /b 1
    )
  )
)

venv\Scripts\python -c "import fastapi, uvicorn, yt_dlp, faster_whisper, pydantic, librosa, cv2" >nul 2>nul
if errorlevel 1 (
  echo Installing Python dependencies...
  venv\Scripts\pip install --no-cache-dir -q -r requirements.txt
  if errorlevel 1 exit /b 1
)

rem --- NVIDIA GPU: libraries that let Whisper run on it (optional) ------------------
where nvidia-smi >nul 2>nul
if errorlevel 1 goto :gpu_ready
if exist venv\Lib\site-packages\nvidia\cublas\bin\cublas64_12.dll goto :whisper_gpu_ready
echo Installing the NVIDIA libraries for faster transcripts, about 1.2 GB, once only...
venv\Scripts\pip install --no-cache-dir -q -r requirements-gpu.txt
if errorlevel 1 echo Could not install them. Transcripts will use the processor instead.
:whisper_gpu_ready
rem Character cutouts on the GPU. Kept apart: it would overwrite the app's own onnxruntime.
if exist venv\cutout\onnxruntime goto :gpu_ready
venv\Scripts\pip install --no-cache-dir -q --no-deps --target venv\cutout onnxruntime-directml==1.24.4
if errorlevel 1 echo Could not install the cutout library. Cutouts will use the processor instead.
:gpu_ready

rem --- web app build ------------------------------------------------------------
if not exist web\dist\index.html (
  where npm >nul 2>nul
  if errorlevel 1 (
    echo error: Node/npm not found - needed once to build the web app.
    echo        Install with: winget install OpenJS.NodeJS.LTS, reopen the terminal.
    exit /b 1
  )
  echo Building the web app - first run only...
  pushd web
  call npm install --no-fund --no-audit
  if errorlevel 1 (popd & exit /b 1)
  call npm run build
  if errorlevel 1 (popd & exit /b 1)
  popd
)

rem --- go --------------------------------------------------------------------------
venv\Scripts\python -m studio

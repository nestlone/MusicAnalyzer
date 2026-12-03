@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if /I "%~1"=="--no-pause" set "NOPAUSE=1"

echo ============================================================
echo   Music Analyzer - one-click setup
echo ============================================================

set "PY="
call :try_py 3.13
if not defined PY call :try_py 3.12
if not defined PY call :try_py 3.11
if not defined PY call :try_py 3.10
if not defined PY call :try_py 3.14
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [ERROR] Python 3.10-3.14 x64 not found.
  echo Install 64-bit Python 3.13 from https://www.python.org/downloads/windows/
  if not defined NOPAUSE pause
  exit /b 1
)
%PY% -c "import sys,struct; raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,14) and struct.calcsize('P')*8==64 else 1)" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Unsupported Python:
  %PY% --version
  %PY% -c "import struct; print('bits:', struct.calcsize('P')*8)"
  echo Install 64-bit Python 3.13 and rerun setup.bat.
  if not defined NOPAUSE pause
  exit /b 1
)
echo [0/7] Python:
%PY% --version
%PY% -c "import struct; print('  bits:', struct.calcsize('P')*8)"

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys,struct; raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,14) and struct.calcsize('P')*8==64 else 1)" >nul 2>nul
  if errorlevel 1 (
    echo [ERROR] Existing .venv uses unsupported Python. It was preserved.
    echo Install a supported 64-bit Python 3.10-3.14 and migrate the environment manually.
    if not defined NOPAUSE pause
    exit /b 1
  )
)

echo [0/7] Probing download mirrors...
%PY% -m app.net_sources --mode auto --timeout 3 --write-env ".mirror_env.bat"
if exist ".mirror_env.bat" call ".mirror_env.bat"
if not defined PIP_INDEX_URL set "PIP_INDEX_URL=https://pypi.org/simple"
if not defined TORCH_INDEX set "TORCH_INDEX=https://download.pytorch.org/whl/cu128"
echo   pip  : %PIP_INDEX_URL%
echo   torch: %TORCH_INDEX%

if not exist ".venv\Scripts\python.exe" (
  echo [1/7] Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Failed to create venv.
    if not defined NOPAUSE pause
    exit /b 1
  )
) else (
  echo [1/7] Reusing existing .venv
)

set "VPY=.venv\Scripts\python.exe"
set "PATH=%~dp0.venv\Scripts;%PATH%"

echo [2/7] Upgrading pip...
"%VPY%" -m pip install --upgrade pip -i "%PIP_INDEX_URL%"
if errorlevel 1 (
  echo   [WARN] pip mirror failed, retrying official...
  "%VPY%" -m pip install --upgrade pip -i https://pypi.org/simple
  if errorlevel 1 goto :fail
)

echo [3/7] Installing base dependencies...
"%VPY%" -m pip install -r requirements.txt -i "%PIP_INDEX_URL%"
if errorlevel 1 (
  echo   [WARN] pip mirror failed, retrying official...
  "%VPY%" -m pip install -r requirements.txt -i https://pypi.org/simple
  if errorlevel 1 goto :fail
)

"%VPY%" -c "import torch" >nul 2>nul
if not errorlevel 1 (
  echo [4/7] Keeping existing PyTorch installation.
) else (
  where nvidia-smi >nul 2>nul
  if not errorlevel 1 (
    echo [4/7] NVIDIA GPU detected. Installing PyTorch CUDA 12.8 build...
    set "TORCH_OK="
    call :try_torch "%TORCH_INDEX%"
    if not defined TORCH_OK call :try_torch "https://mirrors.nju.edu.cn/pytorch/whl/cu128"
    if not defined TORCH_OK call :try_torch "https://mirror.sjtu.edu.cn/pytorch-wheels/cu128"
    if not defined TORCH_OK call :try_torch "https://download.pytorch.org/whl/cu128"
    if not defined TORCH_OK (
      echo [ERROR] PyTorch CUDA wheel is unavailable for this Python.
      "%VPY%" --version
      "%VPY%" -c "import struct; print('bits:', struct.calcsize('P')*8)"
      echo Install 64-bit Python 3.13 and rerun setup.bat.
      goto :fail
    )
  ) else (
    echo [4/7] No NVIDIA GPU detected. Installing CPU PyTorch...
    "%VPY%" -m pip install torch torchaudio -i "%PIP_INDEX_URL%"
    if errorlevel 1 (
      echo   [WARN] pip mirror failed, retrying official...
      "%VPY%" -m pip install torch torchaudio -i https://pypi.org/simple
      if errorlevel 1 goto :fail
    )
  )
)

echo [5/7] Installing Demucs...
"%VPY%" -m pip install -r requirements-demucs.txt -i "%PIP_INDEX_URL%"
if errorlevel 1 (
  echo   [WARN] pip mirror failed, retrying official...
  "%VPY%" -m pip install -r requirements-demucs.txt -i https://pypi.org/simple
  if errorlevel 1 goto :fail
)

echo [6/7] Ensuring allin1 structure-analysis dependencies...
"%VPY%" -m app.structure_dependencies --ensure
if errorlevel 1 goto :fail

echo [7/7] Checking ffmpeg...
if exist "%~dp0tools\ffmpeg\bin\ffmpeg.exe" set "PATH=%~dp0tools\ffmpeg\bin;%PATH%"
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo   Downloading ffmpeg/ffprobe...
  "%VPY%" -m app.ffmpeg_tools --install
  if exist "%~dp0tools\ffmpeg\bin\ffmpeg.exe" set "PATH=%~dp0tools\ffmpeg\bin;%PATH%"
)
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo   [WARN] ffmpeg auto install failed. Put ffmpeg.exe/ffprobe.exe in tools\ffmpeg\bin
) else (
  echo   ffmpeg found.
)

echo.
echo ============================================================
echo   Verifying PyTorch and GPU
echo ============================================================
"%VPY%" -c "import torch; print('torch:', torch.__version__); print('cuda available:', torch.cuda.is_available()); print('device:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU only'); print('cuda:', torch.version.cuda)"
if errorlevel 1 (
  echo [WARN] PyTorch verification failed.
)

echo.
echo Setup complete. Run run.bat to start the GUI.
echo Optional extras: pip install -r requirements-optional.txt
if not defined NOPAUSE pause
exit /b 0

:fail
echo.
echo [ERROR] Setup failed. Check the message above.
echo Tip: set TORCH_INDEX or PIP_INDEX_URL manually if a mirror is unavailable.
if not defined NOPAUSE pause
exit /b 1

:try_py
py -%~1 -c "import sys,struct; raise SystemExit(0 if struct.calcsize('P')*8==64 else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -%~1"
exit /b 0

:try_torch
echo   Trying torch index: %~1
"%VPY%" -m pip install torch torchaudio --index-url "%~1"
if not errorlevel 1 set "TORCH_OK=1"
exit /b 0

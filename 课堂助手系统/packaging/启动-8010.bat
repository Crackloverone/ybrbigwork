@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PYTHONHOME="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "CLASSROOM_MODELS_DIR=%~dp0models"

if not exist "runtime\python\pythonw.exe" (
  echo [错误] 找不到 runtime\python\pythonw.exe，请完整解压压缩包后再运行。
  pause
  exit /b 1
)
if not exist "desktop.py" (
  echo [错误] 找不到 desktop.py，请重新解压一次。
  pause
  exit /b 1
)

rem 8000 端口被别的程序占用时用 8010
start "" "%~dp0runtime\python\pythonw.exe" "%~dp0desktop.py" --port 8010 %*
exit /b 0
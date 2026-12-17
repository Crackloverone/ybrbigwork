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

rem 局域网模式：窗口标题会显示学生可以访问的地址
start "" "%~dp0runtime\python\pythonw.exe" "%~dp0desktop.py" --lan %*
exit /b 0
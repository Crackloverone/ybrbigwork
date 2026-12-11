@echo off
chcp 65001 >nul
setlocal
title 课堂听讲助手（离线版）
cd /d "%~dp0"

set "PYTHONHOME="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "CLASSROOM_MODELS_DIR=%~dp0models"

if not exist "runtime\python\python.exe" (
  echo [错误] 找不到 runtime\python\python.exe
  echo        请把整个压缩包完整解压后再运行，不要只复制部分文件。
  pause
  exit /b 1
)

"runtime\python\python.exe" "launcher.py" %*
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" (
  echo [启动失败] 错误码 %CODE%，请把上面的提示截图。
  pause
)
exit /b %CODE%

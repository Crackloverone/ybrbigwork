@echo off
chcp 65001 >nul
setlocal
title 课堂听讲助手（浏览器版 · 备用）
cd /d "%~dp0"

set "PYTHONHOME="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "CLASSROOM_MODELS_DIR=%~dp0models"

if not exist "runtime\python\python.exe" (
  echo [错误] 找不到 runtime\python\python.exe，请完整解压压缩包后再运行。
  pause
  exit /b 1
)

rem 备用方式：桌面窗口打不开时，改走系统浏览器
"runtime\python\python.exe" "launcher.py" %*
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" (
  echo [启动失败] 错误码 %CODE%，请把上面的提示截图。
  pause
)
exit /b %CODE%
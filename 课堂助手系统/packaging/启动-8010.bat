@echo off
chcp 65001 >nul
setlocal
title 课堂听讲助手（备用端口 8010）
cd /d "%~dp0"

set "PYTHONHOME="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "CLASSROOM_MODELS_DIR=%~dp0models"

"runtime\python\python.exe" "launcher.py" --port 8010 %*
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" (
  echo [启动失败] 错误码 %CODE%，请把上面的提示截图。
  pause
)
exit /b %CODE%

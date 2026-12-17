@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PYTHONHOME="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "CLASSROOM_MODELS_DIR=%~dp0models"

if not exist "runtime\python\pythonw.exe" (
  echo [错误] 找不到 runtime\python\pythonw.exe
  echo        请把整个压缩包完整解压后再运行，不要只复制部分文件。
  pause
  exit /b 1
)
if not exist "desktop.py" (
  echo [错误] 找不到 desktop.py，程序文件不完整，请重新解压一次。
  pause
  exit /b 1
)

rem 桌面客户端：后台起本地服务 + 原生窗口，不依赖浏览器，也不留黑框
start "" "%~dp0runtime\python\pythonw.exe" "%~dp0desktop.py" %*
exit /b 0
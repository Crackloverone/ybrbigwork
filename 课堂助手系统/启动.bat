@echo off
chcp 65001 >nul
setlocal
title Classroom Subtitle System
cd /d "%~dp0backend"

set "PYEXE="
call :try python
if not defined PYEXE call :try py -3.10
if not defined PYEXE call :try "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
if not defined PYEXE call :try "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PYEXE call :try "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PYEXE call :try "D:\anaconda\python.exe"

if not defined PYEXE (
  echo [错误] 没有找到能用的 Python 环境^(需要 uvicorn / fastapi / sherpa-onnx^)。
  echo        请先执行: python -m pip install -r "%~dp0requirements.txt"
  echo.
  pause
  exit /b 1
)

echo [1/3] 解释器: %PYEXE%
%PYEXE% -c "import socket,sys; s=socket.socket(); r=s.connect_ex(('127.0.0.1',8000)); s.close(); sys.exit(0 if r==0 else 1)"
if not errorlevel 1 (
  echo [2/3] 8000 端口已被占用，服务应该已经开着了，直接打开页面。
  start "" http://127.0.0.1:8000
  timeout /t 3 >nul
  exit /b 0
)

echo [2/3] 正在启动本地服务，首次加载识别模型约 3 秒…
start "" /b %PYEXE% -c "import threading,time,webbrowser; threading.Timer(4,lambda: webbrowser.open('http://127.0.0.1:8000')).start(); time.sleep(8)"
echo [3/3] 这个窗口不要关，关掉服务就停了。
%PYEXE% -m uvicorn app.main:app --host 127.0.0.1 --port 8000
echo.
echo [已停止] 如果上面有红色报错，把这段截图发给我。
pause
exit /b 0

:try
%* -c "import uvicorn, fastapi, numpy, sherpa_onnx, onnxruntime" >nul 2>nul
if not errorlevel 1 set "PYEXE=%*"
goto :eof

@echo off
chcp 65001 >nul
setlocal
title ClassFlow AI 2.0 - 智课随行
cd /d "%~dp0"

set "PYEXE="
call :try python
if not defined PYEXE call :try py -3.10
if not defined PYEXE call :try "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
if not defined PYEXE call :try "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PYEXE call :try "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"

if not defined PYEXE (
  echo [错误] 未找到可用的 Python 环境 ^(需要 fastapi / uvicorn / sherpa-onnx / onnxruntime^)。
  echo        请先执行: python -m pip install -r "%~dp0requirements.txt"
  echo.
  pause
  exit /b 1
)

echo [1/2] 解释器: %PYEXE%
echo [2/2] 正在启动 ClassFlow AI 2.0 桌面客户端 ^(首次加载模型约 3 秒^)...
%PYEXE% "%~dp0desktop.py" %*
if errorlevel 1 (
  echo.
  echo [已停止] 启动异常，请检查上方报错信息。
  pause
)
exit /b 0

:try
%* -c "import uvicorn, fastapi, numpy, sherpa_onnx, onnxruntime" >nul 2>nul
if not errorlevel 1 set "PYEXE=%*"
goto :eof

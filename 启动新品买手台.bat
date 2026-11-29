@echo off
chcp 65001 >nul
setlocal
set "BUYER_PYTHON=%~dp0运行时\Python\python.exe"
set "BUYER_APP=%~dp0附M选品助手\server.py"
if "%~1"=="" (
  "%BUYER_PYTHON%" -B -X utf8 "%BUYER_APP%" --open
) else (
  "%BUYER_PYTHON%" -B -X utf8 "%BUYER_APP%" %*
)
if errorlevel 1 (
  pause
  exit /b 1
)

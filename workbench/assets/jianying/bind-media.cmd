@echo off
setlocal
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0bind-media.ps1"
set "WB_RESULT=%ERRORLEVEL%"
if /i not "%~1"=="--quiet" pause
exit /b %WB_RESULT%

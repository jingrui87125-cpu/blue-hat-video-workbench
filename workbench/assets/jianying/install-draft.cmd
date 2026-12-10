@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-draft.ps1"
set "WB_RESULT=%ERRORLEVEL%"
if not "%WB_RESULT%"=="0" pause
exit /b %WB_RESULT%

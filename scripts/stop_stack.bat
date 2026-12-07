@echo off
rem Stop local dev services: API(8000) / Web(5173) / Celery worker, plus any
rem leftover launcher window. Safe to run repeatedly.
setlocal
cd /d "%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stack_ctl.ps1" -Action stop
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%

@echo off
rem Local dev launcher: API(8000) + Web(5173) + Celery worker.
rem Default: everything runs in a HIDDEN window. No console window is left on
rem the desktop, and nothing stays behind when a service dies.
rem
rem   scripts\start_stack.bat          hidden background (default)
rem   scripts\start_stack.bat show     visible windows, each closes itself on exit
rem   scripts\start_stack.bat status   print current state
rem   scripts\stop_stack.bat           stop everything
rem
rem Logs: _api.log / _web.log / _worker.log in the repo root.

setlocal
cd /d "%~dp0.."

set "ACTION=start"
set "VISIBLE="
if /i "%~1"=="show"   set "VISIBLE=-Visible"
if /i "%~1"=="visible" set "VISIBLE=-Visible"
if /i "%~1"=="status" set "ACTION=status"
if /i "%~1"=="stop"   set "ACTION=stop"

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stack_ctl.ps1" -Action %ACTION% %VISIBLE%
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%

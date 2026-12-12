@echo off
setlocal
cd /d "%~dp0" || exit /b 1
call Check.cmd --build-only || exit /b 1
"build\TID-Report.exe"
if errorlevel 1 pause

@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "CSC=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" goto failed
if not exist "build" mkdir "build" || goto failed
"%CSC%" /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /out:build\TID-Monitors.exe /reference:System.Drawing.dll /reference:System.Windows.Forms.dll Panel.cs NanoKVM-Projector.cs || goto failed
if /I "%~1"=="--check" exit /b 0
"build\TID-Monitors.exe"
exit /b %errorlevel%
:failed
echo Cannot compile TID Guard. Check the .NET Framework 4.x x64 compiler and folder permissions.
if /I not "%~1"=="--check" pause
exit /b 1

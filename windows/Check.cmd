@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist "build" mkdir "build" || exit /b 1
"%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /codepage:65001 /target:library /platform:x64 /optimize+ /out:build\TID-Projection.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll NanoKVM-Projector.cs || exit /b 1
"%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /codepage:65001 /target:exe /platform:x64 /optimize+ /out:build\TID-HostBridge.exe /reference:System.Web.Extensions.dll /reference:System.Security.dll Storage\HostBridge.cs || exit /b 1
if /I "%~1"=="--build-only" exit /b 0
"build\TID-HostBridge.exe" --self-test
exit /b %errorlevel%

@echo off
setlocal
if "%~1"=="" (
  powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Install-PortableKVM.ps1" -ConsumeBundle
) else (
  powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Install-PortableKVM.ps1" -BundlePath "%~1" -ConsumeBundle
)
if errorlevel 1 (
  echo.
  echo Windows connection was not completed. Read the error above.
  pause
  exit /b 1
)
endlocal

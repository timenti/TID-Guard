@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Install-NanoKVM.ps1"
if errorlevel 1 (
  echo Installation incomplete. See the message above.
  pause
  exit /b 1
)
echo NanoKVM setup finished.

@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows-launch.ps1"
set "launcher_status=%errorlevel%"
popd
if not "%launcher_status%"=="0" pause
exit /b %launcher_status%

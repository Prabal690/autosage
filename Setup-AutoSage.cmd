@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
    echo Install Python 3.11 from https://www.python.org/downloads/ and enable Add Python to PATH.
    pause
    exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 (
    echo Setup failed. Review the error above and try again.
    pause
    exit /b 1
)
start "AutoSage" "%~dp0AutoSage.exe"

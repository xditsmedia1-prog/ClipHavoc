@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"
cd /d "%REPO_ROOT%"

if not exist "%REPO_ROOT%\scripts\install.ps1" (
    echo [ERROR] Could not find "%REPO_ROOT%\scripts\install.ps1".
    echo Run ClipHavoc-Setup.bat from the ClipHavoc repository root.
    pause
    exit /b 1
)

echo Launching ClipHavoc Setup from "%REPO_ROOT%"...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%REPO_ROOT%\scripts\install.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] ClipHavoc setup exited with code %EXIT_CODE%.
    pause
    exit /b %EXIT_CODE%
)

exit /b 0

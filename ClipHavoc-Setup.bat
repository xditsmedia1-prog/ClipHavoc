@echo off
setlocal
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"

echo Launching ClipHavoc 1-Click Setup from "%REPO_ROOT%"...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%REPO_ROOT%\scripts\install.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] ClipHavoc setup exited with code %EXIT_CODE%.
    pause
    exit /b %EXIT_CODE%
)

pause
exit /b 0

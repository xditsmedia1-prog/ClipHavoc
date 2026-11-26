@echo off
setlocal EnableExtensions
set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"
cd /d "%REPO_ROOT%"

set "VENV_ACTIVATE=%REPO_ROOT%\.venv\Scripts\activate.bat"
set "VENV_PYTHON=%REPO_ROOT%\.venv\Scripts\python.exe"
set "STUDIO_URL=http://127.0.0.1:8787"
set "HEALTH_URL=%STUDIO_URL%/api/health"

if not exist "%VENV_PYTHON%" (
    echo [ERROR] Virtual environment not found at "%REPO_ROOT%\.venv".
    echo Please run ClipHavoc-Setup.bat first.
    pause
    exit /b 1
)

call "%VENV_ACTIVATE%"

powershell.exe -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if "%ERRORLEVEL%"=="0" (
    echo [ClipHavoc] Studio server is already running on %STUDIO_URL%. Opening browser...
    start "" "%STUDIO_URL%"
    exit /b 0
)

echo [ClipHavoc] Starting Studio Server on %STUDIO_URL%...
start "ClipHavoc Studio Server" /D "%REPO_ROOT%" "%VENV_PYTHON%" "%REPO_ROOT%\workflow\studio_server.py"

echo [ClipHavoc] Waiting for /api/health to respond with HTTP 200...
set "READY=0"
for /L %%I in (1,1,30) do (
    powershell.exe -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
    if not errorlevel 1 (
        set "READY=1"
        goto :open_browser
    )
    timeout /t 1 /nobreak >nul
)

:open_browser
if "%READY%"=="1" (
    echo [ClipHavoc] Studio is ready! Opening %STUDIO_URL%...
    start "" "%STUDIO_URL%"
    exit /b 0
) else (
    echo [ERROR] Studio server did not answer HTTP 200 at %HEALTH_URL% within 30 seconds.
    echo Check the "ClipHavoc Studio Server" console window for details.
    pause
    exit /b 1
)

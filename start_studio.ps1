# start_studio.ps1
# One-click launcher for ClipHavoc Studio (FastAPI Backend + Vite Frontend)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
Set-Location $RepoRoot

Write-Host "==========================================================" -ForegroundColor Yellow
Write-Host "         LAUNCHING CLIPHAVOC STUDIO                       " -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Yellow
Write-Host "Backend API:  http://127.0.0.1:8787" -ForegroundColor Cyan
Write-Host "Frontend App: http://127.0.0.1:5173" -ForegroundColor Cyan
Write-Host ""

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[ERROR] Virtual environment not found: $VenvPython" -ForegroundColor Red
    Write-Host "Please run .\ClipHavoc-Setup.bat or .\scripts\install.ps1 first to create .venv." -ForegroundColor Yellow
    exit 1
}

# 1. Start FastAPI Backend (Port 8787)
Write-Host "[1/3] Starting FastAPI studio backend..." -ForegroundColor Yellow
$BackendProcess = Start-Process $VenvPython -ArgumentList "workflow/studio_server.py" -WorkingDirectory $RepoRoot -PassThru -NoNewWindow

# 2. Start Vite Dev Server (Port 5173)
Write-Host "[2/3] Starting Vite dev frontend..." -ForegroundColor Yellow
$StudioDir = Join-Path $RepoRoot "studio"
$FrontendProcess = Start-Process "npx.cmd" -ArgumentList "vite", "--host", "127.0.0.1", "--port", "5173" -WorkingDirectory $StudioDir -PassThru -NoNewWindow

# Wait 3 seconds for servers to initialize
Start-Sleep -Seconds 3

# 3. Open Browser
Write-Host "[3/3] Opening ClipHavoc Studio in browser..." -ForegroundColor Green
Start-Process "http://127.0.0.1:5173"

Write-Host "`nStudio is running! Press [Ctrl+C] to stop all servers." -ForegroundColor Magenta

try {
    # Keep script alive monitoring processes
    while ($true) {
        if ($BackendProcess.HasExited) {
            Write-Host "Backend process terminated." -ForegroundColor Red
            break
        }
        if ($FrontendProcess.HasExited) {
            Write-Host "Frontend process terminated." -ForegroundColor Red
            break
        }
        Start-Sleep -Seconds 1
    }
}
finally {
    Write-Host "`nStopping servers..." -ForegroundColor Yellow
    if ($BackendProcess -and -not $BackendProcess.HasExited) {
        Stop-Process -Id $BackendProcess.Id -Force -ErrorAction SilentlyContinue
    }
    if ($FrontendProcess -and -not $FrontendProcess.HasExited) {
        Stop-Process -Id $FrontendProcess.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host "All servers stopped cleanly." -ForegroundColor Green
}

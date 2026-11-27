<#
.SYNOPSIS
    1-Click Windows Setup & Dependency Installer for ClipHavoc.
.DESCRIPTION
    Resolves all paths relative to the repository root without hardcoded user/drive paths.
    Verifies Python (3.10-3.12), Node.js (>= 18), and FFmpeg; configures off-C: AI caches;
    creates .venv; installs Python + Node dependencies; builds Studio frontend; prepares .env;
    and optionally creates a Desktop shortcut.
#>
[CmdletBinding()]
param(
    [switch]$NonInteractive,
    [switch]$SkipShortcut,
    [switch]$SetUserEnv,
    [switch]$SkipModelDownload,
    [string]$CacheRoot = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Write-Header([string]$Text) {
    Write-Host ""
    Write-Host "==========================================================" -ForegroundColor Cyan
    Write-Host "  $Text" -ForegroundColor White
    Write-Host "==========================================================" -ForegroundColor Cyan
}

function Write-Step([string]$Tag, [string]$Text, [string]$Color = "Yellow") {
    Write-Host "[$Tag] $Text" -ForegroundColor $Color
}

function Invoke-NativeLines([string]$Exe, [string[]]$NativeArgs) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $raw = & $Exe @NativeArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return @{
        Code  = $code
        Lines = @($raw | ForEach-Object { "$_" })
    }
}

function Resolve-CompatiblePython {
    # Prefer Python 3.12 -> 3.11 -> 3.10 via py launcher, then fall back to python on PATH.
    $candidates = @(
        @{ Exe = "py"; Args = @("-3.12") },
        @{ Exe = "py"; Args = @("-3.11") },
        @{ Exe = "py"; Args = @("-3.10") },
        @{ Exe = "python"; Args = @() },
        @{ Exe = "python3"; Args = @() }
    )

    foreach ($cand in $candidates) {
        $cmd = Get-Command $cand.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        try {
            $ver = Invoke-NativeLines -Exe $cand.Exe -NativeArgs (@($cand.Args) + @("--version"))
            if ($ver.Code -ne 0 -or $ver.Lines.Count -eq 0) { continue }
            $firstLine = "$($ver.Lines[0])".Trim()
            if ($firstLine -match "(\d+)\.(\d+)(?:\.\d+)?") {
                $maj = [int]$matches[1]
                $min = [int]$matches[2]
                if ($maj -eq 3 -and $min -ge 10 -and $min -le 12) {
                    $verStr = "$maj.$min"
                    $exeRes = Invoke-NativeLines -Exe $cand.Exe -NativeArgs (@($cand.Args) + @("-c", "import sys; print(sys.executable)"))
                    if ($exeRes.Code -ne 0 -or $exeRes.Lines.Count -eq 0) { continue }
                    $resolvedPath = "$($exeRes.Lines[0])".Trim()
                    if (-not $resolvedPath) { continue }
                    return @{
                        Display = "$($cand.Exe) $($cand.Args -join ' ') (Python $verStr)".Trim()
                        ExePath = $resolvedPath
                        Version = $verStr
                    }
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

function Invoke-WingetPrompt([string]$ToolName, [string]$WingetId, [string]$DownloadUrl) {
    Write-Host ""
    Write-Step "MISSING" "$ToolName was not found (or does not meet minimum version requirements)." "Red"
    $hasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
    if ($hasWinget) {
        Write-Host "  Suggested install command:" -ForegroundColor Gray
        Write-Host "    winget install -e --id $WingetId" -ForegroundColor Green
        if (-not $NonInteractive) {
            $ans = Read-Host "  Install $ToolName now using winget? [y/N]"
            if ($ans -match "^(?i)y(es)?$") {
                & winget install -e --id $WingetId --accept-package-agreements --accept-source-agreements
                if ($LASTEXITCODE -eq 0) {
                    # Refresh PATH for current session
                    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
                    return $true
                }
            }
        }
    } else {
        Write-Host "  Install manually from: $DownloadUrl" -ForegroundColor Gray
    }
    return $false
}

function Set-EnvFileKey([string]$EnvFilePath, [string]$Key, [string]$Value) {
    $lines = @()
    if (Test-Path $EnvFilePath) {
        $lines = @(Get-Content -Path $EnvFilePath -Encoding UTF8)
    }
    $pattern = "^\s*$([regex]::Escape($Key))\s*="
    $updated = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $pattern) {
            $lines[$i] = "$Key=$Value"
            $updated = $true
            break
        }
    }
    if (-not $updated) {
        $lines += "$Key=$Value"
    }
    [System.IO.File]::WriteAllLines($EnvFilePath, $lines, [System.Text.UTF8Encoding]::new($false))
}

Write-Header "ClipHavoc 1-Click Windows Setup"
Write-Step "INFO" "Repository root: $RepoRoot" "Gray"

# ------------------------------------------------------------------
# 1. Prerequisite Checks: Python 3.10-3.12, Node.js >= 18, FFmpeg
# ------------------------------------------------------------------
Write-Step "1/6" "Checking system prerequisites..."

$pyInfo = Resolve-CompatiblePython
if (-not $pyInfo) {
    $installed = Invoke-WingetPrompt -ToolName "Python 3.12" -WingetId "Python.Python.3.12" -DownloadUrl "https://www.python.org/downloads/windows/"
    if ($installed) {
        $pyInfo = Resolve-CompatiblePython
    }
    if (-not $pyInfo) {
        throw "Python 3.10 - 3.12 (3.12 recommended) is required. Install it and re-run ClipHavoc-Setup.bat."
    }
}
Write-Step "OK" "Python detected: $($pyInfo.Display) -> $($pyInfo.ExePath)" "Green"

$nodeOk = $false
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if ($nodeCmd) {
    $nodeRes = Invoke-NativeLines -Exe "node" -NativeArgs @("-v")
    if ($nodeRes.Code -eq 0 -and $nodeRes.Lines.Count -gt 0) {
        $nodeVerRaw = "$($nodeRes.Lines[0])".Trim().TrimStart("v")
        $nodeMajor = [int]($nodeVerRaw.Split(".")[0])
        if ($nodeMajor -ge 18) {
            $nodeOk = $true
            Write-Step "OK" "Node.js detected: v$nodeVerRaw" "Green"
        }
    }
}
if (-not $nodeOk) {
    $installed = Invoke-WingetPrompt -ToolName "Node.js LTS (>= 18)" -WingetId "OpenJS.NodeJS.LTS" -DownloadUrl "https://nodejs.org/"
    if ($installed) {
        $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
        if ($nodeCmd) {
            $nodeRes = Invoke-NativeLines -Exe "node" -NativeArgs @("-v")
            if ($nodeRes.Code -eq 0 -and $nodeRes.Lines.Count -gt 0) {
                $nodeVerRaw = "$($nodeRes.Lines[0])".Trim().TrimStart("v")
                $nodeMajor = [int]($nodeVerRaw.Split(".")[0])
                if ($nodeMajor -ge 18) { $nodeOk = $true }
            }
        }
    }
    if (-not $nodeOk) {
        throw "Node.js 18+ is required. Install it and re-run ClipHavoc-Setup.bat."
    }
}

$npmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $npmCmd) {
    $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
}
if (-not $npmCmd) {
    throw "npm was not found on PATH. Ensure Node.js is installed correctly."
}

$npxCmd = Get-Command npx.cmd -ErrorAction SilentlyContinue
if (-not $npxCmd) {
    $npxCmd = Get-Command npx -ErrorAction SilentlyContinue
}
if (-not $npxCmd) {
    throw "npx was not found on PATH. Ensure Node.js is installed correctly."
}

$ffmpegOk = [bool](Get-Command ffmpeg -ErrorAction SilentlyContinue)
if (-not $ffmpegOk) {
    $installed = Invoke-WingetPrompt -ToolName "FFmpeg" -WingetId "Gyan.FFmpeg" -DownloadUrl "https://www.gyan.dev/ffmpeg/builds/"
    if ($installed) {
        $ffmpegOk = [bool](Get-Command ffmpeg -ErrorAction SilentlyContinue)
    }
    if (-not $ffmpegOk) {
        throw "FFmpeg is required on PATH. Install Gyan.FFmpeg (winget install -e --id Gyan.FFmpeg), restart your terminal, and re-run setup."
    }
}
Write-Step "OK" "FFmpeg detected on PATH." "Green"

$nvidiaSmiCmd = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($nvidiaSmiCmd) {
    $gpuRes = Invoke-NativeLines -Exe $nvidiaSmiCmd.Source -NativeArgs @("--query-gpu=name,memory.total", "--format=csv,noheader")
    if ($gpuRes.Code -eq 0 -and $gpuRes.Lines.Count -gt 0 -and -not [string]::IsNullOrWhiteSpace("$($gpuRes.Lines[0])")) {
        $gpuLabel = "$($gpuRes.Lines[0])".Trim()
        Write-Step "OK" "NVIDIA GPU detected: $gpuLabel (CUDA Whisper + h264_nvenc supported)." "Green"
    } else {
        Write-Step "INFO" "nvidia-smi returned no active GPU -> ClipHavoc will run cleanly in CPU fallback mode (base/small Whisper + libx264)." "Yellow"
    }
} else {
    Write-Step "INFO" "nvidia-smi not found -> ClipHavoc will run cleanly in CPU fallback mode (base/small Whisper + libx264)." "Yellow"
}

# ------------------------------------------------------------------
# 2. Configure AI Cache Location (HF_HOME & TORCH_HOME)
# ------------------------------------------------------------------
Write-Step "2/6" "Configuring AI model cache (avoids filling C:)..."

$repoDrive = (Get-Item $RepoRoot).PSDrive.Name
$defaultCacheRoot = if (Test-Path "D:\") { "D:\ai-cache" } else { "${repoDrive}:\ai-cache" }

if ([string]::IsNullOrWhiteSpace($CacheRoot)) {
    if ($NonInteractive) {
        $CacheRoot = $defaultCacheRoot
    } else {
        Write-Host "  Whisper & PyTorch weights can use 3-10 GB." -ForegroundColor Gray
        $inputCache = Read-Host "  Enter preferred AI cache folder [Default: $defaultCacheRoot]"
        $CacheRoot = if ([string]::IsNullOrWhiteSpace($inputCache)) { $defaultCacheRoot } else { $inputCache.Trim() }
    }
}

$hfCacheDir = Join-Path $CacheRoot "huggingface"
$torchCacheDir = Join-Path $CacheRoot "torch"
New-Item -ItemType Directory -Force -Path $hfCacheDir | Out-Null
New-Item -ItemType Directory -Force -Path $torchCacheDir | Out-Null

$env:HF_HOME = $hfCacheDir
$env:TORCH_HOME = $torchCacheDir
$shouldSetUserEnv = $false
if ($SetUserEnv) {
    $shouldSetUserEnv = $true
} elseif (-not $NonInteractive) {
    $ansUserEnv = Read-Host "  Also save HF_HOME & TORCH_HOME to Windows User environment variables? [y/N]"
    if ($ansUserEnv -match "^(?i)y(es)?$") {
        $shouldSetUserEnv = $true
    }
}
if ($shouldSetUserEnv) {
    [Environment]::SetEnvironmentVariable("HF_HOME", $hfCacheDir, "User")
    [Environment]::SetEnvironmentVariable("TORCH_HOME", $torchCacheDir, "User")
    Write-Step "OK" "AI cache persisted (User env + .env) -> HF_HOME=$hfCacheDir | TORCH_HOME=$torchCacheDir" "Green"
} else {
    Write-Step "OK" "AI cache configured (local .env only) -> HF_HOME=$hfCacheDir | TORCH_HOME=$torchCacheDir" "Green"
}

# ------------------------------------------------------------------
# 3. Create .env from .env.example & inject cache vars cleanly
# ------------------------------------------------------------------
Write-Step "3/6" "Preparing .env configuration..."

$envExamplePath = Join-Path $RepoRoot ".env.example"
$envPath = Join-Path $RepoRoot ".env"
if (-not (Test-Path $envPath)) {
    if (Test-Path $envExamplePath) {
        Copy-Item -Path $envExamplePath -Destination $envPath
        Write-Step "OK" "Created .env from .env.example." "Green"
    } else {
        New-Item -ItemType File -Path $envPath -Force | Out-Null
        Write-Step "WARN" ".env.example missing; created empty .env." "Yellow"
    }
} else {
    Write-Step "OK" "Existing .env preserved (updating HF_HOME / TORCH_HOME only)." "Gray"
}
Set-EnvFileKey -EnvFilePath $envPath -Key "HF_HOME" -Value $hfCacheDir
Set-EnvFileKey -EnvFilePath $envPath -Key "TORCH_HOME" -Value $torchCacheDir

# ------------------------------------------------------------------
# 4. Create Python .venv & Install requirements.txt
# ------------------------------------------------------------------
Write-Step "4/6" "Setting up Python virtual environment (.venv)..."

$venvDir = Join-Path $RepoRoot ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    & $pyInfo.ExePath -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment at $venvDir." }
}

Write-Step "PIP" "Installing Python packages (--no-cache-dir)..."
& $venvPython -m pip install --upgrade pip --no-cache-dir
if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip inside .venv." }
& $venvPython -m pip install --no-cache-dir -r (Join-Path $RepoRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Failed to install Python requirements." }
Write-Step "OK" "Python dependencies installed in .venv." "Green"

if ($SkipModelDownload) {
    Write-Step "SKIP" "Skipping faster-whisper base pre-download (-SkipModelDownload)." "Yellow"
} else {
    Write-Step "MODEL" "Pre-downloading faster-whisper 'base' into $hfCacheDir (non-fatal)..."
    try {
        & $venvPython -c "import os; os.environ['HF_HOME'] = r'$hfCacheDir'; from faster_whisper.utils import download_model; path = download_model('base'); print('Cached base model:', path)"
        if ($LASTEXITCODE -eq 0) {
            Write-Step "OK" "faster-whisper 'base' ready in $hfCacheDir." "Green"
        } else {
            Write-Step "WARN" "Optional faster-whisper 'base' pre-download returned exit code $LASTEXITCODE (non-fatal; will download on first run)." "Yellow"
        }
    } catch {
        Write-Step "WARN" "Optional faster-whisper 'base' pre-download failed (non-fatal): $_" "Yellow"
    }
}

# ------------------------------------------------------------------
# 5. Install Node Dependencies & Build Studio Frontend
# ------------------------------------------------------------------
Write-Step "5/6" "Installing Remotion & Studio Node dependencies..."

$remotionDir = Join-Path $RepoRoot "remotion"
Push-Location $remotionDir
try {
    Write-Step "NPM" "Installing Remotion dependencies..."
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if (Test-Path (Join-Path $remotionDir "package-lock.json")) {
            & $npmCmd.Source ci
        } else {
            & $npmCmd.Source install
        }
        $npmExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($npmExit -ne 0) { throw "npm dependency install failed in remotion/." }

    Write-Step "BROWSER" "Ensuring Remotion Chrome Headless Shell (npx.cmd remotion browser ensure)..."
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $npxCmd.Source remotion browser ensure
        $browserExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($browserExit -ne 0) { throw "npx.cmd remotion browser ensure failed in remotion/." }
    Write-Step "OK" "Remotion Chrome Headless Shell ready." "Green"
} finally {
    Pop-Location
}

$studioDir = Join-Path $RepoRoot "studio"
Push-Location $studioDir
try {
    if (Test-Path (Join-Path $studioDir "package-lock.json")) {
        & $npmCmd.Source ci
    } else {
        & $npmCmd.Source install
    }
    if ($LASTEXITCODE -ne 0) { throw "npm install failed in studio/." }

    Write-Step "BUILD" "Building Studio web app (studio/dist)..."
    & $npmCmd.Source run build
    if ($LASTEXITCODE -ne 0) { throw "Studio production build failed." }
} finally {
    Pop-Location
}
Write-Step "OK" "Remotion & Studio built successfully." "Green"

# ------------------------------------------------------------------
# 6. Optional Desktop Shortcut
# ------------------------------------------------------------------
Write-Step "6/6" "Desktop launcher shortcut..."
$createShortcut = $false
if (-not $SkipShortcut) {
    if ($NonInteractive) {
        $createShortcut = $false
    } else {
        $scAns = Read-Host "  Create a 'ClipHavoc Studio' shortcut on your Desktop? [Y/n]"
        if ([string]::IsNullOrWhiteSpace($scAns) -or $scAns -match "^(?i)y(es)?$") {
            $createShortcut = $true
        }
    }
}

if ($createShortcut) {
    try {
        $desktopDir = [Environment]::GetFolderPath("Desktop")
        if ($desktopDir -and (Test-Path $desktopDir)) {
            $shortcutPath = Join-Path $desktopDir "ClipHavoc Studio.lnk"
            $wsh = New-Object -ComObject WScript.Shell
            $sc = $wsh.CreateShortcut($shortcutPath)
            $sc.TargetPath = Join-Path $RepoRoot "ClipHavoc-Start.bat"
            $sc.WorkingDirectory = $RepoRoot
            $sc.Description = "Launch ClipHavoc Studio Server and Web UI"
            $sc.Save()
            Write-Step "OK" "Shortcut created: $shortcutPath" "Green"
        }
    } catch {
        Write-Step "WARN" "Could not create Desktop shortcut: $_" "Yellow"
    }
}

Write-Header "Setup Complete!"
Write-Host "  1. Open .env in a text editor and add at least GEMINI_API_KEY (or GROQ_API_KEY)." -ForegroundColor White
Write-Host "  2. Double-click ClipHavoc-Start.bat to launch ClipHavoc Studio on http://127.0.0.1:8787" -ForegroundColor White
Write-Host ""

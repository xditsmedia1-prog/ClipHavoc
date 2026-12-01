<#
.SYNOPSIS
    1-Click Windows Setup, Updater & Launcher for ClipHavoc (private/internal).
.DESCRIPTION
    Supports both standalone fresh-PC installation (via -ZipUrl or -RepoUrl, with optional
    -Token for private GitHub Bearer auth) and in-place checkout setup/updates.
    Auto-installs missing prerequisites via winget (Python 3.12, Node.js LTS, FFmpeg, Git),
    refreshes PATH from Machine + User registry keys in-process, resolves real Python
    (avoiding WindowsApps store alias), creates .venv, installs Python + NVIDIA CUDA deps
    (unless -SkipGpu), builds remotion/ and studio/, preserves .env and output/, creates a
    Desktop shortcut (unless -NoShortcut), and launches Studio once /api/health responds
    (unless -NoStart).
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [string]$ZipUrl = "",
    [string]$RepoUrl = "",
    [string]$Token = "",
    [switch]$SkipGpu,
    [Alias("SkipShortcut")]
    [switch]$NoShortcut,
    [switch]$NoStart,
    [string]$CacheRoot = "",
    [switch]$SetUserEnv,
    [switch]$SkipModelDownload,
    [switch]$NonInteractive
)

$ErrorActionPreference = "Stop"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.ServicePointManager]::SecurityProtocol
} catch {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
}

function Write-Header([string]$Text) {
    Write-Host ""
    Write-Host "==========================================================" -ForegroundColor Cyan
    Write-Host "  $Text" -ForegroundColor White
    Write-Host "==========================================================" -ForegroundColor Cyan
}

function Write-Step([string]$Tag, [string]$Text, [string]$Color = "Yellow") {
    Write-Host "[$Tag] $Text" -ForegroundColor $Color
}

function Invoke-NativeLines([string]$Exe, [string[]]$NativeArgs, [string]$SecretToMask = "") {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $raw = & $Exe @NativeArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    $lines = @(
        $raw | ForEach-Object {
            $s = "$_"
            if (-not [string]::IsNullOrEmpty($SecretToMask)) {
                $s = $s.Replace($SecretToMask, "***")
            }
            $s
        }
    )
    return @{
        Code  = $code
        Lines = $lines
    }
}

function Update-SessionPath {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $combined = @($machinePath, $userPath, $env:Path) -join ";"
    $dedup = New-Object System.Collections.Generic.List[string]
    foreach ($entry in ($combined -split ";")) {
        $trimmed = $entry.Trim()
        if ($trimmed -and (-not $dedup.Contains($trimmed))) {
            $dedup.Add($trimmed)
        }
    }
    $env:Path = $dedup -join ";"
}

function Test-ClipHavocCheckout([string]$DirPath) {
    if ([string]::IsNullOrWhiteSpace($DirPath)) { return $false }
    if (-not (Test-Path $DirPath)) { return $false }
    return (Test-Path (Join-Path $DirPath "workflow\studio_server.py")) -and
           (Test-Path (Join-Path $DirPath "requirements.txt"))
}

function Resolve-TargetInstallDir([string]$RequestedDir) {
    if (-not [string]::IsNullOrWhiteSpace($RequestedDir)) {
        return [System.IO.Path]::GetFullPath($RequestedDir)
    }
    if (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
        $repoCandidate = Split-Path -Parent $PSScriptRoot
        if (Test-ClipHavocCheckout $repoCandidate) {
            return [System.IO.Path]::GetFullPath($repoCandidate)
        }
    }
    $cwd = (Get-Location).Path
    if (Test-ClipHavocCheckout $cwd) {
        return [System.IO.Path]::GetFullPath($cwd)
    }
    $localApp = $env:LOCALAPPDATA
    if ([string]::IsNullOrWhiteSpace($localApp)) {
        $localApp = Join-Path $env:USERPROFILE "AppData\Local"
    }
    return [System.IO.Path]::GetFullPath((Join-Path $localApp "ClipHavoc"))
}

function Test-RealPythonCandidate([string]$Exe, [string[]]$PrefixArgs) {
    if ([string]::IsNullOrWhiteSpace($Exe)) { return $null }
    if ($Exe -match "(?i)\\WindowsApps\\") { return $null }
    try {
        $probeArgs = @($PrefixArgs) + @("-c", "import sys; print(sys.executable); print('%d.%d' % sys.version_info[:2])")
        $res = Invoke-NativeLines -Exe $Exe -NativeArgs $probeArgs
        if ($res.Code -ne 0 -or $res.Lines.Count -lt 2) { return $null }
        $resolvedExe = "$($res.Lines[0])".Trim()
        $verStr = "$($res.Lines[1])".Trim()
        if ([string]::IsNullOrWhiteSpace($resolvedExe) -or ($resolvedExe -match "(?i)\\WindowsApps\\")) {
            return $null
        }
        if (-not (Test-Path $resolvedExe)) { return $null }
        if ($verStr -match "^(\d+)\.(\d+)$") {
            $maj = [int]$matches[1]
            $min = [int]$matches[2]
            if ($maj -eq 3 -and $min -ge 10 -and $min -le 12) {
                return @{
                    Display = "$Exe $($PrefixArgs -join ' ') (Python $verStr)".Trim()
                    ExePath = $resolvedExe
                    Version = $verStr
                }
            }
        }
    } catch {
        return $null
    }
    return $null
}

function Resolve-CompatiblePython {
    # 1. Try py launcher (3.12 -> 3.11 -> 3.10)
    $pyLaunchers = @()
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -and ($pyCmd.Source -notmatch "(?i)\\WindowsApps\\")) {
        $pyLaunchers += $pyCmd.Source
    }
    foreach ($knownPy in @(
        (Join-Path $env:WINDIR "py.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe")
    )) {
        if ($knownPy -and (Test-Path $knownPy) -and ($pyLaunchers -notcontains $knownPy)) {
            $pyLaunchers += $knownPy
        }
    }
    foreach ($launcher in $pyLaunchers) {
        foreach ($verFlag in @("-3.12", "-3.11", "-3.10")) {
            $hit = Test-RealPythonCandidate -Exe $launcher -PrefixArgs @($verFlag)
            if ($hit) { return $hit }
        }
    }

    # 2. Try all python/python3 executables on PATH excluding WindowsApps store alias
    foreach ($name in @("python", "python3")) {
        $cmds = @(Get-Command $name -All -ErrorAction SilentlyContinue)
        foreach ($c in $cmds) {
            if ($c.CommandType -ne "Application") { continue }
            if ($c.Source -match "(?i)\\WindowsApps\\") { continue }
            $hit = Test-RealPythonCandidate -Exe $c.Source -PrefixArgs @()
            if ($hit) { return $hit }
        }
    }

    # 3. Direct lookup in standard per-user / system Python directories
    $knownDirs = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python310\python.exe"),
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:ProgramFiles "Python311\python.exe"),
        (Join-Path $env:ProgramFiles "Python310\python.exe"),
        "C:\Python312\python.exe",
        "C:\Python311\python.exe",
        "C:\Python310\python.exe"
    )
    foreach ($kp in $knownDirs) {
        if ($kp -and (Test-Path $kp)) {
            $hit = Test-RealPythonCandidate -Exe $kp -PrefixArgs @()
            if ($hit) { return $hit }
        }
    }

    return $null
}

function Resolve-ToolExecutable([string[]]$Names, [string[]]$FallbackPaths) {
    foreach ($n in $Names) {
        $cmds = @(Get-Command $n -All -ErrorAction SilentlyContinue)
        foreach ($c in $cmds) {
            if ($c.Source -and ($c.Source -notmatch "(?i)\\WindowsApps\\") -and (Test-Path $c.Source)) {
                return $c.Source
            }
        }
    }
    foreach ($fp in $FallbackPaths) {
        if ($fp -and (Test-Path $fp)) {
            return $fp
        }
    }
    return $null
}

function Install-WingetPackage([string]$ToolName, [string]$WingetId) {
    Write-Step "WINGET" "Installing missing dependency: $ToolName ($WingetId)..." "Yellow"
    $wingetCmd = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $wingetCmd) {
        throw "$ToolName is missing and 'winget' was not found. Install Windows App Installer or install $ToolName ($WingetId) manually, then re-run."
    }

    $wingetArgs = @(
        "install",
        "-e",
        "--id", $WingetId,
        "--accept-source-agreements",
        "--accept-package-agreements"
    )
    $res = Invoke-NativeLines -Exe $wingetCmd.Source -NativeArgs $wingetArgs
    Update-SessionPath

    # 0 = installed; -1978335189 (0x8A15002B) = already installed with no upgrade
    if ($res.Code -ne 0 -and $res.Code -ne -1978335189) {
        Write-Step "WARN" "winget exited with code $($res.Code) for $WingetId; verifying binary availability..." "Yellow"
    }
}

function Resolve-NodeMajor([string]$NodeExe) {
    if ([string]::IsNullOrWhiteSpace($NodeExe)) { return 0 }
    $res = Invoke-NativeLines -Exe $NodeExe -NativeArgs @("-v")
    if ($res.Code -eq 0 -and $res.Lines.Count -gt 0) {
        $raw = "$($res.Lines[0])".Trim().TrimStart("v")
        if ($raw -match "^(\d+)\.") {
            return [int]$matches[1]
        }
    }
    return 0
}

function Sync-DirectoryPreservingState([string]$SourceDir, [string]$DestDir) {
    if (-not (Test-Path $DestDir)) {
        New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    }

    $skipExact = @(".venv", "node_modules")
    $items = @(Get-ChildItem -Path $SourceDir -Force)
    foreach ($item in $items) {
        $name = $item.Name
        if ($skipExact -contains $name) {
            continue
        }
        $targetPath = Join-Path $DestDir $name

        if ($name -eq ".env") {
            if (Test-Path $targetPath) {
                Write-Step "KEEP" "Preserving existing .env during update." "Gray"
                continue
            }
            Copy-Item -Path $item.FullName -Destination $targetPath -Force
            continue
        }

        if ($name -eq "output") {
            if (-not (Test-Path $targetPath)) {
                Copy-Item -Path $item.FullName -Destination $targetPath -Recurse -Force
            } else {
                Write-Step "KEEP" "Preserving existing output/ directory during update." "Gray"
            }
            continue
        }

        if ($item.PSIsContainer) {
            if (-not (Test-Path $targetPath)) {
                New-Item -ItemType Directory -Force -Path $targetPath | Out-Null
            }
            Sync-DirectoryPreservingState -SourceDir $item.FullName -DestDir $targetPath
        } else {
            Copy-Item -Path $item.FullName -Destination $targetPath -Force
        }
    }
}

function Set-EnvFileKeyIfMissingOrForced([string]$EnvFilePath, [string]$Key, [string]$Value, [bool]$OverwriteExisting) {
    $lines = @()
    if (Test-Path $EnvFilePath) {
        $lines = @(Get-Content -Path $EnvFilePath -Encoding UTF8)
    }
    $pattern = "^\s*$([regex]::Escape($Key))\s*=(.*)$"
    $foundIdx = -1
    $hasNonEmpty = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $pattern) {
            $foundIdx = $i
            if (-not [string]::IsNullOrWhiteSpace($matches[1])) {
                $hasNonEmpty = $true
            }
            break
        }
    }
    if ($foundIdx -ge 0) {
        if ($OverwriteExisting -or (-not $hasNonEmpty)) {
            $lines[$foundIdx] = "$Key=$Value"
            [System.IO.File]::WriteAllLines($EnvFilePath, $lines, [System.Text.UTF8Encoding]::new($false))
        }
    } else {
        $lines += "$Key=$Value"
        [System.IO.File]::WriteAllLines($EnvFilePath, $lines, [System.Text.UTF8Encoding]::new($false))
    }
}

function Get-EnvFileKey([string]$EnvFilePath, [string]$Key) {
    if (-not (Test-Path $EnvFilePath)) { return "" }
    $pattern = "^\s*$([regex]::Escape($Key))\s*=\s*(.*)$"
    foreach ($line in (Get-Content -Path $EnvFilePath -Encoding UTF8)) {
        if ($line -match $pattern) {
            return $matches[1].Trim()
        }
    }
    return ""
}

# ==============================================================================
# Main Setup Flow
# ==============================================================================

$InstallDir = Resolve-TargetInstallDir $InstallDir

Write-Header "ClipHavoc Windows Setup & Launcher"
Write-Step "INFO" "Target install directory: $InstallDir" "Gray"

# ------------------------------------------------------------------
# 1. Auto-Check & Install Missing Dependencies via winget
# ------------------------------------------------------------------
Write-Step "1/7" "Checking prerequisites (Python 3.12, Node.js LTS, FFmpeg, Git)..."

# 1a. Git
$gitFallback = @(
    (Join-Path $env:ProgramFiles "Git\cmd\git.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Git\cmd\git.exe")
)
$gitExe = Resolve-ToolExecutable -Names @("git") -FallbackPaths $gitFallback
if (-not $gitExe) {
    Install-WingetPackage -ToolName "Git" -WingetId "Git.Git"
    $gitExe = Resolve-ToolExecutable -Names @("git") -FallbackPaths $gitFallback
    if (-not $gitExe) {
        throw "Git.Git was not found after installation attempt. Reopen terminal or install Git for Windows and re-run."
    }
}
Write-Step "OK" "Git detected: $gitExe" "Green"

# 1b. Python (3.10 - 3.12, avoiding WindowsApps store alias)
$pyInfo = Resolve-CompatiblePython
if (-not $pyInfo) {
    Install-WingetPackage -ToolName "Python 3.12" -WingetId "Python.Python.3.12"
    $pyInfo = Resolve-CompatiblePython
    if (-not $pyInfo) {
        throw "Python 3.10 - 3.12 (real install, non-WindowsApps) is required. Install Python.Python.3.12 and re-run."
    }
}
Write-Step "OK" "Python detected: $($pyInfo.Display) -> $($pyInfo.ExePath)" "Green"

# 1c. Node.js LTS (>= 18) + npm.cmd / npx.cmd
$nodeFallback = @((Join-Path $env:ProgramFiles "nodejs\node.exe"))
$nodeExe = Resolve-ToolExecutable -Names @("node") -FallbackPaths $nodeFallback
$nodeMajor = Resolve-NodeMajor $nodeExe
if ($nodeMajor -lt 18) {
    Install-WingetPackage -ToolName "Node.js LTS" -WingetId "OpenJS.NodeJS.LTS"
    $nodeExe = Resolve-ToolExecutable -Names @("node") -FallbackPaths $nodeFallback
    $nodeMajor = Resolve-NodeMajor $nodeExe
    if ($nodeMajor -lt 18) {
        throw "Node.js >= 18 is required. Install OpenJS.NodeJS.LTS and re-run."
    }
}
$npmExe = Resolve-ToolExecutable -Names @("npm.cmd", "npm") -FallbackPaths @((Join-Path $env:ProgramFiles "nodejs\npm.cmd"))
$npxExe = Resolve-ToolExecutable -Names @("npx.cmd", "npx") -FallbackPaths @((Join-Path $env:ProgramFiles "nodejs\npx.cmd"))
if (-not $npmExe -or -not $npxExe) {
    throw "npm.cmd / npx.cmd not found on PATH after Node.js check."
}
Write-Step "OK" "Node.js v$nodeMajor detected: $nodeExe" "Green"

# 1d. FFmpeg
$ffmpegFallback = @(
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\ffmpeg.exe"),
    "C:\ffmpeg\bin\ffmpeg.exe"
)
$ffmpegExe = Resolve-ToolExecutable -Names @("ffmpeg") -FallbackPaths $ffmpegFallback
if (-not $ffmpegExe) {
    Install-WingetPackage -ToolName "FFmpeg" -WingetId "Gyan.FFmpeg"
    $ffmpegExe = Resolve-ToolExecutable -Names @("ffmpeg") -FallbackPaths $ffmpegFallback
    if (-not $ffmpegExe) {
        throw "FFmpeg is required on PATH. Install Gyan.FFmpeg, restart terminal, and re-run."
    }
}
Write-Step "OK" "FFmpeg detected: $ffmpegExe" "Green"

# ------------------------------------------------------------------
# 2. Fetch or Update Repository Files (preserving .env & output/)
# ------------------------------------------------------------------
Write-Step "2/7" "Preparing ClipHavoc application files..."

if (-not [string]::IsNullOrWhiteSpace($ZipUrl)) {
    Write-Step "FETCH" "Downloading archive from ZipUrl..."
    $stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("cliphavoc_zip_" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $stageRoot | Out-Null
    try {
        $zipPath = Join-Path $stageRoot "source.zip"
        $extractDir = Join-Path $stageRoot "extracted"
        $headers = @{ "User-Agent" = "ClipHavoc-Setup" }
        if (-not [string]::IsNullOrWhiteSpace($Token)) {
            $headers["Authorization"] = "Bearer $Token"
        }
        try {
            Invoke-WebRequest -Uri $ZipUrl -OutFile $zipPath -Headers $headers -UseBasicParsing
        } catch {
            $errMsg = "$($_.Exception.Message)"
            if (-not [string]::IsNullOrEmpty($Token)) {
                $errMsg = $errMsg.Replace($Token, "***")
            }
            throw "Failed to download ZipUrl: $errMsg"
        }

        Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
        $sourceRoot = $null
        if (Test-ClipHavocCheckout $extractDir) {
            $sourceRoot = $extractDir
        } else {
            $subDirs = @(Get-ChildItem -Path $extractDir -Directory)
            foreach ($sd in $subDirs) {
                if (Test-ClipHavocCheckout $sd.FullName) {
                    $sourceRoot = $sd.FullName
                    break
                }
            }
        }
        if (-not $sourceRoot) {
            throw "Extracted zip archive does not appear to contain ClipHavoc (missing workflow\studio_server.py or requirements.txt)."
        }

        Sync-DirectoryPreservingState -SourceDir $sourceRoot -DestDir $InstallDir
        Write-Step "OK" "Synced archive contents into $InstallDir (.env and output/ preserved)." "Green"
    } finally {
        if (Test-Path $stageRoot) {
            Remove-Item -Path $stageRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
} elseif (-not [string]::IsNullOrWhiteSpace($RepoUrl)) {
    $gitInstalled = Test-Path (Join-Path $InstallDir ".git")
    $gitAuthArgs = @()
    if (-not [string]::IsNullOrWhiteSpace($Token)) {
        $gitAuthArgs = @("-c", "http.extraHeader=Authorization: Bearer $Token")
    }

    if ($gitInstalled) {
        Write-Step "GIT" "Updating existing checkout at $InstallDir (preserving .env and output/)..."
        $pullArgs = @($gitAuthArgs) + @("-C", $InstallDir, "pull", "--ff-only")
        $pullRes = Invoke-NativeLines -Exe $gitExe -NativeArgs $pullArgs -SecretToMask $Token
        if ($pullRes.Code -ne 0) {
            Write-Step "WARN" "git pull --ff-only returned code $($pullRes.Code); continuing with current working tree." "Yellow"
        } else {
            Write-Step "OK" "Repository updated cleanly via git pull." "Green"
        }
    } else {
        $hasExistingItems = (Test-Path $InstallDir) -and (@(Get-ChildItem -Path $InstallDir -Force).Count -gt 0)
        if (-not $hasExistingItems) {
            $parentDir = Split-Path -Parent $InstallDir
            if ($parentDir -and (-not (Test-Path $parentDir))) {
                New-Item -ItemType Directory -Force -Path $parentDir | Out-Null
            }
            Write-Step "GIT" "Cloning repository into $InstallDir..."
            $cloneArgs = @($gitAuthArgs) + @("clone", $RepoUrl, $InstallDir)
            $cloneRes = Invoke-NativeLines -Exe $gitExe -NativeArgs $cloneArgs -SecretToMask $Token
            if ($cloneRes.Code -ne 0) {
                $detail = ($cloneRes.Lines | Select-Object -Last 5) -join " | "
                throw "git clone failed (exit $($cloneRes.Code)): $detail"
            }
            Write-Step "OK" "Repository cloned into $InstallDir." "Green"
        } else {
            Write-Step "GIT" "Cloning into staging folder to preserve existing .env and output/..."
            $stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("cliphavoc_git_" + [Guid]::NewGuid().ToString("N"))
            New-Item -ItemType Directory -Force -Path $stageRoot | Out-Null
            try {
                $stageRepo = Join-Path $stageRoot "repo"
                $cloneArgs = @($gitAuthArgs) + @("clone", $RepoUrl, $stageRepo)
                $cloneRes = Invoke-NativeLines -Exe $gitExe -NativeArgs $cloneArgs -SecretToMask $Token
                if ($cloneRes.Code -ne 0) {
                    $detail = ($cloneRes.Lines | Select-Object -Last 5) -join " | "
                    throw "git clone failed (exit $($cloneRes.Code)): $detail"
                }
                Sync-DirectoryPreservingState -SourceDir $stageRepo -DestDir $InstallDir
                Write-Step "OK" "Repository synced into $InstallDir (.env and output/ preserved)." "Green"
            } finally {
                if (Test-Path $stageRoot) {
                    Remove-Item -Path $stageRoot -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }
    }
} elseif (-not (Test-ClipHavocCheckout $InstallDir)) {
    throw "ClipHavoc source files were not found at '$InstallDir'. Run from a ClipHavoc checkout or pass -ZipUrl or -RepoUrl (with -Token for private repos)."
} else {
    Write-Step "OK" "Using existing ClipHavoc checkout at $InstallDir." "Green"
}

Set-Location $InstallDir

# ------------------------------------------------------------------
# 3. Prepare .env & AI Cache Directories (Preserving Existing .env)
# ------------------------------------------------------------------
Write-Step "3/7" "Configuring .env and AI model cache..."

$envExamplePath = Join-Path $InstallDir ".env.example"
$envPath = Join-Path $InstallDir ".env"
$envAlreadyExists = Test-Path $envPath

if (-not $envAlreadyExists) {
    if (Test-Path $envExamplePath) {
        Copy-Item -Path $envExamplePath -Destination $envPath
        Write-Step "OK" "Created .env from .env.example." "Green"
    } else {
        New-Item -ItemType File -Path $envPath -Force | Out-Null
        Write-Step "WARN" ".env.example missing; created blank .env." "Yellow"
    }
} else {
    Write-Step "KEEP" "Existing .env preserved." "Gray"
}

$forceCacheUpdate = -not [string]::IsNullOrWhiteSpace($CacheRoot)
$existingHfHome = Get-EnvFileKey -EnvFilePath $envPath -Key "HF_HOME"
$existingTorchHome = Get-EnvFileKey -EnvFilePath $envPath -Key "TORCH_HOME"

if ($forceCacheUpdate) {
    $hfCacheDir = Join-Path $CacheRoot "huggingface"
    $torchCacheDir = Join-Path $CacheRoot "torch"
} else {
    $defaultCacheBase = if (Test-Path "D:\") { "D:\ai-cache" } else { Join-Path $InstallDir "ai-cache" }
    $hfCacheDir = if (-not [string]::IsNullOrWhiteSpace($existingHfHome)) { $existingHfHome } else { Join-Path $defaultCacheBase "huggingface" }
    $torchCacheDir = if (-not [string]::IsNullOrWhiteSpace($existingTorchHome)) { $existingTorchHome } else { Join-Path $defaultCacheBase "torch" }
}

New-Item -ItemType Directory -Force -Path $hfCacheDir | Out-Null
New-Item -ItemType Directory -Force -Path $torchCacheDir | Out-Null
$env:HF_HOME = $hfCacheDir
$env:TORCH_HOME = $torchCacheDir

Set-EnvFileKeyIfMissingOrForced -EnvFilePath $envPath -Key "HF_HOME" -Value $hfCacheDir -OverwriteExisting $forceCacheUpdate
Set-EnvFileKeyIfMissingOrForced -EnvFilePath $envPath -Key "TORCH_HOME" -Value $torchCacheDir -OverwriteExisting $forceCacheUpdate

if ($SetUserEnv) {
    [Environment]::SetEnvironmentVariable("HF_HOME", $hfCacheDir, "User")
    [Environment]::SetEnvironmentVariable("TORCH_HOME", $torchCacheDir, "User")
}
Write-Step "OK" "AI cache ready: HF_HOME=$hfCacheDir | TORCH_HOME=$torchCacheDir" "Green"

# Ensure output/ directory exists
New-Item -ItemType Directory -Force -Path (Join-Path $InstallDir "output") | Out-Null

# ------------------------------------------------------------------
# 4. Create Python .venv, Install requirements.txt & NVIDIA CUDA Deps
# ------------------------------------------------------------------
Write-Step "4/7" "Setting up Python virtual environment (.venv)..."

$venvDir = Join-Path $InstallDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    & $pyInfo.ExePath -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create Python virtual environment at $venvDir." }
}

Write-Step "PIP" "Upgrading pip and installing requirements.txt..."
& $venvPython -m pip install --upgrade pip --no-cache-dir
if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip inside .venv." }

& $venvPython -m pip install --no-cache-dir -r (Join-Path $InstallDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Failed to install requirements.txt inside .venv." }

if ($SkipGpu) {
    Write-Step "SKIP" "Skipping NVIDIA CUDA packages (-SkipGpu)." "Yellow"
} else {
    $nvidiaSmiExe = Resolve-ToolExecutable -Names @("nvidia-smi") -FallbackPaths @(
        (Join-Path $env:WINDIR "System32\nvidia-smi.exe"),
        (Join-Path $env:ProgramFiles "NVIDIA Corporation\NVSMI\nvidia-smi.exe")
    )
    $hasGpu = $false
    if ($nvidiaSmiExe) {
        $gpuRes = Invoke-NativeLines -Exe $nvidiaSmiExe -NativeArgs @("--query-gpu=name,memory.total", "--format=csv,noheader")
        if ($gpuRes.Code -eq 0 -and $gpuRes.Lines.Count -gt 0 -and (-not [string]::IsNullOrWhiteSpace("$($gpuRes.Lines[0])"))) {
            $hasGpu = $true
            $gpuLabel = "$($gpuRes.Lines[0])".Trim()
            Write-Step "GPU" "NVIDIA GPU detected: $gpuLabel -> installing CUDA 12 runtime wheels..." "Green"
            & $venvPython -m pip install --no-cache-dir "nvidia-cublas-cu12" "nvidia-cudnn-cu12==9.*"
            if ($LASTEXITCODE -ne 0) {
                throw "Failed installing nvidia-cublas-cu12 / nvidia-cudnn-cu12==9.* into .venv."
            }
        }
    }
    if (-not $hasGpu) {
        Write-Step "INFO" "No active NVIDIA GPU detected via nvidia-smi -> running in CPU fallback mode." "Yellow"
    }
}
Write-Step "OK" "Python .venv packages ready." "Green"

# ------------------------------------------------------------------
# 5. Remotion & Studio Node Dependencies + Production Build
# ------------------------------------------------------------------
Write-Step "5/7" "Installing Remotion & Studio dependencies and building UI..."

$remotionDir = Join-Path $InstallDir "remotion"
Push-Location $remotionDir
try {
    Write-Step "NPM" "Running npm.cmd ci in remotion/..."
    $remCi = Invoke-NativeLines -Exe $npmExe -NativeArgs @("ci")
    $remCi.Lines | ForEach-Object { Write-Host $_ }
    if ($remCi.Code -ne 0) { throw "npm.cmd ci failed in remotion/ (exit $($remCi.Code))." }

    Write-Step "BROWSER" "Ensuring Remotion Chromium Headless Shell..."
    $remBrowser = Invoke-NativeLines -Exe $npxExe -NativeArgs @("remotion", "browser", "ensure")
    $remBrowser.Lines | ForEach-Object { Write-Host $_ }
    if ($remBrowser.Code -ne 0) { throw "npx.cmd remotion browser ensure failed in remotion/ (exit $($remBrowser.Code))." }
} finally {
    Pop-Location
}

$studioDir = Join-Path $InstallDir "studio"
Push-Location $studioDir
try {
    Write-Step "NPM" "Running npm.cmd ci in studio/..."
    $stuCi = Invoke-NativeLines -Exe $npmExe -NativeArgs @("ci")
    $stuCi.Lines | ForEach-Object { Write-Host $_ }
    if ($stuCi.Code -ne 0) { throw "npm.cmd ci failed in studio/ (exit $($stuCi.Code))." }

    Write-Step "BUILD" "Building Studio production bundle (npm.cmd run build)..."
    $stuBuild = Invoke-NativeLines -Exe $npmExe -NativeArgs @("run", "build")
    $stuBuild.Lines | ForEach-Object { Write-Host $_ }
    if ($stuBuild.Code -ne 0) { throw "npm.cmd run build failed in studio/ (exit $($stuBuild.Code))." }
} finally {
    Pop-Location
}
Write-Step "OK" "Remotion and Studio built cleanly." "Green"

# ------------------------------------------------------------------
# 6. Desktop Shortcut (ClipHavoc Studio.lnk)
# ------------------------------------------------------------------
Write-Step "6/7" "Desktop shortcut configuration..."
if ($NoShortcut) {
    Write-Step "SKIP" "Skipping Desktop shortcut (-NoShortcut)." "Yellow"
} else {
    try {
        $desktopDir = [Environment]::GetFolderPath("Desktop")
        if ($desktopDir -and (Test-Path $desktopDir)) {
            $shortcutPath = Join-Path $desktopDir "ClipHavoc Studio.lnk"
            $startBat = Join-Path $InstallDir "ClipHavoc-Start.bat"
            $wsh = New-Object -ComObject WScript.Shell
            $sc = $wsh.CreateShortcut($shortcutPath)
            if (Test-Path $startBat) {
                $sc.TargetPath = $startBat
                $sc.Arguments = ""
            } else {
                $sc.TargetPath = $venvPython
                $sc.Arguments = "`"$(Join-Path $InstallDir 'workflow\studio_server.py')`""
            }
            $sc.WorkingDirectory = $InstallDir
            $sc.Description = "Launch ClipHavoc Studio Server and Web UI"
            $sc.Save()
            Write-Step "OK" "Desktop shortcut created: $shortcutPath" "Green"
        } else {
            Write-Step "WARN" "Desktop folder path could not be resolved; shortcut skipped." "Yellow"
        }
    } catch {
        Write-Step "WARN" "Could not create Desktop shortcut (non-fatal): $_" "Yellow"
    }
}

# ------------------------------------------------------------------
# 7. Start Studio Server & Open Browser on Health Check
# ------------------------------------------------------------------
Write-Step "7/7" "Studio launch..."
$studioUrl = "http://127.0.0.1:8787"
$healthUrl = "$studioUrl/api/health"

if ($NoStart) {
    Write-Step "SKIP" "Skipping server launch (-NoStart)." "Yellow"
} else {
    $alreadyUp = $false
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri $healthUrl -TimeoutSec 2
        if ($resp.StatusCode -eq 200) { $alreadyUp = $true }
    } catch {
        $alreadyUp = $false
    }

    if ($alreadyUp) {
        Write-Step "OK" "Studio server already running at $studioUrl. Opening browser..." "Green"
        Start-Process $studioUrl
    } else {
        $serverScript = Join-Path $InstallDir "workflow\studio_server.py"
        if (-not (Test-Path $serverScript)) {
            throw "Studio server script missing at $serverScript."
        }
        Write-Step "START" "Starting ClipHavoc Studio server in background..."
        $serverProc = Start-Process -FilePath $venvPython -ArgumentList @("`"$serverScript`"") -WorkingDirectory $InstallDir -PassThru

        $ready = $false
        for ($i = 0; $i -lt 45; $i++) {
            if ($serverProc.HasExited) {
                throw "Studio server process exited early with exit code $($serverProc.ExitCode)."
            }
            try {
                $resp = Invoke-WebRequest -UseBasicParsing -Uri $healthUrl -TimeoutSec 2
                if ($resp.StatusCode -eq 200) {
                    $ready = $true
                    break
                }
            } catch {
                # wait for startup
            }
            Start-Sleep -Seconds 1
        }

        if ($ready) {
            Write-Step "OK" "Studio health check passed! Opening $studioUrl..." "Green"
            Start-Process $studioUrl
        } else {
            Write-Step "WARN" "Studio server did not respond on $healthUrl within 45s. Run ClipHavoc-Start.bat to inspect logs." "Yellow"
        }
    }
}

Write-Header "ClipHavoc Setup Complete!"
Write-Host "  Install directory : $InstallDir" -ForegroundColor White
Write-Host "  Config file (.env): $envPath" -ForegroundColor White
Write-Host "  Studio URL        : $studioUrl" -ForegroundColor White
Write-Host ""

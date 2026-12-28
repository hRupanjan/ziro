<#
.SYNOPSIS
  Ziro installer for Windows.

.DESCRIPTION
  Installs ziro into a versioned environment and puts a `ziro` shim on your user
  PATH. Needs nothing but Python 3.11.9 to 3.14; no pipx, no uv, no admin rights.

    iwr -useb https://ziro-agent.com/install.ps1 | iex

  Each release lives in its own environment under ~/.ziro/versions/<version>,
  and a one-line `current` file selects the live one. The shim reads that file
  on every launch, so `ziro upgrade` never writes to anything that is running:
  it builds the new version beside the old one and replaces the pointer. See
  ziro/core/install_layout.py.

  Served as a static asset by the web app (apps/web), which is why it lives in
  its public/ directory. It is the ONLY copy in the repo: edit it here and it
  ships on the next deploy.

  To run it straight from a checkout:  .\apps\web\public\install.ps1

.PARAMETER Version
  Install a specific version instead of the latest.

.PARAMETER TestPyPI
  Try a test build from TestPyPI, before its release.

.PARAMETER Uninstall
  Remove the install and its shims. Settings and data are kept.

.PARAMETER NoModifyPath
  Install without touching your PATH. The script prints the directory to add.

.NOTES
  When piped to Invoke-Expression there is no way to pass parameters, so every
  option also reads an environment variable: ZIRO_VERSION, ZIRO_TESTPYPI, ZIRO_UNINSTALL,
  ZIRO_NO_MODIFY_PATH, ZIRO_HOME, ZIRO_BIN_DIR, ZIRO_INDEX_URL,
  ZIRO_EXTRA_INDEX, ZIRO_PYTHON.

  ZIRO_INDEX_URL (default https://pypi.org/simple/) serves only ziro and
  ziro-core: its /ziro/ and /ziro-core/ pages are passed as --find-links.
  ZIRO_EXTRA_INDEX (default https://pypi.org/simple/) is the sole index, so
  every dependency comes from it. A private mirror must be set as both.
#>

param(
    [string] $Version,
    [switch] $TestPyPI,
    [switch] $Uninstall,
    [switch] $NoModifyPath
)

$ErrorActionPreference = 'Stop'

# Parameters win; environment variables are the fallback for the piped case.
if (-not $Version)      { $Version = $env:ZIRO_VERSION }
if (-not $TestPyPI)     { $TestPyPI = [bool]$env:ZIRO_TESTPYPI }
if (-not $Uninstall)    { $Uninstall = [bool]$env:ZIRO_UNINSTALL }
if (-not $NoModifyPath) { $NoModifyPath = [bool]$env:ZIRO_NO_MODIFY_PATH }

$ZiroHome   = if ($env:ZIRO_HOME)        { $env:ZIRO_HOME }        else { Join-Path $env:USERPROFILE '.ziro' }
$BinDir     = if ($env:ZIRO_BIN_DIR)     { $env:ZIRO_BIN_DIR }     else { Join-Path $env:LOCALAPPDATA 'Programs\ziro\bin' }
$IndexUrl   = if ($env:ZIRO_INDEX_URL)   { $env:ZIRO_INDEX_URL }   else { 'https://pypi.org/simple/' }
if ($TestPyPI) { $IndexUrl = 'https://test.pypi.org/simple/' }
$ExtraIndex = if ($env:ZIRO_EXTRA_INDEX) { $env:ZIRO_EXTRA_INDEX } else { 'https://pypi.org/simple/' }

$VersionsDir = Join-Path $ZiroHome 'versions'
$StagingDir  = Join-Path $VersionsDir '.staging'
$ToolsDir    = Join-Path $ZiroHome 'tools'
$CurrentFile = Join-Path $ZiroHome 'current'
$PrevFile    = Join-Path $ZiroHome 'previous'
# The pre-versioning layout: one environment, shims hardcoded to it.
$LegacyVenv  = Join-Path $ZiroHome 'venv'
$MinPy       = [version]'3.11.9'
$MaxPy       = [version]'3.14'
# Entry points from pyproject [project.scripts]. `ziro` is the one users type.
$Shims       = @('ziro', 'ziro-once', 'manage-agents')

function Write-Step { param([string] $Message) Write-Host "==> " -ForegroundColor Green -NoNewline; Write-Host $Message }
function Write-Warn { param([string] $Message) Write-Host "warning: " -ForegroundColor Yellow -NoNewline; Write-Host $Message }
function Stop-With  { param([string] $Message) Write-Host "error: " -ForegroundColor Red -NoNewline; Write-Host $Message; exit 1 }

function Read-Pointer {
    param([string] $Path)
    if (Test-Path $Path) { return (Get-Content $Path -Raw).Trim() }
    return $null
}

# The shim resolves the live version at run time, so an upgrade only rewrites
# `current` and never this file. That matters: cmd.exe reads a .cmd by byte
# offset while it runs, and replacing one mid-run resumes it inside the new text.
function Get-ShimBody {
    param([string] $Name)
    $lines = @(
        '@echo off',
        'setlocal',
        "set `"ZIRO_ROOT=$ZiroHome`"",
        'if not exist "%ZIRO_ROOT%\current" goto :broken',
        'set /p ZIRO_VER=<"%ZIRO_ROOT%\current"',
        "set `"ZIRO_EXE=%ZIRO_ROOT%\versions\%ZIRO_VER%\Scripts\$Name.exe`"",
        'if not exist "%ZIRO_EXE%" goto :broken',
        '"%ZIRO_EXE%" %*',
        'endlocal & exit /b %errorlevel%',
        ':broken',
        'echo ziro is not installed correctly: no usable version under "%ZIRO_ROOT%\versions".>&2',
        'echo Reinstall with: iwr -useb https://ziro-agent.com/install.ps1 ^| iex>&2',
        'endlocal & exit /b 1'
    )
    return ($lines -join "`r`n") + "`r`n"
}

function Remove-Ziro {
    Write-Step "Removing shims from $BinDir"
    foreach ($name in $Shims) {
        $cmd = Join-Path $BinDir "$name.cmd"
        if (Test-Path $cmd) {
            # Only remove a shim that points into our install. Never touch an
            # unrelated file that happens to share the name.
            $body = Get-Content $cmd -Raw
            if (($body -like "*$ZiroHome*") -or ($body -like '*ZIRO_ROOT*')) {
                Remove-Item $cmd -Force
                Write-Host "    removed $cmd"
            } else {
                Write-Warn "left $cmd alone: it does not point at $ZiroHome"
            }
        }
    }

    foreach ($dir in @($VersionsDir, $ToolsDir, $LegacyVenv)) {
        if (Test-Path $dir) {
            Write-Step "Removing $dir"
            try {
                Remove-Item $dir -Recurse -Force
            } catch {
                Write-Warn "could not remove $dir. Close any running ziro and delete it yourself."
            }
        }
    }
    foreach ($f in @($CurrentFile, $PrevFile)) {
        if (Test-Path $f) { Remove-Item $f -Force }
    }

    Write-Host ""
    Write-Host "Uninstalled." -ForegroundColor Green
    # Config, memories, and threads are deliberately kept. Losing a user's
    # conversation history to an uninstall would be unrecoverable.
    if (Test-Path $ZiroHome) {
        Write-Host "Your settings and data are still in $ZiroHome." -ForegroundColor DarkGray
        Write-Host "Delete it yourself if you want them gone." -ForegroundColor DarkGray
    }
}

# Return the path of the first interpreter from $MinPy to $MaxPy, or $null. On
# anything newer, pip would quietly pick an ancient ziro with no declared limit.
function Find-Python {
    $candidates = @()
    if ($env:ZIRO_PYTHON) { $candidates += $env:ZIRO_PYTHON }
    # The py launcher is the reliable way to reach a specific version on Windows.
    foreach ($v in '3.14', '3.13', '3.12', '3.11') {
        $py = Get-Command 'py' -ErrorAction SilentlyContinue
        if ($py) { $candidates += "$($py.Source)|-$v" }
    }
    $candidates += 'python', 'python3'

    foreach ($entry in $candidates) {
        $exe, $arg = $entry -split '\|', 2
        $cmd = Get-Command $exe -ErrorAction SilentlyContinue
        if (-not $cmd -and -not (Test-Path $exe)) { continue }
        $exePath = if ($cmd) { $cmd.Source } else { $exe }

        $argv = @()
        if ($arg) { $argv += $arg }
        $argv += @('-c', 'import sys; print(sys.executable) if (3,11,9) <= sys.version_info < (3,15) else sys.exit(1)')

        try {
            $found = & $exePath @argv 2>$null
            if ($LASTEXITCODE -eq 0 -and $found) { return $found.Trim() }
        } catch {
            continue
        }
    }
    return $null
}

if ($Uninstall) { Remove-Ziro; exit 0 }

Write-Host ""
Write-Host "  Ziro" -ForegroundColor Green -NoNewline
Write-Host " installer"
Write-Host ""

Write-Step "Looking for Python $MinPy to $MaxPy"
$python = Find-Python
if (-not $python) {
    Stop-With @"
no Python $MinPy to $MaxPy found. Newer versions do not work yet.
  Install it from https://www.python.org/downloads/ or run: winget install Python.Python.3.13
  Then run this script again. Set `$env:ZIRO_PYTHON to force a specific interpreter.
"@
}
$pyVersion = & $python -c 'import platform; print(platform.python_version())'
Write-Host "    $python ($pyVersion)"

# Build in a staging directory and rename it into place once the version is
# known. Nothing under versions/ is ever a partial install, and asking for the
# latest release does not require resolving its number up front.
Write-Step "Building the environment"
New-Item -ItemType Directory -Force -Path $VersionsDir | Out-Null
if (Test-Path $StagingDir) { Remove-Item $StagingDir -Recurse -Force }
& $python -m venv $StagingDir
if ($LASTEXITCODE -ne 0) { Stop-With "could not create a virtual environment in $StagingDir" }

$StagingPy = Join-Path $StagingDir 'Scripts\python.exe'
if (-not (Test-Path $StagingPy)) { Stop-With "the environment looks broken: no interpreter at $StagingPy" }

Write-Step "Installing ziro"
# A pinned version pins ziro-core too: the ziro wheel requires it unversioned,
# so the resolver would otherwise pair it with the newest one on either index.
$spec = if ($Version) { @("ziro==$Version", "ziro-core==$Version") } else { @('ziro') }

& $StagingPy -m pip install --upgrade --quiet --disable-pip-version-check pip
if ($LASTEXITCODE -ne 0) { Write-Warn "could not upgrade pip in the environment; continuing" }

# ZIRO_INDEX_URL contributes just our two project pages, never a full index: with
# -TestPyPI that would let anyone who squats a dependency name there (TestPyPI uploads
# are unreviewed) win the resolve with a higher version. This matches what
# `ziro upgrade` does (ziro_cli/cli/upgrade.py).
$own = $IndexUrl.TrimEnd('/')
$IndexArgs = @('--index-url', $ExtraIndex,
               '--find-links', "$own/ziro/", '--find-links', "$own/ziro-core/")
& $StagingPy -m pip install --disable-pip-version-check @IndexArgs $spec
if ($LASTEXITCODE -ne 0) {
    Remove-Item $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    Stop-With "pip could not install $spec"
}

# Quote style matters here: Windows PowerShell 5.1 strips double quotes out of a
# native command's arguments, so python received version(ziro) and died with a
# NameError. Keep the Python string in SINGLE quotes inside a double-quoted
# PowerShell string, which survives both 5.1 and pwsh 7+.
$installed = & $StagingPy -c "from importlib.metadata import version; print(version('ziro'))"
if ($LASTEXITCODE -ne 0 -or -not $installed) {
    Remove-Item $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    Stop-With "ziro was not importable after install"
}
$installed = $installed.Trim()

$TargetDir = Join-Path $VersionsDir $installed
if (Test-Path $TargetDir) { Remove-Item $TargetDir -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path $TargetDir) {
    Remove-Item $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    Stop-With "ziro $installed is in use and cannot be replaced. Close any running ziro and retry."
}
Move-Item $StagingDir $TargetDir

# A venv is not relocatable: pip baked the staging interpreter path into every
# console-script .exe, and the rename above orphaned it (the launcher would die
# with "Unable to create process using ...\.staging\Scripts\python.exe").
# Reinstalling ziro from inside the moved environment regenerates those launchers
# with the final path. --no-deps leaves the ~1.2 GB of dependencies we already
# installed untouched, so this refetches only the small ziro wheel.
$TargetPy = Join-Path $TargetDir 'Scripts\python.exe'
& $TargetPy -m pip install --force-reinstall --no-deps --quiet --disable-pip-version-check `
    @IndexArgs "ziro==$installed"
if ($LASTEXITCODE -ne 0) { Stop-With "could not finalize the install in $TargetDir" }

if (-not (Test-Path (Join-Path $TargetDir 'Scripts\ziro.exe'))) {
    Stop-With "the install left no ziro entry point in $TargetDir"
}

Write-Step "Pointing ziro at $installed"
$live = Read-Pointer $CurrentFile
if ($live -and $live -ne $installed) { Set-Content -Path $PrevFile -Value $live -Encoding ASCII -NoNewline }
Set-Content -Path $CurrentFile -Value $installed -Encoding ASCII -NoNewline

# Keep the live version and one rollback target. Anything still running holds
# its files open, so a failure here is left for the next install.
$keep = @($installed, (Read-Pointer $PrevFile)) | Where-Object { $_ }
Get-ChildItem $VersionsDir -Directory -ErrorAction SilentlyContinue | ForEach-Object {
    if ($keep -notcontains $_.Name) {
        Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path $_.FullName)) { Write-Host "    removed the old environment for $($_.Name)" }
    }
}

Write-Step "Linking into $BinDir"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
foreach ($name in $Shims) {
    if (Test-Path (Join-Path $TargetDir "Scripts\$name.exe")) {
        # A .cmd shim keeps the venv's python, pip, and friends off the user's
        # PATH; only the entry points we choose are exposed.
        Set-Content -Path (Join-Path $BinDir "$name.cmd") -Value (Get-ShimBody $name) -Encoding ASCII -NoNewline
        Write-Host "    $(Join-Path $BinDir "$name.cmd")"
    }
}

# The old single environment is dead once the shims resolve through the pointer.
if (Test-Path $LegacyVenv) {
    Write-Step "Removing the old $LegacyVenv"
    Remove-Item $LegacyVenv -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path $LegacyVenv) { Write-Warn "could not remove $LegacyVenv (a ziro may be running). It is no longer used." }
}

Write-Step "Verifying"
if (-not (Test-Path (Join-Path $BinDir 'ziro.cmd'))) { Stop-With "the ziro shim is missing from $BinDir" }
Write-Host "    ziro $installed"

Write-Host ""
Write-Host "Installed ziro $installed" -ForegroundColor Green
Write-Host ""

$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$onPath = ($userPath -split ';' | Where-Object { $_.TrimEnd('\') -ieq $BinDir.TrimEnd('\') }).Count -gt 0

if (-not $onPath) {
    if ($NoModifyPath) {
        Write-Warn "$BinDir is not on your PATH and -NoModifyPath was set."
        Write-Host "Add it yourself, or run ziro by full path:"
        Write-Host ""
        Write-Host "  $(Join-Path $BinDir 'ziro.cmd')"
        Write-Host ""
    } else {
        Write-Step "Adding $BinDir to your user PATH"
        $newPath = if ([string]::IsNullOrEmpty($userPath)) { $BinDir } else { "$($userPath.TrimEnd(';'));$BinDir" }
        [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
        # Also update this session so the user can run ziro without reopening.
        $env:Path = "$env:Path;$BinDir"
        Write-Host ""
        Write-Warn "PATH was changed. It applies to new terminals automatically."
        Write-Host "This session was updated too, so you can run ziro right now."
        Write-Host ""
    }
}

Write-Host "Run " -NoNewline
Write-Host "ziro" -ForegroundColor Green -NoNewline
Write-Host " to start. First launch walks you through setup."
Write-Host ""

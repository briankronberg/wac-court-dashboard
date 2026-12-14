<#
WAC Lake Country Court Dashboard - one-time setup for the front-desk machine.

Run once in PowerShell:
    powershell -ExecutionPolicy Bypass -File setup.ps1

What it does:
  1. Finds Python 3.9+ (py launcher or python on PATH).
  2. Creates a local .venv and installs Playwright - the only dependency.
  3. Uses the system Microsoft Edge for the browser session (already on
     Windows - no browser download). If Edge is missing, downloads
     Playwright's Chromium instead.
  4. Puts a "WAC Court Dashboard" shortcut on the desktop.

Nothing else is installed. Nothing runs at boot unless you add it yourself.
start.bat runs this automatically on first use - you normally never need
to run it by hand.
#>
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "== WAC Court Dashboard setup ==" -ForegroundColor Cyan

function Test-Py([string[]]$cmdArgs) {
    try {
        $out = & $cmdArgs[0] @($cmdArgs | Select-Object -Skip 1) --version 2>&1 | Out-String
        if ($out -match "Python (\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            return ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 9))
        }
    } catch { }
    return $false
}

# 1. Python
$pyArgs = $null
foreach ($candidate in @(
        @("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"),
        @("py", "-3"), @("python"))) {
    if (Test-Py $candidate) { $pyArgs = $candidate; break }
}
if (-not $pyArgs) {
    Write-Host "Python 3.9+ not found." -ForegroundColor Red
    Write-Host "Install it from https://www.python.org/downloads/" -ForegroundColor Red
    Write-Host "(check 'Add python.exe to PATH' during install), then re-run this script." -ForegroundColor Red
    exit 1
}
$pyVersion = & $pyArgs[0] @($pyArgs | Select-Object -Skip 1) --version 2>&1
Write-Host "Using $pyVersion"

# 2. Virtual env + Playwright
$venvDir = Join-Path $here ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "Creating virtual environment (.venv)..."
    & $pyArgs[0] @($pyArgs | Select-Object -Skip 1) -m venv $venvDir
    if (-not (Test-Path $venvPy)) {
        Write-Host "Failed to create the virtual environment." -ForegroundColor Red
        exit 1
    }
}
Write-Host "Installing Playwright (the only dependency)..."
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install playwright --quiet
if ($LASTEXITCODE -ne 0) {
    Write-Host "pip install failed - check the network/proxy and re-run." -ForegroundColor Red
    exit 1
}

# 3. Browser: system Edge if present, else bundled Chromium
$edgePaths = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
)
$edge = $edgePaths | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($edge) {
    Write-Host "Using system Microsoft Edge for the browser session (no download needed)."
} else {
    Write-Host "Microsoft Edge not found - downloading Playwright Chromium (one time)..."
    & $venvPy -m playwright install chromium
}

Write-Host ""
# 4. Desktop shortcut (idempotent - refreshes target/icon each run)
$desktop = [Environment]::GetFolderPath("Desktop")
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut($desktop + "\WAC Court Dashboard.lnk")
$sc.TargetPath = Join-Path $here "start.bat"
$sc.WorkingDirectory = $here
$sc.IconLocation = (Join-Path $here "web\favicon.ico")
$sc.Description = "WAC Lake Country court dashboard"
$sc.Save()
Write-Host "Desktop shortcut created: WAC Court Dashboard"
Write-Host ""
Write-Host "Setup complete." -ForegroundColor Green
Write-Host "Each morning: double-click start.bat (or the desktop shortcut), then sign in on the page."
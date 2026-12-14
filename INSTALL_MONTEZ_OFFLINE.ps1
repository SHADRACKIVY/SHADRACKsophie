$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcherPath = Join-Path $repoRoot "RUN_MONTEZ_OFFLINE.ps1"
$requiredFiles = @(
    "kaka_liquor_app.py",
    "kaka_core.py",
    "postgres_compat.py",
    "persistent_store.py",
    "mpesa_integration.py",
    "mpesa_recovery.py",
    "montez_offline_sync.py",
    "montez_offline_sync_server.py"
)
foreach ($file in $requiredFiles) {
    if (!(Test-Path (Join-Path $repoRoot $file))) {
        throw "Missing MONTEZ application file: $file. Run the installer from the MONTEZ application folder."
    }
}
if (!(Test-Path $launcherPath)) {
    throw "RUN_MONTEZ_OFFLINE.ps1 was not found."
}

$pythonLauncher = Get-Command "py" -ErrorAction SilentlyContinue
$pythonCommand = Get-Command "python" -ErrorAction SilentlyContinue
$pythonReady = $false
if ($pythonLauncher) {
    & $pythonLauncher.Source -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
    $pythonReady = ($LASTEXITCODE -eq 0)
}
if (!$pythonReady -and $pythonCommand) {
    & $pythonCommand.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
    $pythonReady = ($LASTEXITCODE -eq 0)
}
if (!$pythonReady) {
    throw "Install Python 3.10 or newer for Windows before continuing. No paid hosting is needed to run the local SQLite application."
}

$configDir = Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR"
$dataRoot = Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR_DATA"
New-Item -ItemType Directory -Force -Path $configDir, $dataRoot | Out-Null
$branchCodePath = Join-Path $configDir "branch_code.txt"

if (Test-Path $branchCodePath) {
    $branchCode = (Get-Content -LiteralPath $branchCodePath -Raw).Trim()
}
else {
    do {
        $branchCode = (Read-Host "Enter this computer's unique MONTEZ branch code (2-20 letters/numbers, - or _ allowed)").Trim().ToUpperInvariant()
        if ($branchCode -notmatch '^[A-Z0-9][A-Z0-9_-]{1,19}$') {
            Write-Warning "Enter a valid unique branch code. Use the code registered for this branch in MONTEZ."
            $branchCode = ""
        }
    } while (!$branchCode)
    Set-Content -LiteralPath $branchCodePath -Value $branchCode -Encoding ASCII
}

$dataDir = Join-Path $dataRoot $branchCode
New-Item -ItemType Directory -Force -Path (Join-Path $dataDir "backups") | Out-Null

$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "MONTEZ LIQUOR - $branchCode.lnk"
$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $launcherPath + '"'
$shortcut.WorkingDirectory = $repoRoot
$shortcut.Description = "Start the local MONTEZ LIQUOR application for branch $branchCode."
$shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll, 220"
$shortcut.Save()

Write-Host ""
Write-Host "MONTEZ local branch launcher installed." -ForegroundColor Green
Write-Host "Branch code:    $branchCode"
Write-Host "Database folder: $dataDir"
Write-Host "Backup folder:   $(Join-Path $dataDir 'backups')"
Write-Host "Desktop shortcut: $shortcutPath"
Write-Host ""
Write-Host "The local app uses SQLite on this computer. It can trade without internet after the first online branch setup." -ForegroundColor Cyan
Write-Host "The first launch needs internet once to download this branch's cloud records and register this device."

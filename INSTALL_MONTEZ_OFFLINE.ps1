$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcherPath = Join-Path $repoRoot "RUN_MONTEZ_OFFLINE.ps1"
$requirementsPath = Join-Path $repoRoot "requirements.txt"
$requiredFiles = @(
    "kaka_liquor_app.py",
    "kaka_core.py",
    "postgres_compat.py",
    "persistent_store.py",
    "mpesa_integration.py",
    "mpesa_recovery.py",
    "montez_offline_sync.py",
    "montez_offline_sync_server.py",
    "requirements.txt",
    "INSTALL_MONTEZ_OFFLINE.cmd"
)
foreach ($file in $requiredFiles) {
    if (!(Test-Path (Join-Path $repoRoot $file))) {
        throw "Missing MONTEZ application file: $file. Run the installer from the complete MONTEZ application folder."
    }
}
if (!(Test-Path $launcherPath)) {
    throw "RUN_MONTEZ_OFFLINE.ps1 was not found."
}

$pythonLauncher = Get-Command "py" -ErrorAction SilentlyContinue
$pythonCommand = Get-Command "python" -ErrorAction SilentlyContinue
$pythonSource = $null
$useLauncher = $false
if ($pythonLauncher) {
    & $pythonLauncher.Source -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonSource = $pythonLauncher.Source
        $useLauncher = $true
    }
}
if (!$pythonSource -and $pythonCommand) {
    & $pythonCommand.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonSource = $pythonCommand.Source
    }
}
if (!$pythonSource) {
    throw "Install Python 3.10 or newer for Windows before continuing. No paid hosting is needed to run the local SQLite application."
}

$configDir = Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR"
$dataRoot = Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR_DATA"
New-Item -ItemType Directory -Force -Path $configDir, $dataRoot | Out-Null
$branchCodePath = Join-Path $configDir "branch_code.txt"

if (Test-Path $branchCodePath) {
    $branchCode = (Get-Content -LiteralPath $branchCodePath -Raw).Trim()
    if ($branchCode -notmatch '^[A-Z0-9][A-Z0-9_-]{1,19}$') {
        throw "The saved MONTEZ branch code is invalid. Correct branch_code.txt before installing."
    }
}
else {
    do {
        $branchCode = (Read-Host "Enter this computer's unique MONTEZ branch code (2-20 letters/numbers, - or _ allowed)").Trim().ToUpperInvariant()
        if ($branchCode -notmatch '^[A-Z0-9][A-Z0-9_-]{1,19}$') {
            Write-Warning "Enter a valid unique branch code. Use the exact code registered for this branch in MONTEZ."
            $branchCode = ""
        }
    } while (!$branchCode)
    Set-Content -LiteralPath $branchCodePath -Value $branchCode -Encoding ASCII
}

$dataDir = Join-Path $dataRoot $branchCode
$backupDir = Join-Path $dataDir "backups"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

# Use a stable per-user virtual environment outside the application folder.
# This keeps Python dependencies installed across app updates and offline restarts.
$venvDir = Join-Path $configDir "venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
if (!(Test-Path $venvPython)) {
    Write-Host "Creating the MONTEZ local Python runtime..." -ForegroundColor Yellow
    if ($useLauncher) {
        & $pythonSource -3 -m venv $venvDir
    }
    else {
        & $pythonSource -m venv $venvDir
    }
    if ($LASTEXITCODE -ne 0 -or !(Test-Path $venvPython)) {
        throw "Could not create the MONTEZ Python runtime. Check that Python 3.10+ is installed and try again."
    }
}

Write-Host "Installing and checking MONTEZ Python dependencies. Internet is required for this setup step." -ForegroundColor Yellow
& $venvPython -m pip install --disable-pip-version-check --no-input -r $requirementsPath
if ($LASTEXITCODE -ne 0) {
    throw "MONTEZ dependency installation failed. Keep this computer online, check its internet connection, and run INSTALL_MONTEZ_OFFLINE.ps1 again. Your local MONTEZ business database was not deleted."
}
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) {
    throw "The MONTEZ Python runtime has dependency conflicts. Resolve the reported package issue before using offline sales."
}

# Allow phones and tablets on the same trusted private Wi-Fi/LAN to reach this branch server.
# The rule is restricted to the local subnet and TCP port 5007; it is not open to the public internet.
$firewallRuleName = "MONTEZ LIQUOR Branch Wi-Fi Access TCP 5007"
try {
    $existingRule = Get-NetFirewallRule -DisplayName $firewallRuleName -ErrorAction SilentlyContinue
    if (!$existingRule) {
        $firewallCommand = "if (-not (Get-NetFirewallRule -DisplayName '$firewallRuleName' -ErrorAction SilentlyContinue)) { New-NetFirewallRule -DisplayName '$firewallRuleName' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 5007 -RemoteAddress LocalSubnet -Profile Private | Out-Null }"
        $encodedFirewallCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($firewallCommand))
        Write-Host "Requesting permission to allow phones on this private Wi-Fi to connect..." -ForegroundColor Yellow
        $firewallProcess = Start-Process -FilePath "powershell.exe" -Verb RunAs -Wait -PassThru -ArgumentList "-NoProfile -ExecutionPolicy Bypass -EncodedCommand $encodedFirewallCommand"
        if ($firewallProcess.ExitCode -eq 0) {
            Write-Host "Phone/tablet access enabled for this private local network." -ForegroundColor Green
        }
        else {
            Write-Warning "Windows did not confirm the Wi-Fi firewall rule. MONTEZ will still work on this computer; phone access may require an administrator to allow TCP 5007 on Private networks."
        }
    }
    else {
        Write-Host "Phone/tablet local Wi-Fi access rule is already present." -ForegroundColor Green
    }
}
catch {
    Write-Warning "Could not configure Windows Firewall automatically. MONTEZ will still work on this computer; phone access may require an administrator to allow TCP 5007 on Private networks. $($_.Exception.Message)"
}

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
Write-Host "MONTEZ local branch launcher installed and Python dependencies verified." -ForegroundColor Green
Write-Host "Branch code:       $branchCode"
Write-Host "Database folder:   $dataDir"
Write-Host "Backup folder:     $backupDir"
Write-Host "Python runtime:    $venvDir"
Write-Host "Desktop shortcut:  $shortcutPath"
Write-Host ""
Write-Host "Keep this computer online for the first branch enrolment." -ForegroundColor Cyan
Write-Host "After enrolment, supported sales and stock changes are stored locally and can continue without internet."

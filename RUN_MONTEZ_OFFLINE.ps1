param(
    [switch]$SkipBrowser
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$appPath = Join-Path $repoRoot "kaka_liquor_app.py"
$corePath = Join-Path $repoRoot "kaka_core.py"
$configDir = Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR"
$branchCodePath = Join-Path $configDir "branch_code.txt"

if (!(Test-Path $appPath) -or !(Test-Path $corePath)) {
    throw "MONTEZ application files were not found. Run this script from the MONTEZ application folder."
}
if (!(Test-Path $branchCodePath)) {
    throw "Branch setup is missing. Run INSTALL_MONTEZ_OFFLINE.ps1 first."
}

$branchCode = (Get-Content -LiteralPath $branchCodePath -Raw).Trim()
if ($branchCode -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]{1,19}$') {
    throw "The saved branch code is invalid. Run INSTALL_MONTEZ_OFFLINE.ps1 again."
}

$dataDir = Join-Path (Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR_DATA") $branchCode
$backupDir = Join-Path $dataDir "backups"
$dbPath = Join-Path $dataDir "kaka_liquor.db"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

# Force this branch computer to use its own SQLite database, never the cloud DATABASE_URL.
$env:MONTEZ_DATA_DIR = $dataDir
$env:KAKA_DATA_DIR = $dataDir
$env:MONTEZ_PORT = "5007"
$env:KAKA_PORT = "5007"
$env:MONTEZ_OFFLINE_MODE = "1"
$env:MONTEZ_BRANCH_CODE = $branchCode
$env:PORT = "5007"
$env:MONTEZ_SECURE_COOKIE = "0"
$env:KAKA_SECURE_COOKIE = "0"
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue

$pythonLauncher = Get-Command "py" -ErrorAction SilentlyContinue
$pythonCommand = Get-Command "python" -ErrorAction SilentlyContinue
$pythonPath = $null
$useLauncher = $false

if ($pythonLauncher) {
    & $pythonLauncher.Source -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonPath = $pythonLauncher.Source
        $useLauncher = $true
    }
}
if (!$pythonPath -and $pythonCommand) {
    & $pythonCommand.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonPath = $pythonCommand.Source
    }
}
if (!$pythonPath) {
    throw "Python 3.10 or newer is required. Install Python for Windows, then run this launcher again. SQLite offline mode does not need an internet connection after Python is installed."
}

function Convert-SecureStringToPlainText([System.Security.SecureString]$Value) {
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
}

# The application refuses the built-in admin1234 password on first start.
# Ask securely only while that default password is still present.
$adminState = "REQUIRED"
if (Test-Path $dbPath) {
    $checkScript = @'
import hashlib, os, sqlite3, sys
path = sys.argv[1]
try:
    con = sqlite3.connect(path)
    row = con.execute("SELECT password_hash FROM users WHERE username='admin'").fetchone()
    con.close()
    default_hash = hashlib.sha256(b"admin1234").hexdigest()
    print("REQUIRED" if row is None or row[0] == default_hash else "READY")
except Exception:
    print("REQUIRED")
'@
    if ($useLauncher) {
        $adminState = (& $pythonPath -3 -c $checkScript $dbPath | Out-String).Trim()
    }
    else {
        $adminState = (& $pythonPath -c $checkScript $dbPath | Out-String).Trim()
    }
}

$plainPassword = $null
if ($adminState -ne "READY") {
    Write-Host ""
    Write-Host "First-time MONTEZ setup for branch $branchCode." -ForegroundColor Cyan
    do {
        $first = Read-Host "Create the Administrator password (minimum 12 characters)" -AsSecureString
        $second = Read-Host "Confirm the Administrator password" -AsSecureString
        $plainFirst = Convert-SecureStringToPlainText $first
        $plainSecond = Convert-SecureStringToPlainText $second
        if ($plainFirst.Length -lt 12) {
            Write-Warning "Use at least 12 characters."
        }
        elseif ($plainFirst -cne $plainSecond) {
            Write-Warning "The passwords do not match."
        }
        else {
            $plainPassword = $plainFirst
            break
        }
        $plainFirst = $null
        $plainSecond = $null
    } while ($true)

    $env:MONTEZ_INITIAL_ADMIN_PASSWORD = $plainPassword
}

Write-Host ""
Write-Host "Starting MONTEZ LIQUOR in LOCAL / OFFLINE-CAPABLE mode." -ForegroundColor Green
Write-Host "Branch code: $branchCode"
Write-Host "Local database: $dbPath"
Write-Host "Local backups:  $backupDir"
Write-Host "Local address:  http://127.0.0.1:5007"
Write-Host "Keep this window open while using MONTEZ."
Write-Host "The local SQLite backup worker takes a verified snapshot at startup and every six hours."
Write-Host ""

if (!$SkipBrowser) {
    Start-Job -ScriptBlock {
        Start-Sleep -Seconds 4
        Start-Process "http://127.0.0.1:5007"
    } | Out-Null
}

try {
    if ($useLauncher) {
        & $pythonPath -3 $appPath
    }
    else {
        & $pythonPath $appPath
    }
    $appExitCode = $LASTEXITCODE
}
finally {
    Remove-Item Env:MONTEZ_INITIAL_ADMIN_PASSWORD -ErrorAction SilentlyContinue
    $plainPassword = $null
    $plainFirst = $null
    $plainSecond = $null
}
if ($null -eq $appExitCode) { $appExitCode = 0 }
exit $appExitCode

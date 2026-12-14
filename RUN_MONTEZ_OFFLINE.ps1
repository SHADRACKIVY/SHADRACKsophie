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

# On first setup, securely download this branch's master data and register its
# one permitted offline device. The online password is never written to disk.
$bootstrapPath = Join-Path $dataDir "montez_bootstrap.json"
$syncCheckScript = @'
import sqlite3, sys
try:
    con = sqlite3.connect(sys.argv[1])
    row = con.execute("SELECT cloud_token, api_base_url FROM montez_sync_device WHERE singleton=1").fetchone()
    con.close()
    print("READY" if row and row[0] and row[1] else "NEEDS_BOOTSTRAP")
except Exception:
    print("NEEDS_BOOTSTRAP")
'@
$syncState = "NEEDS_BOOTSTRAP"
if (Test-Path $dbPath) {
    if ($useLauncher) {
        $syncState = (& $pythonPath -3 -c $syncCheckScript $dbPath | Out-String).Trim()
    }
    else {
        $syncState = (& $pythonPath -c $syncCheckScript $dbPath | Out-String).Trim()
    }
}
if ($syncState -ne "READY" -and !(Test-Path $bootstrapPath)) {
    Write-Host ""
    Write-Host "FIRST-TIME ONLINE BRANCH CONNECTION" -ForegroundColor Cyan
    Write-Host "Use the exact branch code registered in MONTEZ. This computer will become the one offline device for that branch."
    $connectNow = Read-Host "Download the branch's products, prices, stock and records now? (Y/N)"
    if ($connectNow -match "^(Y|YES)$") {
        $cloudUrl = Read-Host "Central MONTEZ HTTPS address [https://montez-liquor.vercel.app]"
        if ([string]::IsNullOrWhiteSpace($cloudUrl)) { $cloudUrl = "https://montez-liquor.vercel.app" }
        $cloudUrl = $cloudUrl.Trim().TrimEnd("/")
        if ($cloudUrl -notmatch "^https://") {
            throw "Use the secure https:// address of the central MONTEZ system."
        }
        $onlineUsername = Read-Host "Your active MONTEZ online username"
        $onlineSecurePassword = Read-Host "Your active MONTEZ online password" -AsSecureString
        $onlinePassword = Convert-SecureStringToPlainText $onlineSecurePassword
        try {
            $bootstrapRequest = @{
                branch_code = $branchCode.ToUpperInvariant()
                username = $onlineUsername
                password = $onlinePassword
                api_base_url = $cloudUrl
            } | ConvertTo-Json -Compress
            Write-Host "Connecting securely and downloading branch records..." -ForegroundColor Yellow
            $bootstrapResponse = Invoke-RestMethod -Uri ($cloudUrl + "/api/offline/bootstrap") -Method Post -ContentType "application/json" -Body $bootstrapRequest -TimeoutSec 60
            if (!$bootstrapResponse.device.token -or !$bootstrapResponse.branch.id -or !$bootstrapResponse.tables) {
                throw "The central system returned an incomplete branch setup package."
            }
            $bootstrapJson = $bootstrapResponse | ConvertTo-Json -Depth 100 -Compress
            [System.IO.File]::WriteAllText($bootstrapPath, $bootstrapJson, [System.Text.UTF8Encoding]::new($false))
            Write-Host "Branch data downloaded for $($bootstrapResponse.branch.name)." -ForegroundColor Green
            Write-Host "The device credential will be stored in this Windows user profile."
        }
        catch {
            Remove-Item $bootstrapPath -Force -ErrorAction SilentlyContinue
            Write-Warning ("Branch setup could not be downloaded: " + $_.Exception.Message)
            Write-Warning "MONTEZ can start locally, but do not use it for real trading until the correct branch data has been loaded."
        }
        finally {
            $onlinePassword = $null
            $bootstrapRequest = $null
            $bootstrapJson = $null
        }
    }
    else {
        Write-Warning "No cloud branch data was downloaded. The local database may be empty and is not ready for real sales."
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
    print("READY" if row is None or row[0] != default_hash else "REQUIRED")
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
if (Test-Path $bootstrapPath) { $adminState = "READY" }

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
Write-Host "Local transactions are saved on this computer and queued for cloud sync when configured."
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
) {
        $cloudUrl = Read-Host "Central MONTEZ HTTPS address [https://montez-liquor.vercel.app]"
        if ([string]::IsNullOrWhiteSpace($cloudUrl)) { $cloudUrl = "https://montez-liquor.vercel.app" }
        $cloudUrl = $cloudUrl.Trim().TrimEnd('/')
        if ($cloudUrl -notmatch '^https://') {
            throw "Use the secure https:// address of the central MONTEZ system."
        }
        $onlineUsername = Read-Host "Your active MONTEZ online username"
        $onlineSecurePassword = Read-Host "Your active MONTEZ online password" -AsSecureString
        $onlinePassword = Convert-SecureStringToPlainText $onlineSecurePassword
        try {
            $bootstrapRequest = @{
                branch_code = $branchCode.ToUpperInvariant()
                username = $onlineUsername
                password = $onlinePassword
                api_base_url = $cloudUrl
            } | ConvertTo-Json -Compress
            Write-Host "Connecting securely and downloading branch records..." -ForegroundColor Yellow
            $bootstrapResponse = Invoke-RestMethod -Uri ($cloudUrl + "/api/offline/bootstrap") -Method Post -ContentType "application/json" -Body $bootstrapRequest -TimeoutSec 60
            if (!$bootstrapResponse.device.token -or !$bootstrapResponse.branch.id -or !$bootstrapResponse.tables) {
                throw "The central system returned an incomplete branch setup package."
            }
            $bootstrapJson = $bootstrapResponse | ConvertTo-Json -Depth 100 -Compress
            [System.IO.File]::WriteAllText($bootstrapPath, $bootstrapJson, [System.Text.UTF8Encoding]::new($false))
            Write-Host "Branch data downloaded for $($bootstrapResponse.branch.name)." -ForegroundColor Green
            Write-Host "The device credential will be stored in this Windows user profile."
        }
        catch {
            Remove-Item $bootstrapPath -Force -ErrorAction SilentlyContinue
            Write-Warning ("Branch setup could not be downloaded: " + $_.Exception.Message)
            Write-Warning "MONTEZ can start locally, but do not use it for real trading until the correct branch data has been loaded."
        }
        finally {
            $onlinePassword = $null
            $bootstrapRequest = $null
            $bootstrapJson = $null
        }
    }
    else {
        Write-Warning "No cloud branch data was downloaded. The local database may be empty and is not ready for real sales."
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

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

$branchCode = (Get-Content -LiteralPath $branchCodePath -Raw).Trim().ToUpperInvariant()
if ($branchCode -notmatch '^[A-Z0-9][A-Z0-9_-]{1,19}$') {
    throw "The saved branch code is invalid. Run INSTALL_MONTEZ_OFFLINE.ps1 again."
}

$dataDir = Join-Path (Join-Path $env:LOCALAPPDATA "MONTEZ_LIQUOR_DATA") $branchCode
$backupDir = Join-Path $dataDir "backups"
$dbPath = Join-Path $dataDir "kaka_liquor.db"
$bootstrapPath = Join-Path $dataDir "montez_bootstrap.json"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

# This process must use the local SQLite file. It never connects directly to Neon.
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
    throw "Python 3.10 or newer is required. Install Python for Windows, then run this launcher again."
}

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

# First enrollment requires connectivity once. After that, the branch can start
# without internet; its background worker retries the cloud queue automatically.
if ($syncState -ne "READY") {
    if (Test-Path $bootstrapPath) {
        Write-Host "A saved branch setup package will be installed into this local database." -ForegroundColor Cyan
    }
    else {
        Write-Host ""
        Write-Host "FIRST-TIME MONTEZ BRANCH CONNECTION" -ForegroundColor Cyan
        Write-Host "Connect to the internet once to download the registered branch, products, prices and opening stock."
        $cloudUrl = Read-Host "Central MONTEZ HTTPS address [https://montez-liquor.vercel.app]"
        if ([string]::IsNullOrWhiteSpace($cloudUrl)) {
            $cloudUrl = "https://montez-liquor.vercel.app"
        }
        $cloudUrl = $cloudUrl.Trim().TrimEnd("/")
        if ($cloudUrl -notmatch '^https://') {
            throw "Use the secure https:// address of the central MONTEZ system."
        }

        $onlineUsername = Read-Host "Your active MONTEZ online username"
        $securePassword = Read-Host "Your active MONTEZ online password" -AsSecureString
        $passwordPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
        try {
            $onlinePassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPointer)
            $bootstrapRequest = @{
                branch_code = $branchCode
                username = $onlineUsername
                password = $onlinePassword
                api_base_url = $cloudUrl
            } | ConvertTo-Json -Compress

            Write-Host "Authenticating and downloading your branch data..." -ForegroundColor Yellow
            $response = Invoke-RestMethod -Uri ($cloudUrl + "/api/offline/bootstrap") -Method Post -ContentType "application/json" -Body $bootstrapRequest -TimeoutSec 90
            if (!$response.device.token -or !$response.device.device_id -or !$response.branch.id -or !$response.tables) {
                throw "The central system returned an incomplete branch setup package."
            }
            $json = $response | ConvertTo-Json -Depth 100 -Compress
            [System.IO.File]::WriteAllText($bootstrapPath, $json, [System.Text.UTF8Encoding]::new($false))
            Write-Host "Branch package downloaded for $($response.branch.name)." -ForegroundColor Green
        }
        catch {
            Remove-Item $bootstrapPath -Force -ErrorAction SilentlyContinue
            throw ("MONTEZ could not connect this computer to the registered branch. " + $_.Exception.Message)
        }
        finally {
            if ($passwordPointer -ne [IntPtr]::Zero) {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPointer)
            }
            $onlinePassword = $null
            $bootstrapRequest = $null
            $json = $null
            $response = $null
        }
    }
}

Write-Host ""
Write-Host "Starting MONTEZ LIQUOR on this computer." -ForegroundColor Green
Write-Host "Branch code:       $branchCode"
Write-Host "Local database:    $dbPath"
Write-Host "Local backups:     $backupDir"
Write-Host "Local address:     http://127.0.0.1:5007"
Write-Host "Local sales and stock changes are saved on this computer."
Write-Host "When internet returns, the background synchronizer uploads queued records."
Write-Host "Keep this window open while using MONTEZ."
Write-Host ""

if (!$SkipBrowser) {
    Start-Job -ScriptBlock {
        Start-Sleep -Seconds 4
        Start-Process "http://127.0.0.1:5007"
    } | Out-Null
}

if ($useLauncher) {
    & $pythonPath -3 $appPath
}
else {
    & $pythonPath $appPath
}
exit $LASTEXITCODE

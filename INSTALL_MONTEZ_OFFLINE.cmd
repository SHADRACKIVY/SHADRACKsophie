@echo off
setlocal
cd /d "%~dp0"
echo.
echo ============================================
echo       MONTEZ LIQUOR - BRANCH INSTALLER
echo ============================================
echo.
echo This installs the local MONTEZ runtime for this branch computer.
echo Keep this computer connected to the internet during setup.
echo.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0INSTALL_MONTEZ_OFFLINE.ps1"
if errorlevel 1 (
    echo.
    echo MONTEZ installation did not complete. Read the error above.
    echo Your existing MONTEZ local database has not been deleted by this installer.
    pause
    exit /b 1
)
echo.
echo MONTEZ installation completed.
echo Use the new MONTEZ LIQUOR shortcut on the Windows desktop.
pause
exit /b 0

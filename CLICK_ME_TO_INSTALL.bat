@echo off
title DevOps Ghost v7 - Auto Installer
setlocal

:: ── Auto-elevate to Administrator (no prompt needed) ─────────────────────────
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo  Requesting administrator privileges...
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs -Wait"
    exit /b
)

:: ── Running as Admin ──────────────────────────────────────────────────────────
title DevOps Ghost v7 - Installing as Administrator
echo.
echo  =========================================================
echo    DevOps Ghost v7 - Auto Installer
echo    Running as Administrator
echo  =========================================================
echo.

:: ── Kill any running DevOps Ghost process ─────────────────────────────────────
echo  [*] Stopping any running DevOps Ghost instance...
taskkill /F /IM python.exe /FI "WINDOWTITLE eq DevOps*" >nul 2>&1
taskkill /F /IM pythonw.exe >nul 2>&1
timeout /t 1 /nobreak >nul

:: ── Remove previous installation ──────────────────────────────────────────────
echo  [*] Stopping any running DevOps Ghost instance...
taskkill /F /IM python.exe /FI "WINDOWTITLE eq DevOps*" >nul 2>&1
taskkill /F /IM pythonw.exe >nul 2>&1
timeout /t 1 /nobreak >nul

echo  [*] Migrating data to DevOps Ghost Data folder...
if not exist "%USERPROFILE%\DevOps Ghost Data" (
    mkdir "%USERPROFILE%\DevOps Ghost Data"
)
if exist "%USERPROFILE%\DevOpsGhost\custom_qa.json" (
    copy /Y "%USERPROFILE%\DevOpsGhost\custom_qa.json" "%USERPROFILE%\DevOps Ghost Data\custom_qa.json" >nul
    echo      Migrated custom_qa.json from DevOpsGhost folder.
)
if exist "%USERPROFILE%\DevOps Ghost Data\custom_qa.json" (
    echo      Existing data found - will be preserved.
) else (
    echo      No previous data found - starting fresh.
)

echo  [*] Removing previous installation...
if exist "%USERPROFILE%\DevOpsGhost" (
    rmdir /S /Q "%USERPROFILE%\DevOpsGhost"
    echo      Previous install removed.
) else (
    echo      No previous install found.
)

:: ── Remove old Desktop shortcuts ──────────────────────────────────────────────
if exist "%USERPROFILE%\Desktop\DevOps Ghost.bat"         del /F /Q "%USERPROFILE%\Desktop\DevOps Ghost.bat"
if exist "%USERPROFILE%\Desktop\DevOps Ghost - Silent.vbs" del /F /Q "%USERPROFILE%\Desktop\DevOps Ghost - Silent.vbs"
if exist "%USERPROFILE%\Desktop\DevOps Ghost.lnk"         del /F /Q "%USERPROFILE%\Desktop\DevOps Ghost.lnk"

:: ── Remove old Start Menu shortcuts ──────────────────────────────────────────
set "SM=%APPDATA%\Microsoft\Windows\Start Menu\Programs"
if exist "%SM%\DevOps Ghost.bat" del /F /Q "%SM%\DevOps Ghost.bat"

echo  [*] Cleanup complete.
echo.

:: ── Run the PS1 installer ─────────────────────────────────────────────────────
echo  [*] Starting fresh installation...
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0DevOps_Ghost_SETUP_v7.ps1"

if %errorlevel% neq 0 (
    echo.
    echo  ERROR: Installation failed. Error code: %errorlevel%
    echo  Please check the output above for details.
    pause
)

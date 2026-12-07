@echo off
setlocal enabledelayedexpansion
color 0A
title JARVIS

:: ================================================================
:: JARVIS_RUN.bat — Universal launcher for Windows 10/11
:: Run this file to start JARVIS. If something fails it will tell you.
:: ================================================================

set "JDIR=%USERPROFILE%\JARVIS"
set "SCRIPT=!JDIR!\jarvis_v9.py"
if not exist "!SCRIPT!" (
    set "JDIR=%~dp0"
    if "!JDIR:~-1!"=="\" set "JDIR=!JDIR:~0,-1!"
    set "SCRIPT=!JDIR!\jarvis_v9.py"
)
if not exist "!SCRIPT!" (
    echo.
    echo  ERROR: jarvis_v9.py not found.
    echo  Please run install.bat first.
    echo.
    pause & exit /b 1
)

echo  JARVIS Universal Launcher
echo  Script: !SCRIPT!
echo.

:: ── Find Python ──────────────────────────────────────────────────
set "PYEXE="
for /f "usebackq tokens=*" %%x in (
    `python -c "import sys;print(sys.executable)" 2^>nul`
) do if "!PYEXE!"=="" set "PYEXE=%%x"

if "!PYEXE!"=="" (
    for /f "usebackq tokens=*" %%x in (
        `py -c "import sys;print(sys.executable)" 2^>nul`
    ) do if "!PYEXE!"=="" set "PYEXE=%%x"
)
if "!PYEXE!"=="" (
    for %%v in (313 312 311 310 39 38) do (
        for %%p in (
            "%LOCALAPPDATA%\Programs\Python\Python%%v\python.exe"
            "C:\Python%%v\python.exe"
            "C:\Program Files\Python%%v\python.exe"
            "%APPDATA%\..\Local\Programs\Python\Python%%v\python.exe"
        ) do (
            if exist %%p if "!PYEXE!"=="" set "PYEXE=%%~p"
        )
    )
)
if "!PYEXE!"=="" (
    echo  ERROR: Python not found.
    echo  Download from https://python.org and install, then run this again.
    pause & exit /b 1
)
echo  Python: !PYEXE!

:: ── Install missing packages ─────────────────────────────────────
echo  Checking packages...
"!PYEXE!" -c "import PyQt6" >nul 2>&1
if errorlevel 1 (
    echo  Installing PyQt6...
    "!PYEXE!" -m pip install PyQt6 --quiet --disable-pip-version-check
)
"!PYEXE!" -c "import psutil" >nul 2>&1
if errorlevel 1 (
    echo  Installing psutil...
    "!PYEXE!" -m pip install psutil --quiet
)
"!PYEXE!" -c "import speech_recognition" >nul 2>&1
if errorlevel 1 (
    echo  Installing SpeechRecognition...
    "!PYEXE!" -m pip install SpeechRecognition --quiet
)
echo  Packages OK.
echo.

:: ── Launch JARVIS with full error output ─────────────────────────
echo  Starting JARVIS...
echo  Log: %USERPROFILE%\jarvis_crash.log
echo.

set "PWEXE=!PYEXE:python.exe=pythonw.exe!"
if not exist "!PWEXE!" set "PWEXE=!PYEXE!"

:: Try silent first
start "" "!PWEXE!" "!SCRIPT!"
timeout /t 4 /nobreak >nul

:: Check if running
tasklist 2>nul | find /i "pythonw.exe" >nul
if not errorlevel 1 goto :running
tasklist 2>nul | find /i "python.exe" >nul
if not errorlevel 1 goto :running

:: Not running — show error in console
echo.
echo  JARVIS did not start silently.
echo  Running with visible error output now...
echo  ========================================
"!PYEXE!" "!SCRIPT!"
echo  ========================================
echo  If you see an error above, screenshot it.
echo  Log saved to: %USERPROFILE%\jarvis_crash.log
pause
exit /b 1

:running
echo  JARVIS is running!
timeout /t 2 /nobreak >nul
exit /b 0

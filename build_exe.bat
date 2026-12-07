@echo off
setlocal enabledelayedexpansion
echo ========================================================
echo   JARVIS - Build portable, no-install .exe
echo ========================================================
echo.
echo This builds JARVIS into ONE standalone .exe file that you
echo can send to anyone - they just double-click it, nothing to
echo install, no Python, no pip, no dependencies.
echo.
echo Run this ONCE on YOUR machine (the one where JARVIS already
echo works). The output goes to the "dist" folder next to this
echo script.
echo.
pause

echo.
echo [1] Installing PyInstaller...
python -m pip install --upgrade pyinstaller --quiet
if errorlevel 1 (
    echo FAILED to install PyInstaller. Check your internet connection.
    pause
    exit /b 1
)

echo.
echo [2] Building JARVIS.exe (this can take a few minutes)...
echo     Note: whisper/torch are deliberately excluded below - they
echo     add several GB and are an optional fallback feature. If you
echo     rely on that specific feature, remove the --exclude-module
echo     lines for torch and whisper.
echo.

python -m PyInstaller ^
    --onefile ^
    --windowed ^
    --name "JARVIS" ^
    --icon "jarvis.ico" ^
    --hidden-import psutil ^
    --hidden-import pyaudio ^
    --hidden-import speech_recognition ^
    --hidden-import cv2 ^
    --hidden-import numpy ^
    --hidden-import docx ^
    --hidden-import pdfplumber ^
    --hidden-import vosk ^
    --hidden-import scipy ^
    --hidden-import scipy.ndimage ^
    --hidden-import winreg ^
    --hidden-import pyvirtualcam ^
    --collect-all speech_recognition ^
    --exclude-module torch ^
    --exclude-module whisper ^
    --exclude-module matplotlib ^
    --exclude-module tkinter ^
    --clean ^
    --noconfirm ^
    jarvis_v9.py

if errorlevel 1 (
    echo.
    echo BUILD FAILED. Scroll up to see the actual error from PyInstaller.
    echo Common causes: a package listed above isn't installed in THIS
    echo Python environment yet - run "pip install <name>" for whichever
    echo one the error mentions, then run this script again.
    pause
    exit /b 1
)

echo.
echo ========================================================
echo   SUCCESS
echo ========================================================
echo.
echo Your portable JARVIS.exe is at:
echo   %~dp0dist\JARVIS.exe
echo.
echo Test it yourself first (double-click it, try chat, mic,
echo Settings, everything) BEFORE sending it to anyone else.
echo.
echo To share: just send that one .exe file. No install.bat,
echo no install steps, nothing else needed on their end.
echo.
echo NOTE: Windows SmartScreen will likely warn "Unknown Publisher"
echo the first time anyone runs an .exe like this that isn't
echo digitally signed - that's normal for any unsigned .exe, not
echo a sign anything is wrong. They click "More info" then
echo "Run anyway".
echo.
pause

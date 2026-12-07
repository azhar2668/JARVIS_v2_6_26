@echo off
title JARVIS Debug Mode
color 0A
echo.
echo  JARVIS DEBUG MODE — errors will show here
echo  ==========================================
echo.

:: Find Python
set "PYEXE="
for /f "usebackq tokens=*" %%x in (`python -c "import sys;print(sys.executable)" 2^>nul`) do if "!PYEXE!"=="" set "PYEXE=%%x"
if "!PYEXE!"=="" for /f "usebackq tokens=*" %%x in (`py -c "import sys;print(sys.executable)" 2^>nul`) do if "!PYEXE!"=="" set "PYEXE=%%x"
if "!PYEXE!"=="" set "PYEXE=python"

set "JDIR=%USERPROFILE%\JARVIS"
if not exist "!JDIR!\jarvis_v9.py" set "JDIR=%~dp0"
if "!JDIR:~-1!"=="\" set "JDIR=!JDIR:~0,-1!"

:: Delete lock file so single-instance check passes
del /F /Q "%USERPROFILE%\.jarvis_v9.lock" >nul 2>&1

echo  Python: !PYEXE!
echo  Script: !JDIR!\jarvis_v9.py
echo.
echo  Starting JARVIS... (window should appear in 3-5 seconds)
echo  If you see an error below, screenshot it.
echo.

"!PYEXE!" "!JDIR!\jarvis_v9.py"

echo.
echo  ==========================================
echo  JARVIS exited. Check errors above.
echo  Log file: %USERPROFILE%\jarvis_crash.log
echo  ==========================================
pause

@echo off
set "JDIR=%~dp0"
if "%JDIR:~-1%"=="\" set "JDIR=%JDIR:~0,-1%"

set "PYEXE="
for /f "tokens=*" %%x in ('where python 2^>nul') do (
    if "%PYEXE%"=="" set "PYEXE=%%x"
)
if "%PYEXE%"=="" set "PYEXE=python"

set "PWEXE=%PYEXE:python.exe=pythonw.exe%"
if not exist "%PWEXE%" set "PWEXE=%PYEXE%"

start "" "%PWEXE%" "%JDIR%\jarvis_v9.py"
if errorlevel 1 start "" "%PYEXE%" "%JDIR%\jarvis_v9.py"
exit /b 0

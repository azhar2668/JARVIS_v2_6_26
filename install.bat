@echo off
setlocal enabledelayedexpansion
color 0A
title JARVIS Setup

echo.
echo  ==========================================
echo   JARVIS Setup  Windows 10/11 x64
echo  ==========================================
echo.

set "JDIR=%USERPROFILE%\JARVIS"
set "SRC=%~dp0"
if "!SRC:~-1!"=="\" set "SRC=!SRC:~0,-1!"

:: -- [0] FORCE-CLOSE everything JARVIS-related --------------------
echo  [0] Force-closing JARVIS and helper processes...
call :killall
call :killall

:: If install.bat was started from inside the installed folder, copy it out
:: first - otherwise the folder is locked by this very script.
if /I "!SRC!"=="!JDIR!" (
    set "TMPSRC=%TEMP%\JARVIS_src_%RANDOM%"
    mkdir "!TMPSRC!" >nul 2>&1
    xcopy /Y /E /Q "!SRC!\*.*" "!TMPSRC!\" >nul 2>&1
    set "SRC=!TMPSRC!"
    cd /d "%USERPROFILE%"
)
cd /d "%USERPROFILE%"

:: -- [1] Wipe any old install, then copy in completely fresh ------
echo  [1] Removing any previous JARVIS install...
set "TRIES=0"
:rmloop
if not exist "!JDIR!" goto rmdone
rd /s /q "!JDIR!" >nul 2>&1
if not exist "!JDIR!" goto rmdone
set /a TRIES+=1
if !TRIES! GEQ 6 goto rmfail
echo      Still locked - force-closing again (try !TRIES!/6)...
call :killall
timeout /t 2 /nobreak >nul
goto rmloop
:rmfail
:: last resort: rename the locked folder out of the way and carry on
set "OLDN=JARVIS_old_%RANDOM%"
ren "!JDIR!" "!OLDN!" >nul 2>&1
if exist "!JDIR!" (
    echo      WARNING: could not remove or rename old install.
    echo      Reboot Windows, then run install.bat again.
    pause
    exit /b 1
)
echo      Old folder renamed to %OLDN% (delete it after reboot).
:rmdone
echo      Old install removed.
echo  [1b] Copying fresh files to %USERPROFILE%\JARVIS...
mkdir "!JDIR!"
xcopy /Y /E /Q "!SRC!\*.*" "!JDIR!\" >nul 2>&1
echo      Done - this is a completely clean copy, nothing old left behind.
goto afterkill

:killall
:: supervisor + child (python/pythonw/py), whisper-server, any process running from the JARVIS folder
taskkill /F /T /IM pythonw.exe >nul 2>&1
taskkill /F /T /IM python.exe >nul 2>&1
taskkill /F /T /IM py.exe >nul 2>&1
taskkill /F /T /IM whisper-server-win32-x64-cpu.exe >nul 2>&1
taskkill /F /T /IM JARVIS.exe >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d='%USERPROFILE%\JARVIS'; Get-CimInstance Win32_Process | Where-Object { ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($d,[StringComparison]::OrdinalIgnoreCase)) -or ($_.CommandLine -and $_.CommandLine -like '*jarvis_v9*') -or ($_.CommandLine -and $_.CommandLine -like '*whisper-server*') } | ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch {} }" >nul 2>&1
del /f /q "%USERPROFILE%\.jarvis_v9.lock" >nul 2>&1
del /f /q "%USERPROFILE%\.jarvis_openwhispr\whisper-server.pid" >nul 2>&1
timeout /t 2 /nobreak >nul
exit /b 0

:afterkill

:: NOTE: your saved API keys live in %USERPROFILE%\.wupd_cfg.json, which is
:: OUTSIDE the JARVIS folder above, so wiping that folder never touches them.
:: (This installer used to also reset your keys to blank here on every run -
:: that's been removed. Your keys now survive every reinstall.)

:: -- [2] Find Python ----------------------------------------------
echo.
echo  [2] Finding Python...
set "PYEXE="
for /f "usebackq tokens=*" %%x in (`python -c "import sys;print(sys.executable)" 2^>nul`) do if "!PYEXE!"=="" set "PYEXE=%%x"
if "!PYEXE!"=="" for /f "usebackq tokens=*" %%x in (`py -c "import sys;print(sys.executable)" 2^>nul`) do if "!PYEXE!"=="" set "PYEXE=%%x"
if "!PYEXE!"=="" (
    for %%v in (313 312 311 310 39 38) do (
        for %%p in ("%LOCALAPPDATA%\Programs\Python\Python%%v\python.exe" "C:\Python%%v\python.exe" "C:\Program Files\Python%%v\python.exe") do (
            if exist %%p if "!PYEXE!"=="" set "PYEXE=%%~p"
        )
    )
)
if "!PYEXE!"=="" (
    echo  Python not found. Downloading Python 3.11...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Invoke-WebRequest 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe' -OutFile '%TEMP%\pysetup.exe'"
    "%TEMP%\pysetup.exe" /quiet PrependPath=1 Include_pip=1
    del "%TEMP%\pysetup.exe" >nul 2>&1
    for /f "usebackq tokens=*" %%x in (`python -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%x"
    if "!PYEXE!"=="" ( echo  Restart PC then run install.bat again. & pause & exit /b 0 )
)
set "PWEXE=!PYEXE:python.exe=pythonw.exe!"
if not exist "!PWEXE!" set "PWEXE=!PYEXE!"
echo      Python:  !PYEXE!

:: -- [3] Visual C++ Runtime (fixes PyQt6 DLL error) ---------------
echo.
echo  [3] Installing Visual C++ Runtime...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; try{Invoke-WebRequest 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile '%TEMP%\vcr.exe' -TimeoutSec 30}catch{}" 2>nul
if exist "%TEMP%\vcr.exe" ( "%TEMP%\vcr.exe" /install /quiet /norestart & timeout /t 6 /nobreak >nul & del "%TEMP%\vcr.exe" >nul 2>&1 & echo      VC++ installed. ) else ( echo      VC++ skipped. )

:: -- [4] Python packages -------------------------------------------
echo.
echo  [4] Installing packages...
"!PYEXE!" -m pip install --upgrade pip setuptools wheel --quiet 2>nul

echo      [4.1] PyQt6 (GUI)...
"!PYEXE!" -m pip install PyQt6 --quiet
if errorlevel 1 "!PYEXE!" -m pip install PyQt6 --force-reinstall --quiet

echo      [4.2] psutil (process monitoring)...
"!PYEXE!" -m pip install psutil --quiet

echo      [4.3] SpeechRecognition...
"!PYEXE!" -m pip install SpeechRecognition --quiet

echo      [4.4] PyAudio (microphone)...
"!PYEXE!" -m pip install pyaudio --quiet 2>nul
if errorlevel 1 (
    "!PYEXE!" -m pip install pipwin --quiet 2>nul
    "!PYEXE!" -m pipwin install pyaudio 2>nul
    if errorlevel 1 echo      PyAudio failed - mic may not work
)

echo      [4.4b] faster-whisper (fast local voice recognition)...
"!PYEXE!" -m pip install faster-whisper --quiet 2>nul
if errorlevel 1 echo      faster-whisper failed - voice will fall back to Google/slower Whisper

echo      [4.5] OpenCV (camera + eye correction)...
"!PYEXE!" -m pip uninstall opencv-python opencv-python-headless -y --quiet >nul 2>&1
"!PYEXE!" -m pip install opencv-contrib-python --quiet
if errorlevel 1 "!PYEXE!" -m pip install --user opencv-contrib-python --quiet

echo      [4.6] scipy (eye warp math)...
"!PYEXE!" -m pip install scipy --quiet

echo      [4.7] Audio capture (system audio / loopback)...
"!PYEXE!" -m pip install sounddevice soundfile numpy --quiet 2>nul
"!PYEXE!" -m pip install pyaudiowpatch --quiet 2>nul
if errorlevel 1 echo      pyaudiowpatch optional - display audio capture may be limited

echo      [4.8] Speech / noise / voice...
"!PYEXE!" -m pip install vosk noisereduce --quiet 2>nul

echo      [4.9] Virtual camera (OBS output)...
"!PYEXE!" -m pip install pyvirtualcam --quiet 2>nul

echo      [4.10] Requests + SSL fix...
"!PYEXE!" -m pip install requests certifi --quiet 2>nul

:: -- [5] Verify ---------------------------------------------------
echo.
echo  [5] Verifying...
"!PYEXE!" -c "import PyQt6.QtWidgets; print('  PyQt6    OK')" 2>nul || echo   PyQt6    FAILED
"!PYEXE!" -c "import psutil; print('  psutil   OK')" 2>nul || echo   psutil   FAILED
"!PYEXE!" -c "import cv2; print('  OpenCV   OK', cv2.__version__)" 2>nul || echo   OpenCV   FAILED
"!PYEXE!" -c "import speech_recognition; print('  SR       OK')" 2>nul || echo   SR       FAILED
"!PYEXE!" -c "import numpy; print('  numpy    OK')" 2>nul || echo   numpy    FAILED - faster-whisper will not work without it
"!PYEXE!" -c "import faster_whisper; print('  faster-whisper OK (fast voice mode)')" 2>nul || echo   faster-whisper NOT installed - voice will use slower fallback
"!PYEXE!" -c "import sounddevice; print('  sounddevice OK')" 2>nul || echo   sounddevice optional
"!PYEXE!" -c "import scipy; print('  scipy    OK')" 2>nul || echo   scipy    optional

:: -- [6] Camera permission -----------------------------------------
echo.
echo  [6] Camera permission...
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam" /v "Value" /t REG_SZ /d "Allow" /f >nul 2>&1
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged" /v "Value" /t REG_SZ /d "Allow" /f >nul 2>&1
echo      Done.

:: -- [7] Shortcut -------------------------------------------------
echo.
echo  [7] Creating desktop shortcut...
del /F /Q "%USERPROFILE%\Desktop\JARVIS.lnk" >nul 2>&1
set "SC=%TEMP%\jsc.ps1"
> "!SC!" echo $ws = New-Object -ComObject WScript.Shell
>> "!SC!" echo $s = $ws.CreateShortcut("$env:USERPROFILE\Desktop\JARVIS.lnk")
>> "!SC!" echo $s.TargetPath = "!PWEXE!"
>> "!SC!" echo $s.Arguments = '"!JDIR!\jarvis_v9.py"'
>> "!SC!" echo $s.WorkingDirectory = "!JDIR!"
>> "!SC!" echo $s.IconLocation = "!JDIR!\jarvis.ico,0"
>> "!SC!" echo $s.WindowStyle = 7
>> "!SC!" echo $s.Save()
powershell -NoProfile -ExecutionPolicy Bypass -File "!SC!" >nul 2>&1
del "!SC!" >nul 2>&1
echo      Shortcut created.

reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "JARVIS" /t REG_SZ /d "\"!PWEXE!\" \"!JDIR!\jarvis_v9.py\"" /f >nul 2>&1
echo      Auto-start registered.

:: -- [8] Launch ----------------------------------------------------
echo.
echo  [8] Launching JARVIS...
start "" "!PWEXE!" "!JDIR!\jarvis_v9.py"
timeout /t 4 /nobreak >nul
tasklist 2>nul | find /i "pythonw.exe" >nul
if not errorlevel 1 (
    echo.
    echo  ==========================================
    echo   SUCCESS! JARVIS is running.
    echo   Hotkeys:
    echo   Ctrl+Alt+H  = hide / show
    echo   Ctrl+H      = hide / show
    echo   Alt         = focus input
    echo   Ctrl (hold) = push to talk
    echo   Space       = send
    echo   Page Up     = bring to front
    echo   Ctrl+Shift+Q = force quit
    echo  ==========================================
) else (
    echo.
    echo  Running with visible console for error diagnosis...
    "!PYEXE!" "!JDIR!\jarvis_v9.py"
)
echo.
pause
endlocal
exit /b 0

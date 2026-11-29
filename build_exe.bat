@echo off
REM Builds a single iPodDropper.exe you can double-click (no Python needed to run it).
REM Needs Python 3.10+ installed (python.org, tick "Add python.exe to PATH").
REM Python 3.12 or 3.13 is the safest choice for building; this picks one if it can.
REM
REM Optional: put ffmpeg.exe in the same folder as iPodDropper.exe so FLAC/OGG/WMA
REM files can be converted to MP3 automatically (MP3, M4A and WAV never need it).

set "PY="
for %%V in (3.13 3.12 3.14 3.11 3.10) do if not defined PY (py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V")
if not defined PY set "PY=python"
echo Using: %PY%

%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt pyinstaller || goto :error
%PY% -m PyInstaller --noconfirm --onefile --windowed --name iPodDropper ^
    --icon assets\icon.ico --add-data "web;web" ^
    --collect-all webview --collect-all pythonnet --collect-all clr_loader ^
    --exclude-module tkinter --exclude-module app_classic ^
    app.py || goto :error

echo.
echo Done. Your program is dist\iPodDropper.exe
pause
exit /b 0

:error
echo.
echo Something went wrong - see the messages above.
pause
exit /b 1

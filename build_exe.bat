@echo off
REM Builds a single iPodDropper.exe you can double-click (no Python needed to run it).
REM Needs Python 3.10+ installed (python.org, tick "Add python.exe to PATH").
REM
REM Optional: put ffmpeg.exe in the same folder as iPodDropper.exe so FLAC/OGG/WMA
REM files can be converted to MP3 automatically (MP3, M4A and WAV never need it).

python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller || goto :error
python -m PyInstaller --noconfirm --onefile --windowed --name iPodDropper ^
    --add-data "web;web" ^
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

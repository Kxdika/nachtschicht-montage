@echo off
title Nachtschicht Montage
cd /d "%~dp0"

rem --- Wurde die ZIP-Datei entpackt? ---
if exist "main.py" goto entpackt
echo.
echo  Bitte die ZIP-Datei zuerst entpacken!
echo.
echo  1. Rechtsklick auf r6-montage.zip
echo  2. "Alle extrahieren ..." waehlen und auf "Extrahieren" klicken
echo  3. Im neuen Ordner r6-montage die Datei start.bat doppelklicken
echo.
pause
exit /b 1
:entpackt

rem --- uv (laedt Python und alle Bausteine automatisch) ---
where uv >nul 2>nul
if %errorlevel%==0 goto start
if exist "%USERPROFILE%\.local\bin\uv.exe" goto pfad
echo Erster Start: Das Hilfsprogramm "uv" wird einmalig installiert ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
:pfad
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

:start
echo.
echo Starte Nachtschicht Montage ...
echo (Beim ersten Start werden alle Bausteine geladen. Das dauert ein paar Minuten.)
echo.
uv run --managed-python --python 3.12 python main.py
if errorlevel 1 (
  echo.
  echo Es ist ein Fehler aufgetreten. Bitte mache einen Screenshot von diesem Fenster.
  pause
)

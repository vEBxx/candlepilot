@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
if exist "%VENV_PY%" goto :run

set "PY_CMD="
py -3 --version >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
  python --version >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
  python3 --version >nul 2>nul && set "PY_CMD=python3"
)
if not defined PY_CMD (
  echo Python wurde nicht gefunden. Bitte Python 3.11 oder neuer installieren:
  echo https://www.python.org/downloads/windows/
  echo Wichtig: beim Installieren den Haken "Add python.exe to PATH" setzen.
  pause
  exit /b 1
)

echo Erstelle virtuelle Umgebung und installiere Abhaengigkeiten ...
%PY_CMD% -m venv .venv
if errorlevel 1 goto :fail
"%VENV_PY%" -m pip install --upgrade pip >nul
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

:run
rem Start ueber den Launcher: er nimmt die aktuelle Version aus current.json (falls vorhanden)
rem und schaltet bei einem schnellen Absturz einmal auf die vorherige Version zurueck.
"%VENV_PY%" launcher.py %*
if errorlevel 1 (
  echo.
  echo Die App wurde mit einem Fehler beendet.
  pause
)
exit /b 0

:fail
echo.
echo Installation fehlgeschlagen. Bitte Internetverbindung pruefen.
pause
exit /b 1

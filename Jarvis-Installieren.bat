@echo off
title Jarvis wird installiert...
echo.
echo  ==============================================
echo   Jarvis wird installiert. Das dauert etwas.
echo   Bitte dieses Fenster offen lassen.
echo  ==============================================
echo.
cd /d "%USERPROFILE%"

where git >nul 2>nul
if errorlevel 1 (
  echo Installiere Git...
  winget install --id Git.Git -e --accept-source-agreements --accept-package-agreements
  set "PATH=%ProgramFiles%\Git\cmd;%PATH%"
)

if exist "%USERPROFILE%\OpenJarvis\.git" (
  cd /d "%USERPROFILE%\OpenJarvis"
  git pull
) else (
  git clone https://github.com/Blueberryfaygo67/OpenJarvis.git "%USERPROFILE%\OpenJarvis"
  cd /d "%USERPROFILE%\OpenJarvis"
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%USERPROFILE%\OpenJarvis\my-jarvis\install.ps1"

echo.
echo  Fertig! Auf dem Desktop liegt jetzt "Jarvis" - doppelklicken zum Starten.
echo  Falls oben rote Fehler stehen: Screenshot machen und Claude schicken.
pause

@echo off
setlocal
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo OpenJarvis Python was not found. Run uv sync first.
  pause
  exit /b 1
)
"%PY%" "%~dp0launch-windows.py"
if errorlevel 1 pause

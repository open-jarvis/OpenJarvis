@echo off
title Jarvis
cd /d "%~dp0.."
set "PATH=%USERPROFILE%\.local\bin;%LOCALAPPDATA%\Programs\Ollama;%PATH%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
pause

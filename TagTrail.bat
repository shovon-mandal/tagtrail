@echo off
cd /d "%~dp0"
title TagTrail
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo  TagTrail is not installed yet. Double-click install.bat first.
  echo.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" launcher.py %*
if errorlevel 1 pause

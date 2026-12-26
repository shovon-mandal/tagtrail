@echo off
cd /d "%~dp0"
title TagTrail update
if not exist ".venv\Scripts\python.exe" (
  echo  TagTrail is not installed yet. Double-click install.bat first.
  pause
  exit /b 1
)
echo  Updating GoogleFindMyTools (your login is kept)...
".venv\Scripts\python.exe" launcher.py --update
pause

@echo off
setlocal
cd /d "%~dp0"
set "HERE=%~dp0"
title TagTrail setup
echo.
echo  ================================================
echo    TagTrail - one time setup
echo  ================================================
echo.

rem ---------- 1. find Python 3.10+ ----------
call :findpy
if defined PY goto havepy

echo  Python was not found on this PC.
where winget >nul 2>nul
if errorlevel 1 goto nowinget
echo  Installing Python 3.12 (this takes a minute)...
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
echo.
echo  Python is installed. Please CLOSE this window and double-click install.bat again.
pause
exit /b 0

:nowinget
echo  Please install Python from https://www.python.org/downloads/
echo  IMPORTANT: tick "Add Python to PATH" during install.
echo  Then double-click install.bat again.
start "" https://www.python.org/downloads/
pause
exit /b 1

:havepy
echo  Using Python: %PY%

rem ---------- 2. private Python environment ----------
if exist ".venv\Scripts\python.exe" goto havevenv
echo  Creating a private Python environment...
%PY% -m venv .venv
if errorlevel 1 goto fail
:havevenv
".venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check -q

rem ---------- 3. TagTrail + GoogleFindMyTools ----------
".venv\Scripts\python.exe" launcher.py --setup
if errorlevel 1 goto fail

rem ---------- 4. Chrome check (needed once, for Google login) ----------
set "CHROME="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME=1"
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME=1"
if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "CHROME=1"
if defined CHROME goto havechrome
echo.
echo  Google Chrome is needed once for the Google login.
where winget >nul 2>nul
if errorlevel 1 (
  echo  Please install Chrome from https://www.google.com/chrome/
  start "" https://www.google.com/chrome/
) else (
  winget install -e --id Google.Chrome --accept-package-agreements --accept-source-agreements
)
:havechrome

rem ---------- 5. shortcuts ----------
echo.
echo  Creating Desktop shortcuts...
call :shortcut "Desktop" "TagTrail" "TagTrail.bat" "" 1
call :shortcut "Desktop" "TagTrail Demo" "TagTrail-demo.bat" "" 1

echo.
choice /c YN /m "  Start TagTrail automatically when Windows starts"
if errorlevel 2 goto noauto
call :shortcut "Startup" "TagTrail" "TagTrail.bat" "--no-browser" 7
echo  Autostart is on. (Run uninstall.bat to turn it off.)
:noauto

echo.
echo  ================================================
echo    Setup finished!
echo    Next: double-click "TagTrail" on your Desktop.
echo    Just want to look around first? Use "TagTrail Demo".
echo  ================================================
echo.
choice /c YN /m "  Start TagTrail now"
if errorlevel 2 exit /b 0
start "TagTrail" "%HERE%TagTrail.bat"
exit /b 0

:fail
echo.
echo  Setup failed. Scroll up to see the error, copy it and ask for help.
pause
exit /b 1

rem ---------- helpers ----------
:findpy
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if not errorlevel 1 (
  set "PY=py -3"
  goto :eof
)
python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if not errorlevel 1 (
  set "PY=python"
  goto :eof
)
goto :eof

:shortcut
rem %1 folder (Desktop/Startup)  %2 name  %3 target bat  %4 arguments  %5 window style
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('%~1'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d '%~2.lnk')); $s.TargetPath=(Join-Path '%HERE%' '%~3'); $s.Arguments='%~4'; $s.WorkingDirectory='%HERE%'; $s.IconLocation=(Join-Path '%HERE%' 'static\tagtrail.ico'); $s.WindowStyle=%~5; $s.Save()"
goto :eof

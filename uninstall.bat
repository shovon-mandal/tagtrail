@echo off
setlocal
cd /d "%~dp0"
title TagTrail uninstall
echo  Removing TagTrail shortcuts (Desktop + autostart)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "foreach($f in 'Desktop','Startup'){ foreach($n in 'TagTrail','TagTrail Demo'){ $p=Join-Path ([Environment]::GetFolderPath($f)) ($n+'.lnk'); if(Test-Path $p){ Remove-Item $p } } }"
echo  Done.
echo.
echo  Your location history (tagtrail.db) and Google login are still in this folder.
echo  To remove TagTrail completely, delete this whole folder.
pause

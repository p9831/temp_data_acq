@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -InstallFFmpeg
set "setup_exit=%ERRORLEVEL%"
if not "%setup_exit%"=="0" echo Setup failed. See the details above.
pause
exit /b %setup_exit%

@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
where py >nul 2>nul
if errorlevel 1 (
  python launch.py demo %*
) else (
  py -3.11 launch.py demo %*
)
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%

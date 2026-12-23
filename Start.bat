@echo off
setlocal
title Starlord - TLauncher - Minecraft 1.20.1 - LAN 25565
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
where py >nul 2>nul
if errorlevel 1 (
  python launch.py start %*
) else (
  py -3.11 launch.py start %*
)
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%

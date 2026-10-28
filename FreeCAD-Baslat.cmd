@echo off
setlocal
cd /d "%~dp0"
call pixi run freecad
if errorlevel 1 pause
endlocal

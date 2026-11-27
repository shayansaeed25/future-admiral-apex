@echo off
rem Runs the engine without any PYTHONPATH setup. Usage: unified scan
set "PYTHONPATH=%~dp0src"
where py >nul 2>nul
if %errorlevel%==0 (py -3 -m unified %*) else (python -m unified %*)

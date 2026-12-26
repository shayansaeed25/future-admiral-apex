@echo off
rem Runs only the Auto Paper Desk loop (no browser). Open the terminal separately to watch it.
setlocal
cd /d "%~dp0"
set "PYCMD=python"
where python >nul 2>nul || set "PYCMD=py -3"
set "PYTHONPATH=src"
%PYCMD% -m unified desk run %*
pause

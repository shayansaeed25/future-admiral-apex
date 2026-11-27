@echo off
setlocal EnableExtensions
title Northline Apex Enterprise
cd /d "%~dp0"

echo ============================================================
echo   NORTHLINE APEX ENTERPRISE - Institutional Crypto Terminal
echo ============================================================
echo.

set "PYCMD="
where python >nul 2>nul && set "PYCMD=python"
if not defined PYCMD where py >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD if exist "C:\msys64\ucrt64\bin\python.exe" set "PYCMD=C:\msys64\ucrt64\bin\python.exe"
if not defined PYCMD (
    echo [ERROR] Python 3.11 or newer was not found. Install it from python.org and tick "Add to PATH".
    pause
    exit /b 1
)

%PYCMD% -c "import numpy, requests" >nul 2>nul
if errorlevel 1 (
    echo Installing required packages - one time only...
    %PYCMD% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Package install failed. Check your internet connection.
        pause
        exit /b 1
    )
)

if not exist ".env" if exist ".env.example" copy /y ".env.example" ".env" >nul

set "PYTHONPATH=src"
echo Starting on http://127.0.0.1:43123  - press Ctrl+C to stop.
echo.
%PYCMD% -m unified serve --open %*
if errorlevel 1 (
    echo.
    echo [!] The terminal stopped with an error. Read the message above.
    pause
)
endlocal

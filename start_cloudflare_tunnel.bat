@echo off
setlocal EnableExtensions
title Northline Apex - Secure Cloudflare Tunnel
cd /d "%~dp0"

echo ============================================================
echo   NORTHLINE APEX - SECURE REMOTE ACCESS (Cloudflare Tunnel)
echo ============================================================
echo.

set "PYCMD="
where python >nul 2>nul && set "PYCMD=python"
if not defined PYCMD where py >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD (
    echo [ERROR] Python 3.11 or newer was not found.
    pause
    exit /b 1
)
set "PYTHONPATH=src"
if not exist ".env" if exist ".env.example" copy /y ".env.example" ".env" >nul

where cloudflared >nul 2>nul
if errorlevel 1 (
    echo cloudflared is not installed. Installing with winget - one time only...
    winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
    echo.
    echo Installed. Close this window and double-click start_cloudflare_tunnel.bat again.
    pause
    exit /b 0
)

rem An access key is MANDATORY for remote access. It is created once and stored in .env.
for /f "delims=" %%T in ('%PYCMD% -m unified token --save') do set "APEX_KEY=%%T"
echo.
echo   YOUR ACCESS KEY (needed on your phone):  %APEX_KEY%
echo   Keep it private. Anyone with the link AND this key can control your terminal.
echo.

start "Northline Apex Terminal" cmd /c "%~dp0start_terminal.bat"
timeout /t 8 /nobreak >nul
echo Opening the tunnel. Look for the https://....trycloudflare.com link below.
cloudflared tunnel --url http://127.0.0.1:43123
pause
endlocal

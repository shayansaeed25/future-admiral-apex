@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo ============================================================
echo   Pull the 24/7 cloud state (signals, leaderboard) to this PC
echo ============================================================
where git >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Git is not installed.
    pause
    exit /b 1
)
rem The cloud (GitHub Actions) is the source of truth for state\*.json. Local copies are backed up first,
rem so a merge conflict can never block the pull or silently lose your local journal.
set "STAMP=%DATE:/=-%_%TIME::=-%"
set "STAMP=%STAMP: =0%"
if exist state (
    xcopy /e /i /y state "state_backup_%STAMP%" >nul
    echo Backed up local state to state_backup_%STAMP%
)
git fetch origin
if errorlevel 1 (
    echo [ERROR] Could not reach GitHub.
    pause
    exit /b 1
)
git checkout origin/main -- state
git pull --rebase --autostash
echo.
echo Done. Local terminal now matches your 24/7 cloud state.
echo (Hand-tracked desk trades that only existed on this PC are in the backup folder.)
pause
endlocal

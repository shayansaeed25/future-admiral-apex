@echo off
cd /d "%~dp0"
echo Syncing latest 24/7 Cloud signals & portfolio state from GitHub...
git pull --rebase
echo Done! Local terminal now matches your 24/7 Cloud state.
pause

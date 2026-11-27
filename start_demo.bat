@echo off
rem Offline preview with synthetic data. Uses its own state folder, your real journal is never touched.
cd /d "%~dp0"
call start_terminal.bat --demo-data %*

@echo off
rem Opens the terminal AND runs the Auto Paper Desk inside it (paper money only). Keep this window open.
cd /d "%~dp0"
call start_terminal.bat --desk %*

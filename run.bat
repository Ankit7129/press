@echo off
REM ADP810 Live Pressure Dashboard - one-click launcher (fully offline)
REM Uses the portable Python bundled in runtime\ - nothing to install.
cd /d "%~dp0"
start "" "http://127.0.0.1:8765"
runtime\python\python.exe server.py
pause

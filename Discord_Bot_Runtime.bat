@echo off
title SkoefieBOT Terminal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up Python...
    py -3 -m venv .venv || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo Could not set up Python. Install it from https://www.python.org/downloads/ and try again.
    pause
    exit /b 1
)

echo Checking for updates...
".venv\Scripts\python.exe" -m pip install --quiet --upgrade -r requirements.txt

echo Starting SkoefieBOT...
".venv\Scripts\python.exe" bot.py

echo.
echo The bot has stopped or crashed. Check the error above.
pause

@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [XunYu] Creating venv .venv ...
    py -3 -m venv .venv 2>nul
    if not exist ".venv\Scripts\python.exe" python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo [XunYu] Failed to create .venv. Make sure Python 3.10+ is installed and in PATH.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo [XunYu] Dependencies installed. Double-click run.bat to start.
pause

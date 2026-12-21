@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [XunYu] Missing .venv. Please run the install-deps bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "main.py"
echo.
echo [XunYu] App exited. If red errors appear above, screenshot them to the assistant.
pause

@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.bat first.
    pause
    exit /b 1
)
rem Opens your browser by itself: the setup page the first time, then the chat.
".venv\Scripts\python.exe" -m app %*
pause

@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.bat first.
    pause
    exit /b 1
)
rem Optional: drag nothing; or run "test_gemini.bat model-name" to test a different model.
".venv\Scripts\python.exe" scripts\test_gemini.py %*
echo.
pause

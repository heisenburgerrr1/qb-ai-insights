@echo off
setlocal
cd /d "%~dp0"
echo.
echo === QB AI Insights - one-time setup ===
echo.

rem Prefer the "py" launcher that the python.org installer adds.
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY goto :nopython

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto :nopython

if not exist ".venv\Scripts\python.exe" (
    echo Creating a private Python environment in .venv ...
    %PY% -m venv .venv
)
if not exist ".venv\Scripts\python.exe" goto :fail

echo Installing packages (this takes a minute the first time) ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto :fail

".venv\Scripts\python.exe" scripts\setup_env.py
if errorlevel 1 goto :fail

echo.
echo Setup complete. Next: double-click run.bat
echo.
pause
exit /b 0

:nopython
echo Python 3.10 or newer was not found.
echo Install it from https://www.python.org/downloads/windows/
echo and tick "Add python.exe to PATH" in the installer, then run setup.bat again.
pause
exit /b 1

:fail
echo.
echo Setup failed. Read the messages above, or see Troubleshooting in README.md.
pause
exit /b 1

@echo off
setlocal
cd /d "%~dp0"
echo.
echo === Build the QB AI Insights Windows installer ===
echo This takes a few minutes. You only need to do it once per new version.
echo.

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY goto :nopython

if not exist ".venv-build\Scripts\python.exe" (
    echo Creating a separate build environment in .venv-build ...
    %PY% -m venv .venv-build
)
if not exist ".venv-build\Scripts\python.exe" goto :fail
".venv-build\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller
if errorlevel 1 goto :fail

echo Building the program with PyInstaller ...
".venv-build\Scripts\python.exe" -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\qb_ai_insights.spec
if errorlevel 1 goto :fail
echo Program built: dist\QB AI Insights\QB AI Insights.exe

set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" goto :noinno

echo Building the installer with Inno Setup ...
"%ISCC%" /Q packaging\installer.iss
if errorlevel 1 goto :fail
echo.
echo Done. Installer: dist\QB-AI-Insights-Setup-0.9.0.exe
echo Copy that one file to any Windows PC and double-click it.
pause
exit /b 0

:noinno
echo.
echo The program was built, but Inno Setup 6 is not installed, so no installer was made.
echo Install it from https://jrsoftware.org/isdl.php and run build_installer.bat again.
echo (You can already test dist\QB AI Insights\QB AI Insights.exe directly.)
pause
exit /b 1

:nopython
echo Python 3.10 or newer was not found. Run setup.bat first.
pause
exit /b 1

:fail
echo.
echo Build failed. Read the messages above.
pause
exit /b 1

@echo off
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"
set "HOST_PYTHON=%~dp0..\.venv\Scripts\python.exe"
if exist "%~dp0.venv\Scripts\python.exe" set "HOST_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%HOST_PYTHON%" (
    echo Python environment missing. See README.md in the parent folder.
    pause
    exit /b 1
)
"%HOST_PYTHON%" "%~dp0app\main.py" %*
set "HOST_RESULT=%errorlevel%"
if not "%HOST_RESULT%"=="0" pause
exit /b %HOST_RESULT%

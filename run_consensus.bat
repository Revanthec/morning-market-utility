@echo off
REM AI Consensus Analyzer - Windows one-click launcher
REM Compares AI analysis files dropped in ai_inputs\YYYY-MM-DD\ and writes reports\YYYY-MM-DD_consensus.html
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python 3 is not installed. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo First run: creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Could not create .venv
    pause
    exit /b 1
  )
)
if not exist ".venv\.deps_installed" (
  echo Installing required packages ^(first run only^)...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Package installation failed. Check your internet connection.
    pause
    exit /b 1
  )
  type nul > ".venv\.deps_installed"
)
if not exist "ai_inputs" mkdir "ai_inputs"
".venv\Scripts\python.exe" ai_consensus.py %*
echo.
pause

@echo off
rem Starts the Atlas data extractor and opens it in your browser (http://127.0.0.1:8090).
rem Uses the Python bundled in this folder; from a plain git clone it makes a .venv the first time.
setlocal
cd /d "%~dp0"
set "PY=python\python.exe"
if exist "%PY%" goto run
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto run
echo First run: setting up Python packages (needs Python 3.12 installed, takes a minute)...
py -3.12 -m venv .venv 2>nul || python -m venv .venv
if not exist "%PY%" (
  echo Could not find Python. Download the release zip instead, it has Python inside.
  pause
  exit /b 1
)
"%PY%" -m pip install --disable-pip-version-check -q -r requirements.txt
:run
echo Atlas Data Extractor is running. Keep this window open; close it to stop.
"%PY%" "app\add_company.py" %*
if errorlevel 1 pause

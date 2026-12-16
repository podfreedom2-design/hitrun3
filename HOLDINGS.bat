@echo off
rem open the P3 holdings input form (local, 127.0.0.1 only) - type the numbers, press Save
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set PYTHONWARNINGS=ignore
cd /d "%~dp0"
set PY=".venv\Scripts\python.exe"
if not exist .venv\Scripts\python.exe (
  echo [setup] creating .venv with Python 3.11 ...
  py -3.11 -m venv .venv
  %PY% -m pip install -r requirements.txt
)
%PY% holdings_editor.py
if errorlevel 1 pause

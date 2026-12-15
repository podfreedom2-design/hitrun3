@echo off
rem rebuild dashboard from current cache/results and open it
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
%PY% dashboard.py
if not defined HITRUN_NO_OPEN start "" "%~dp0out\dashboard.html"
if not defined HITRUN_NO_OPEN pause

@echo off
rem fetch / refresh latest prices into data\cache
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
%PY% data.py refresh
if not defined HITRUN_NO_OPEN pause

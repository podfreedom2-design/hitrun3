@echo off
rem HitRun P3 helper. Usage: run.bat setup | test | backtest | refresh | signal | dashboard | notify
rem Or double-click SETUP.bat / SIGNAL.bat / BACKTEST.bat / DASHBOARD.bat / TEST.bat / NOTIFY.bat / FETCH.bat
cd /d "%~dp0"
set PY=.venv\Scripts\python.exe
if "%1"=="setup" ( py -3.11 -m venv .venv && %PY% -m pip install -r requirements.txt && goto end )
if "%1"=="test" ( %PY% -m pytest -q tests && goto end )
if "%1"=="backtest" ( %PY% backtest.py && %PY% dashboard.py --no-signal && goto end )
if "%1"=="refresh" ( %PY% data.py refresh && goto end )
if "%1"=="signal" (
  call "%~dp0SIGNAL.bat" %2 %3 %4 %5 %6 %7 %8 %9
  exit /b
)
if "%1"=="dashboard" ( %PY% dashboard.py && goto end )
if "%1"=="notify" (
  call "%~dp0NOTIFY.bat" %2 %3 %4 %5 %6 %7 %8 %9
  exit /b
)
echo usage: run.bat setup ^| test ^| backtest ^| refresh ^| signal ^| dashboard ^| notify
echo Or double-click SETUP.bat first, then SIGNAL.bat
:end
if not defined HITRUN_NO_OPEN pause

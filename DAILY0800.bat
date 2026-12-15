@echo off
rem Daily 08:00 job (Task Scheduler): refresh + signal from holdings.json + Telegram + log. Unattended, no prompts.
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set PYTHONWARNINGS=ignore
cd /d "%~dp0"
if not exist results mkdir results
if not exist .venv\Scripts\python.exe (
  echo [%date% %time%] .venv missing >> results\notify_log.txt
  exit /b 3
)
".venv\Scripts\python.exe" daily_notify.py %* >> results\daily0800_stdout.txt 2>&1
exit /b %errorlevel%

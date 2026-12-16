@echo off
setlocal
rem refresh + signal + Telegram (needs .env) + dashboard
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set PYTHONWARNINGS=ignore
cd /d "%~dp0"
set PY=".venv\Scripts\python.exe"
if not exist .venv\Scripts\python.exe (
  echo [setup] creating .venv with Python 3.11 ...
  py -3.11 -m venv .venv || exit /b 1
  %PY% -m pip install -r requirements.txt || exit /b 1
)
if not "%~1"=="" (
  %PY% live_signal.py --refresh --notify --json results\current_signal.json %* || goto failed
) else if exist holdings.json (
  %PY% live_signal.py --refresh --notify --json results\current_signal.json --holdings holdings.json || goto failed
) else (
  %PY% live_signal.py --refresh --notify --json results\current_signal.json || goto failed
)
%PY% dashboard.py --no-signal || goto failed
if not defined HITRUN_NO_OPEN start "" "%~dp0out\dashboard.html"
if not defined HITRUN_NO_OPEN pause
exit /b 0

:failed
echo.
echo ===== FAILED / ผิดพลาด: ระบบหยุดทำงาน ไม่ออกใบสั่ง ===== 
echo Signal stopped. Do NOT use any old order sheet from a previous run.
echo อย่าใช้ใบสั่งเก่าที่ค้างจากรอบก่อน
echo If holdings.json is missing: copy holdings.example.json to holdings.json and fill in your real cash and positions.
echo ถ้าไม่มี holdings.json: คัดลอก holdings.example.json เป็น holdings.json แล้วใส่เงินสดและหุ้นจริง (ใช้ --fresh เฉพาะลงทุนครั้งแรก)
%PY% dashboard.py --no-signal
if not defined HITRUN_NO_OPEN pause
exit /b 1

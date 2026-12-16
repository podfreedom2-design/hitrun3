"""Daily Telegram job (fix 8) - run by Windows Task Scheduler at 08:00 Bangkok via DAILY0800.bat.

  python daily_notify.py               # refresh data, compute the signal from holdings.json, send it to Telegram, log the run
  python daily_notify.py --dry-run     # same, but nothing is sent (credentials are only checked for presence)
  python daily_notify.py --no-refresh  # use the cached data (tests / offline)

Every run appends one block to results/notify_log.txt: timestamp (Bangkok), signal exit code, Telegram HTTP status per
message and the overall result. The log never contains the bot token or chat id (they only come from the environment or .env).
If holdings.json has "simulated": true the message is labelled SIMULATED (the holdings editor drops that flag on Save,
so the label disappears automatically once real numbers are saved). The signal is the intra-month dry run unless the
order sheet itself says otherwise - the official rebalance signal is the month-end one (after 17:00 Bangkok).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd

import notify
from config import ROOT

LOG = ROOT / "results" / "notify_log.txt"
CHUNK = 3800


def bkk_now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="Asia/Bangkok")


def log(lines, path: Path = LOG) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def split_message(text: str, limit: int = CHUNK) -> list[str]:
    """Split on line boundaries so every Telegram message stays under the 4096-char API limit."""
    out, cur = [], ""
    for ln in text.split("\n"):
        while len(ln) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(ln[:limit])
            ln = ln[limit:]
        if len(cur) + len(ln) + 1 > limit and cur:
            out.append(cur)
            cur = ""
        cur = cur + ("\n" if cur else "") + ln
    if cur:
        out.append(cur)
    return out


def is_simulated(holdings_path: Path) -> bool:
    try:
        h = json.loads(Path(holdings_path).read_text(encoding="utf-8-sig"))
        return bool(h.get("simulated")) if isinstance(h, dict) else False
    except (OSError, ValueError):
        return False


def header(simulated: bool, now: pd.Timestamp, ok: bool) -> str:
    L = [f"HitRun P3 daily {now.strftime('%a %d %b %Y %H:%M')} (Bangkok)"]
    if simulated:
        L.append("SIMULATED HOLDINGS / พอร์ตจำลอง (150,000 THB ต่อฝั่ง) - ไม่ใช่เงินจริง. "
                 "Copy the orders and scale them to your real amounts yourself. / คัดลอกคำสั่งแล้วปรับตามจำนวนเงินจริงเอง")
    else:
        L.append("Holdings: from holdings.json (real numbers). Verify before trading.")
    L.append("INTRA-MONTH signal (preview only, may change). OFFICIAL month-end signal = last session of the month, computed after "
             "17:00 Bangkok. / สัญญาณระหว่างเดือน ใช้ดูเฉยๆ ของจริงคำนวณปลายเดือนหลัง 17:00")
    if not ok:
        L.append("!! SIGNAL RUN FAILED OR BLOCKED - do NOT trade from this message. / ระบบผิดพลาดหรือบล็อก ห้ามใช้ใบสั่งนี้")
    L.append("=" * 40)
    return "\n".join(L)


def extract_sheet(out: str) -> str:
    """live_signal --refresh prints 70+ progress lines before the order sheet; keep only the sheet (from the 'HitRun' line)."""
    lines = out.strip().split("\n")
    start = next((i for i, ln in enumerate(lines) if ln.startswith("HitRun ")), None)
    if start is None:                      # no sheet (blocked / failed): keep the tail so the reason is visible
        return "\n".join(lines[-25:]).strip()
    return "\n".join(ln for ln in lines[start:] if not ln.startswith("wrote ")).strip()


def run_signal(holdings: Path, refresh: bool, json_out: Path) -> tuple[int, str, str]:
    cmd = [sys.executable, str(ROOT / "live_signal.py")]
    if refresh:
        cmd.append("--refresh")
    cmd += ["--json", str(json_out)]
    if holdings.exists():
        cmd += ["--holdings", str(holdings)]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=900)
    return p.returncode, p.stdout, p.stderr


def run(argv=None, *, log_path: Path = LOG, now=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--holdings", default=str(ROOT / "holdings.json"))
    ap.add_argument("--json", default=str(ROOT / "results" / "current_signal.json"))
    a = ap.parse_args(argv)
    now = pd.Timestamp(now) if now is not None else bkk_now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    hp = Path(a.holdings)
    try:
        rc, out, err = run_signal(hp, not a.no_refresh, Path(a.json))
    except (OSError, subprocess.SubprocessError) as exc:
        rc, out, err = 99, "", f"{type(exc).__name__}: {exc}"
    ok = rc == 0
    body = extract_sheet(out) if out.strip() else ""
    if not ok:
        body = (body + "\n" if body else "") + "EXIT CODE " + str(rc) + ("\n" + err.strip()[-1200:] if err.strip() else "")
    msg = header(is_simulated(hp), now, ok) + "\n" + body
    parts = split_message(msg)
    results = []
    creds = notify.credentials()
    if a.dry_run:
        print(msg)
        log([f"[{stamp} Bangkok] signal_rc={rc} messages={len(parts)} DRY-RUN (nothing sent; credentials "
             f"{'present' if creds[0] and creds[1] else 'MISSING'}) result={'OK' if ok else 'FAILED'}"], log_path)
        return 0 if ok else 1
    if not (creds[0] and creds[1]):
        log([f"[{stamp} Bangkok] signal_rc={rc} telegram=SKIPPED credentials MISSING (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in "
             f"{ROOT / '.env'} or the user environment) result=FAILED"], log_path)
        print("Telegram credentials missing - nothing sent")
        return 2
    for i, part in enumerate(parts, 1):
        prefix = f"({i}/{len(parts)}) " if len(parts) > 1 else ""
        results.append(notify.send_detailed(prefix + part, a.dry_run))
    sent_ok = all(r["ok"] for r in results)
    sts = ",".join(str(r["http_status"]) if r["http_status"] is not None else ("dry" if a.dry_run else "none") for r in results)
    errs = "; ".join(r["error"] for r in results if r["error"] and not a.dry_run)
    log([f"[{stamp} Bangkok] signal_rc={rc} messages={len(parts)} telegram_http={sts} telegram_ok={sent_ok}"
         f"{' DRY-RUN' if a.dry_run else ''} result={'OK' if (sent_ok and ok) else 'FAILED'}" + (f" error={errs}" if errs else "")], log_path)
    print("sent" if sent_ok and not a.dry_run else ("dry-run" if a.dry_run else "send failed"), f"(signal rc={rc}, http={sts})")
    return 0 if (sent_ok and ok) else 1


if __name__ == "__main__":
    sys.exit(run())

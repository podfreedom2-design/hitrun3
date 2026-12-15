"""Optional Telegram notification. Credentials come ONLY from environment variables or a local .env file:
    TELEGRAM_BOT_TOKEN , TELEGRAM_CHAT_ID
Nothing is hardcoded and the token is never printed or logged (error text is scrubbed).
Usage:  python notify.py --text "hello" [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from config import ROOT


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env reader (KEY=VALUE per line). Existing environment variables win."""
    p = path or ROOT / ".env"
    if not p.exists():
        return
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def credentials() -> tuple[str | None, str | None]:
    load_dotenv()
    return os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")


def send(text: str, dry_run: bool = False) -> bool:
    token, chat = credentials()
    if dry_run:
        print("[notify dry-run] would send %d chars to Telegram (credentials %s)" %
              (len(text), "present" if token and chat else "MISSING"))
        print(text)
        return True
    if not token or not chat:
        print("[notify] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set -> skipped (see .env.example)")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=20) as resp:
            ok = bool(json.loads(resp.read()).get("ok"))
        print("[notify] sent" if ok else "[notify] Telegram API returned ok=false")
        return ok
    except Exception as e:  # scrub token from any exception text
        msg = str(e).replace(token, "***")
        print(f"[notify] failed: {type(e).__name__}: {msg}")
        return False


def send_detailed(text: str, dry_run: bool = False) -> dict:
    """Like send() but reports what happened, for logging. Never contains the token or chat id.
    -> {"ok": bool, "http_status": int|None, "credentials": "present"|"MISSING", "error": str|None}"""
    token, chat = credentials()
    res = {"ok": False, "http_status": None, "credentials": "present" if token and chat else "MISSING", "error": None}
    if not token or not chat:
        res["error"] = "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set"
        return res
    if dry_run:
        res.update(ok=True, error="dry-run: nothing sent")
        return res
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=20) as resp:
            res["http_status"] = resp.status
            res["ok"] = bool(json.loads(resp.read()).get("ok"))
            if not res["ok"]:
                res["error"] = "Telegram API returned ok=false"
    except urllib.error.HTTPError as e:
        res["http_status"] = e.code
        res["error"] = f"HTTPError {e.code}"
    except Exception as e:  # scrub secrets from any exception text
        res["error"] = (f"{type(e).__name__}: {e}").replace(token, "***").replace(str(chat), "***")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    return 0 if send(a.text, a.dry_run) else 1


if __name__ == "__main__":
    sys.exit(main())

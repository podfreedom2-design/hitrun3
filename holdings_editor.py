"""Local holdings editor for the P3 dashboard (fix 7).

  python holdings_editor.py                # serves http://127.0.0.1:8765/ and opens it in the browser
  python holdings_editor.py --port 8800 --no-open

A tiny web page (Python standard library only) with typed fields for both accounts. "Save" validates the numbers with
the SAME rules live_signal.py uses (live_signal.validate_holdings / load_holdings) and only then writes holdings.json
(UTF-8, no BOM). The previous file is copied to results/holdings_backups/ first. It never talks to a broker, never
sends anything out, and listens on 127.0.0.1 only (this PC). Stop it with Ctrl+C or by closing the window.
"""
from __future__ import annotations

import argparse
import hmac
import html
import json
import math
import os
import re
import secrets
import sys
import threading
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pandas as pd

import live_signal as ls
from config import ROOT, load_config, load_universe, resolve
from dashboard import CSS, OUT_DEFAULT

HOLDINGS_PATH = ROOT / "holdings.json"
BACKUP_DIR = ROOT / "results" / "holdings_backups"
DEFAULT_PORT = 8765
MAX_BODY = 64 * 1024
US_PREFILL = ("QQQ", "GLDM", "SGOV")
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9&.\-]{0,14}$")
KNOWN_US_PRICED = {"QQQ", "GLDM", "GLD", "SGOV"}


def _bkk_now() -> pd.Timestamp:
    return ls._bangkok_now()


def _fmt_bkk(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def _plain(x) -> str:
    """Number -> text for an input box (no exponent, no trailing .0 noise)."""
    if x is None:
        return ""
    if isinstance(x, bool):
        return str(int(x))
    f = float(x)
    if f.is_integer():
        return str(int(f))
    return format(f, "f").rstrip("0").rstrip(".") or "0"


def _out_num(f: float):
    return int(f) if float(f).is_integer() else f


# ----------------------------------------------------------------------------- reading the current file
def read_current(path: Path = HOLDINGS_PATH):
    """-> (holdings dict | None, error text | None). A missing file is not an error."""
    path = Path(path)
    if not path.exists():
        return None, None
    try:
        h = ls.load_holdings(path)
        errs = ls.validate_holdings(h)
        if errs:
            return h, "; ".join(errs)
        return h, None
    except (OSError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def form_values_from_holdings(h: dict | None) -> dict:
    """Holdings dict -> the values shown in the form (strings)."""
    h = h or {}
    th = h.get("thai") if isinstance(h.get("thai"), dict) else {}
    us = h.get("us") if isinstance(h.get("us"), dict) else {}
    thai_rows = [(str(k), _plain(v)) for k, v in (th.get("positions") or {}).items()]
    us_rows = [(str(k), _plain(v)) for k, v in (us.get("positions") or {}).items()]
    have = {k.strip().upper() for k, _ in us_rows}
    for sym in US_PREFILL:
        if sym not in have:
            us_rows.append((sym, "0"))
    order = {s: i for i, s in enumerate(US_PREFILL)}
    us_rows.sort(key=lambda r: order.get(r[0].strip().upper(), 99))
    return {"cash_thb": _plain(th.get("cash_thb", 0)), "gold_baht": _plain(th.get("gold_baht", 0)),
            "cash_usd": _plain(us.get("cash_usd", 0)), "thai_rows": thai_rows, "us_rows": us_rows}


# ----------------------------------------------------------------------------- parsing + validation
_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_CURRENCY_WORDS = re.compile(r"(฿|\$|บาท|ดอลลาร์|ดอลล่าร์|thb|usd|baht|dollars?)", re.I)


def clean_number_text(text) -> str:
    """What people really type: '150,000', '150 000', '๑๕๐๐๐๐', '150000 บาท', '$4,402.58', full-width digits, NBSP."""
    t = unicodedata.normalize("NFKC", str(text or "")).translate(_THAI_DIGITS)
    t = _CURRENCY_WORDS.sub("", t)
    return re.sub(r"[,\s_]", "", t)


def _parse_number(text: str, label: str, errors: list, section: str, allow_blank_zero: bool = True):
    t = clean_number_text(text)
    if t == "":
        if allow_blank_zero:
            return 0.0
        errors.append((section, f"{label}: ต้องกรอกตัวเลข / a number is required"))
        return None
    try:
        v = float(t)
    except ValueError:
        errors.append((section, f"{label}: '{text.strip()}' ไม่ใช่ตัวเลข / is not a number"))
        return None
    if not math.isfinite(v):
        errors.append((section, f"{label}: '{text.strip()}' ใช้ไม่ได้ / not allowed"))
        return None
    if v < 0:
        errors.append((section, f"{label}: ห้ามติดลบ / must not be negative"))
        return None
    return v


def _rows(syms, qtys):
    n = max(len(syms), len(qtys))
    out = []
    for i in range(n):
        s = syms[i] if i < len(syms) else ""
        q = qtys[i] if i < len(qtys) else ""
        if s.strip() == "" and q.strip() == "":
            continue
        out.append((s, q))
    return out


def parse_form(fields: dict, cfg: dict | None = None, universe: set | None = None):
    """Form fields (name -> list of strings) -> (holdings | None, errors [(section, msg)], notes [msg], echo values).
    holdings is None whenever there is any error: nothing may be written then."""
    cfg = cfg or {}
    errors: list = []
    notes: list = []

    def one(name):
        v = fields.get(name) or [""]
        return v[0]

    echo = {"cash_thb": one("cash_thb"), "gold_baht": one("gold_baht"), "cash_usd": one("cash_usd"),
            "thai_rows": _rows(fields.get("th_sym") or [], fields.get("th_qty") or []),
            "us_rows": _rows(fields.get("us_sym") or [], fields.get("us_qty") or [])}
    cash_thb = _parse_number(echo["cash_thb"], "เงินสดไทย / Thai cash (THB)", errors, "thai")
    gold = _parse_number(echo["gold_baht"], "ทอง THGOLD / gold (บาทน้ำหนัก, baht-weight)", errors, "thai")
    cash_usd = _parse_number(echo["cash_usd"], "เงินสดสหรัฐ / US cash (USD)", errors, "us")

    ignored = {x.upper() for x in (cfg.get("us", {}) or {}).get("ignore_symbols", ["QQQM"])} or {"QQQM"}
    thai_pos: dict = {}
    for s, q in echo["thai_rows"]:
        sym = s.strip().upper().removesuffix(".BK")
        if not sym:
            errors.append(("thai", "แถวหุ้นไทยไม่มีชื่อหุ้น / a Thai row has shares but no ticker"))
            continue
        if not TICKER_RE.match(sym):
            errors.append(("thai", f"ชื่อหุ้นไม่ถูกต้อง / invalid ticker: '{s.strip()}'"))
            continue
        v = _parse_number(q, f"จำนวนหุ้น {sym} / shares of {sym}", errors, "thai", allow_blank_zero=False)
        if v is None:
            continue
        if v != int(v):
            errors.append(("thai", f"{sym}: หุ้นไทยต้องเป็นจำนวนเต็ม (ไม่มีทศนิยม) / Thai shares must be whole numbers, got {q.strip()}"))
            continue
        if sym in thai_pos:
            errors.append(("thai", f"{sym} ซ้ำกัน / entered twice - combine into one row"))
            continue
        thai_pos[sym] = int(v)
        if universe is not None and sym not in universe:
            notes.append(("thai", f"{sym} ไม่อยู่ในรายชื่อหุ้นที่ระบบมีราคา (data/universe_thai.txt) — ใบสั่งอาจถูกบล็อกเพราะไม่มีราคา / "
                                  f"not in the system's price universe, the order sheet may block for missing price"))

    us_pos: dict = {}
    for s, q in echo["us_rows"]:
        sym = s.strip().upper()
        if not sym:
            errors.append(("us", "แถว US ไม่มีชื่อหุ้น / a US row has a quantity but no ticker"))
            continue
        if not TICKER_RE.match(sym):
            errors.append(("us", f"ชื่อหุ้นไม่ถูกต้อง / invalid ticker: '{s.strip()}'"))
            continue
        if sym in ignored:
            notes.append(("us", f"{sym} ไม่ถูกบันทึก: เป็นกอง DCA ส่วนตัว ไม่ใช่ส่วนของ P3 ระบบไม่แตะ / "
                                f"{sym} was NOT saved: it is your personal DCA pot, not part of P3 (never traded here)"))
            continue
        v = _parse_number(q, f"จำนวนหุ้น {sym} / shares of {sym}", errors, "us", allow_blank_zero=False)
        if v is None:
            continue
        if sym in us_pos:
            errors.append(("us", f"{sym} ซ้ำกัน / entered twice - combine into one row"))
            continue
        us_pos[sym] = _out_num(v)
        if sym not in KNOWN_US_PRICED and v > 0:
            notes.append(("us", f"{sym}: ระบบมีราคาเฉพาะ QQQ / GLDM / SGOV — ถ้าถือ {sym} ใบสั่งอาจถูกบล็อกจนกว่าจะมีไฟล์ราคา / "
                                f"only QQQ / GLDM / SGOV are priced by default; holding {sym} may block the order sheet"))

    if errors:
        return None, errors, notes, echo
    holdings = {"thai": {"cash_thb": _out_num(cash_thb), "positions": thai_pos, "gold_baht": float(gold)},
                "us": {"cash_usd": _out_num(cash_usd), "positions": us_pos}}
    # the same validation live_signal applies to holdings.json
    for msg in ls.validate_holdings(holdings):
        errors.append(("general", msg))
    if errors:
        return None, errors, notes, echo
    return holdings, errors, notes, echo


# ----------------------------------------------------------------------------- saving
def save_holdings(holdings: dict, path: Path = HOLDINGS_PATH, backup_dir: Path = BACKUP_DIR, now=None) -> dict:
    """Validate (again), write via a temp file that is re-read with the CLI loader, back up the old file, then replace.
    Returns {"saved_at", "backup"}. Raises ValueError (nothing written) when the data is invalid."""
    path, backup_dir = Path(path), Path(backup_dir)
    errs = ls.validate_holdings(holdings)
    if errs:
        raise ValueError("; ".join(errs))
    now = pd.Timestamp(now) if now is not None else _bkk_now()
    text = json.dumps(holdings, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))            # UTF-8, no BOM
    try:
        back = ls.load_holdings(tmp)
        if back != holdings or ls.validate_holdings(back):
            raise ValueError("written file did not read back identically")
        backup = None
        if path.exists():
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / f"holdings_{now.strftime('%Y%m%d_%H%M%S')}.json"
            n = 1
            while backup.exists():
                backup = backup_dir / f"holdings_{now.strftime('%Y%m%d_%H%M%S')}_{n}.json"
                n += 1
            backup.write_bytes(path.read_bytes())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"saved_at": now, "backup": backup}


def last_saved(path: Path = HOLDINGS_PATH):
    path = Path(path)
    if not path.exists():
        return None
    return pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC").tz_convert("Asia/Bangkok")


# ----------------------------------------------------------------------------- page
EXTRA_CSS = """
.wrap{max-width:900px}
.warn{background:#fee2e2;border:2px solid #ef4444;border-radius:10px;padding:12px 16px;margin:10px 0;font-size:15px}
.errbox{background:#fee2e2;border:2px solid #b91c1c;border-radius:10px;padding:10px 14px;margin:10px 0;font-weight:bold}
.okbox{background:#dcfce7;border:2px solid #16a34a;border-radius:10px;padding:10px 14px;margin:10px 0}
.notebox{background:#fef3c7;border:1px solid #f59e0b;border-radius:10px;padding:8px 12px;margin:8px 0;font-size:14px}
label.f{display:block;margin:10px 0 4px;font-weight:bold}
input[type=text]{font-size:17px;padding:8px 10px;border:1px solid #94a3b8;border-radius:8px;width:100%;box-sizing:border-box}
td input[type=text]{width:100%}
td.sym{width:45%}td.x{width:70px;text-align:center}
button{font-size:16px;padding:9px 18px;border-radius:10px;border:1px solid #1f4eb4;background:#fff;color:#1f4eb4;cursor:pointer}
button.save{background:#1f4eb4;color:#fff;font-size:19px;padding:12px 28px;font-weight:bold}
button.del{border-color:#dc2626;color:#dc2626;padding:6px 12px}
.hint{color:#64748b;font-size:13px;margin:2px 0 6px}
"""

JS = """
function addRow(tbody, symName, qtyName, qmode){
  var tr=document.createElement('tr');
  tr.innerHTML='<td class="sym"><input type="text" name="'+symName+'" placeholder="ชื่อหุ้น / ticker" autocomplete="off" spellcheck="false"></td>'+
    '<td><input type="text" name="'+qtyName+'" inputmode="'+qmode+'" placeholder="จำนวนหุ้น / shares" autocomplete="off"></td>'+
    '<td class="x"><button type="button" class="del" onclick="delRow(this)" title="ลบแถว / remove">✕</button></td>';
  document.getElementById(tbody).appendChild(tr);
  tr.querySelector('input').focus();
}
function delRow(btn){var tr=btn.closest('tr');tr.parentNode.removeChild(tr);}
"""


def _row_html(symName, qtyName, sym, qty, qmode, readonly_sym=False) -> str:
    return (f'<tr><td class="sym"><input type="text" name="{symName}" value="{_esc(sym)}" placeholder="ชื่อหุ้น / ticker" '
            f'autocomplete="off" spellcheck="false"></td>'
            f'<td><input type="text" name="{qtyName}" value="{_esc(qty)}" inputmode="{qmode}" placeholder="จำนวนหุ้น / shares" '
            f'autocomplete="off"></td>'
            f'<td class="x"><button type="button" class="del" onclick="delRow(this)" title="ลบแถว / remove">✕</button></td></tr>')


def render_page(values: dict, token: str, *, errors=(), notes=(), saved=None, load_error: str | None = None,
                last_saved_ts=None, path: Path = HOLDINGS_PATH, port: int = DEFAULT_PORT,
                dashboard_exists: bool = False) -> str:
    def sec_msgs(sec, kind="errbox"):
        items = [m for s_, m in errors if s_ == sec]
        return f'<div class="errbox">{"<br>".join(_esc(m) for m in items)}</div>' if items else ""

    def sec_notes(sec):
        items = [m for s_, m in notes if s_ == sec]
        return "".join(f'<div class="notebox">{_esc(m)}</div>' for m in items)

    top = ""
    if errors:
        n = len(errors)
        top += (f'<div class="errbox">❌ ยังไม่ได้บันทึก — มี {n} จุดที่ต้องแก้ (ดูข้อความสีแดงในแต่ละกล่อง) / '
                f'NOT saved — {n} problem(s) to fix (see red messages below). holdings.json ไม่ถูกแก้ / the file was not touched.</div>')
        general = sec_msgs("general")
        top += general
    if saved:
        bk = saved.get("backup")
        top += ('<div class="okbox">✅ บันทึกแล้ว / Saved at <b>' + _esc(_fmt_bkk(saved["saved_at"])) +
                ' (เวลาไทย / Bangkok)</b><br>ไฟล์ / file: ' + _esc(path) +
                ('<br>สำรองไฟล์เดิมไว้ที่ / previous version backed up to: ' + _esc(bk) if bk else '') + '</div>')
    if load_error:
        top += (f'<div class="notebox">⚠️ อ่าน holdings.json เดิมไม่ได้ จึงแสดงฟอร์มว่าง / could not read the existing holdings.json, '
                f'showing defaults: {_esc(load_error)}</div>')

    ls_txt = (f"{_esc(_fmt_bkk(last_saved_ts))} (เวลาไทย / Bangkok)" if last_saved_ts is not None
              else "ยังไม่มีไฟล์ / no file yet")
    thai_rows = "".join(_row_html("th_sym", "th_qty", s, q, "numeric") for s, q in values["thai_rows"])
    us_rows = "".join(_row_html("us_sym", "us_qty", s, q, "decimal") for s, q in values["us_rows"])
    dash_link = (' · <a href="/dashboard">เปิดแดชบอร์ด / open dashboard</a>' if dashboard_exists else "")
    return f"""<!doctype html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HitRun P3 — Holdings</title><style>{CSS}{EXTRA_CSS}</style></head>
<body><div class="wrap">
<h1>🧾 ยอดพอร์ต P3 / Holdings input</h1>
<div class="foot">บันทึกลงไฟล์ / saves to: {_esc(path)} · บันทึกล่าสุด / last saved: <b>{ls_txt}</b>{dash_link}
 · หน้านี้ทำงานบนเครื่องนี้เท่านั้น (127.0.0.1) / local to this PC only</div>

<div class="warn"><b>⚠️ ข้อควรระวัง:</b> หุ้นไทยที่ใส่ในช่อง <b>positions</b> แล้วไม่ติด Top-5 ของระบบ จะถูกสั่ง <b>ขายทั้งหมด (SELL)</b>.
ใส่เฉพาะเงินและหุ้นที่เป็นของ <b>P3</b> เท่านั้น อย่าใส่หุ้นค้างพอร์ตส่วนตัว (เช่น AP, TRUE, WHA).<br>
<b>Warning:</b> any Thai stock entered under positions that is not in the top-5 will get a <b>full SELL order</b>.
Enter only P3's money and stocks — not your stuck personal holdings (e.g. AP, TRUE, WHA).</div>
{top}
<form method="post" action="/save" autocomplete="off">
<input type="hidden" name="token" value="{_esc(token)}">

<div class="card"><h2>🇹🇭 ฝั่งไทย / Thai account</h2>
{sec_msgs("thai")}{sec_notes("thai")}
<label class="f" for="cash_thb">เงินสดของ P3 (บาท) / P3 cash (THB)</label>
<input type="text" id="cash_thb" name="cash_thb" inputmode="decimal" value="{_esc(values['cash_thb'])}">
<label class="f" for="gold_baht">ทองแท่ง THGOLD (บาทน้ำหนัก) / gold bar (baht-weight)</label>
<input type="text" id="gold_baht" name="gold_baht" inputmode="decimal" value="{_esc(values['gold_baht'])}">
<label class="f">หุ้นไทยของ P3 / P3 Thai stocks (จำนวนเต็มเท่านั้น / whole shares only)</label>
<div class="hint">เช่น ADVANC 300 · ไม่มีหุ้นก็ปล่อยว่างได้ / leave empty if none</div>
<table><thead><tr><th>ชื่อหุ้น / Ticker</th><th>จำนวนหุ้น / Shares</th><th></th></tr></thead>
<tbody id="thai_rows">{thai_rows}</tbody></table>
<p><button type="button" onclick="addRow('thai_rows','th_sym','th_qty','numeric')">➕ เพิ่มแถว / Add row</button></p>
</div>

<div class="card"><h2>🇺🇸 ฝั่งสหรัฐ / US account (Webull)</h2>
{sec_msgs("us")}{sec_notes("us")}
<label class="f" for="cash_usd">เงินสดของ P3 (ดอลลาร์) / P3 cash (USD)</label>
<input type="text" id="cash_usd" name="cash_usd" inputmode="decimal" value="{_esc(values['cash_usd'])}">
<label class="f">หุ้น/ETF ของ P3 / P3 positions (เศษหุ้นได้ / fractional OK, เช่น 11.25)</label>
<div class="hint">QQQ · GLDM · SGOV — <b>ห้ามใส่ QQQM</b> (กอง DCA ส่วนตัว ระบบไม่แตะ) / do NOT enter QQQM (personal DCA pot, ignored)</div>
<table><thead><tr><th>ชื่อ / Ticker</th><th>จำนวนหุ้น / Shares</th><th></th></tr></thead>
<tbody id="us_rows">{us_rows}</tbody></table>
<p><button type="button" onclick="addRow('us_rows','us_sym','us_qty','decimal')">➕ เพิ่มแถว / Add row</button></p>
</div>

<div class="card">
<button type="submit" class="save">💾 บันทึก / Save</button>
<div class="hint">ระบบตรวจตัวเลขด้วยกฎเดียวกับ live_signal.py ก่อนเขียนไฟล์ และสำรองไฟล์เดิมไว้ใน results\\holdings_backups\\ ·
Numbers are checked with the same rules as live_signal.py; the previous file is backed up first. Update after every trade.</div>
</div>
</form>
<div class="foot">ปิดโปรแกรม: ปิดหน้าต่างสีดำ (HOLDINGS.bat) หรือกด Ctrl+C / To stop, close the black window or press Ctrl+C.</div>
</div><script>{JS}</script></body></html>"""


# ----------------------------------------------------------------------------- server
class _Handler(BaseHTTPRequestHandler):
    server_version = "P3Holdings/1"

    # injected by make_server on the server object
    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):  # quiet; never log request bodies
        sys.stderr.write("[holdings] " + (fmt % args) + "\n")

    def _host_ok(self) -> bool:
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if (self.headers.get("Host") or "") not in allowed:
            return False
        origin = self.headers.get("Origin")
        # Chrome sends "Origin: null" on a same-page form POST when the page has Referrer-Policy: no-referrer (the fix 7
        # bug that made every Save fail with 403). "null" is accepted only because the per-run token (checked in
        # do_POST) still has to match and the Host check above already blocks DNS-rebinding; real foreign origins stay refused.
        if origin is not None and origin not in {f"http://127.0.0.1:{port}", f"http://localhost:{port}", "null"}:
            return False
        return True

    def _send(self, code, body: str | bytes, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(data)

    def _page(self, code=200, **kw):
        a = self.app
        h, err = read_current(a["path"])
        values = kw.pop("values", None) or form_values_from_holdings(h)
        body = render_page(values, a["token"], load_error=err, last_saved_ts=last_saved(a["path"]), path=a["path"],
                           port=self.server.server_address[1], dashboard_exists=Path(a["dashboard"]).exists(), **kw)
        self._send(code, body)

    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        route = self.path.split("?", 1)[0]
        if route == "/":
            return self._page()
        if route == "/dashboard" and Path(self.app["dashboard"]).exists():
            return self._send(200, Path(self.app["dashboard"]).read_bytes())
        self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):  # noqa: N802
        if not self._host_ok():
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        if self.path.split("?", 1)[0] != "/save":
            return self._send(404, "not found", "text/plain; charset=utf-8")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return self._send(413, "request too large", "text/plain; charset=utf-8")
        raw = self.rfile.read(n).decode("utf-8", errors="replace")
        fields = parse_qs(raw, keep_blank_values=True)
        tok = (fields.get("token") or [""])[0]
        if not hmac.compare_digest(tok.encode(), self.app["token"].encode()):
            return self._send(403, "bad or missing token — reload the page / รีโหลดหน้าเว็บ", "text/plain; charset=utf-8")
        a = self.app
        holdings, errors, notes, echo = parse_form(fields, a["cfg"], a["universe"])
        if holdings is None:
            return self._page(400, values=echo, errors=errors, notes=notes)
        try:
            with a["lock"]:
                info = save_holdings(holdings, a["path"], a["backup_dir"])
        except (ValueError, OSError) as exc:
            return self._page(400, values=echo, errors=[("general", f"บันทึกไม่สำเร็จ / save failed: {exc}")], notes=notes)
        return self._page(200, values=form_values_from_holdings(holdings), notes=notes, saved=info)


def make_server(port: int = DEFAULT_PORT, *, host: str = "127.0.0.1", path: Path = HOLDINGS_PATH,
                backup_dir: Path = BACKUP_DIR, cfg: dict | None = None, universe=None, dashboard: Path = OUT_DEFAULT,
                token: str | None = None):
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("the holdings editor only binds to 127.0.0.1 (this PC)")
    srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    srv.app = {"path": Path(path), "backup_dir": Path(backup_dir), "cfg": cfg or {}, "universe": universe,
               "dashboard": Path(dashboard), "token": token or secrets.token_urlsafe(24), "lock": threading.Lock()}
    return srv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--holdings", default=str(HOLDINGS_PATH))
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    a = ap.parse_args(argv)
    cfg = load_config()
    try:
        universe = {x.removesuffix(".BK") for x in load_universe(cfg)}
    except OSError:
        universe = None
    srv = None
    for p in range(a.port, a.port + 10):
        try:
            hp = Path(a.holdings)
            bdir = BACKUP_DIR if hp.resolve() == HOLDINGS_PATH.resolve() else hp.parent / "holdings_backups"
            srv = make_server(p, path=hp, backup_dir=bdir, cfg=cfg, universe=universe)
            break
        except OSError:
            continue
    if srv is None:
        print(f"ERROR: ports {a.port}-{a.port + 9} are busy / พอร์ตไม่ว่าง", file=sys.stderr)
        return 1
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print(f"Holdings editor: {url}\n  file: {a.holdings}\n  Close this window or press Ctrl+C to stop. / ปิดหน้าต่างนี้หรือกด Ctrl+C เพื่อหยุด")
    if not a.no_open and not os.environ.get("HITRUN_NO_OPEN"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

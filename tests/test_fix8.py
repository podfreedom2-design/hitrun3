"""Fix-8: the Save form works in a real browser (Origin: null), forgiving number input, daily Telegram job."""
import http.client
import json
import threading
from urllib.parse import urlencode

import pandas as pd
import pytest

import daily_notify as dn
import holdings_editor as he
import live_signal as ls
import notify
from config import ROOT, load_config

SECRET_TOKEN = "123456:SECRET-TOKEN-VALUE"
SECRET_CHAT = "987654321"
ZERO = {"thai": {"cash_thb": 0, "positions": {}, "gold_baht": 0.0}, "us": {"cash_usd": 0, "positions": {"QQQ": 0, "GLDM": 0, "SGOV": 0}}}


@pytest.fixture()
def server(tmp_path):
    path = tmp_path / "holdings.json"
    path.write_text(json.dumps(ZERO), encoding="utf-8")
    srv = he.make_server(0, path=path, backup_dir=tmp_path / "bk", cfg=load_config(), universe={"ADVANC"},
                         dashboard=tmp_path / "none.html", token="TESTTOKEN")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, path, tmp_path
    srv.shutdown()
    srv.server_close()


def post(srv, body, headers=None):
    port = srv.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/x-www-form-urlencoded"}
    h.update(headers or {})
    c.request("POST", "/save", urlencode(body, doseq=True), h)
    r = c.getresponse()
    out = (r.status, r.read().decode("utf-8"), dict(r.getheaders()))
    c.close()
    return out


FORM = {"token": "TESTTOKEN", "cash_thb": ["150,000"], "gold_baht": ["0"], "cash_usd": ["4402.58"],
        "us_sym": ["QQQ", "GLDM", "SGOV"], "us_qty": ["0", "0", "0"]}


# --- the root cause: Chrome sends "Origin: null" because the page said Referrer-Policy: no-referrer -------------------
def test_chrome_origin_null_post_is_saved(server):
    srv, path, tmp = server
    code, page, _ = post(srv, FORM, {"Origin": "null"})
    assert code == 200 and "Saved at" in page
    assert ls.load_holdings(path)["thai"]["cash_thb"] == 150000 and ls.load_holdings(path)["us"]["cash_usd"] == 4402.58
    assert len(list((tmp / "bk").glob("*.json"))) == 1


def test_page_no_longer_sets_no_referrer_policy(server):
    srv, _, _ = server
    code, page, hdr = post(srv, FORM, {"Origin": f"http://127.0.0.1:{srv.server_address[1]}"})
    assert code == 200 and hdr.get("Referrer-Policy") == "same-origin"


def test_foreign_origin_and_bad_token_still_refused_even_with_null(server):
    srv, path, _ = server
    before = path.read_bytes()
    assert post(srv, FORM, {"Origin": "http://evil.example"})[0] == 403
    assert post(srv, {**FORM, "token": "wrong"}, {"Origin": "null"})[0] == 403
    assert post(srv, FORM, {"Origin": "null", "Host": "evil.example:80"})[0] == 403
    assert path.read_bytes() == before


# --- forgiving number input ------------------------------------------------------------------------------------
@pytest.mark.parametrize("typed,want", [("150,000", "150000"), ("150 000", "150000"), ("๑๕๐,๐๐๐", "150000"), ("150000 บาท", "150000"),
                                         ("฿150,000", "150000"), ("$4,402.58", "4402.58"), ("４４０２．５８", "4402.58"),
                                         ("1,000 THB", "1000"), (" 12 ", "12")])
def test_clean_number_text(typed, want):
    assert he.clean_number_text(typed) == want


def test_parse_form_accepts_thai_digits_and_currency_words():
    f = {"cash_thb": ["150,000 บาท"], "gold_baht": [""], "cash_usd": ["$4,402.58"], "th_sym": ["ADVANC"], "th_qty": ["๓๐๐"],
         "us_sym": ["QQQ"], "us_qty": ["0"]}
    h, errors, _, _ = he.parse_form(f, {}, None)
    assert not errors and h["thai"]["cash_thb"] == 150000 and h["thai"]["positions"] == {"ADVANC": 300} and h["us"]["cash_usd"] == 4402.58


def test_parse_form_still_rejects_garbage():
    f = {"cash_thb": ["abc"], "cash_usd": ["1"], "gold_baht": ["0"]}
    h, errors, _, _ = he.parse_form(f, {}, None)
    assert h is None and errors


# --- daily Telegram job ----------------------------------------------------------------------------------------
def test_split_message_respects_limit_and_keeps_all_text():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(300))
    parts = dn.split_message(text, 1000)
    assert all(len(p) <= 1000 for p in parts) and len(parts) > 1
    assert "\n".join(parts) == text
    assert all(len(p) <= 100 for p in dn.split_message("y" * 250, 100))


def test_header_labels_simulated_and_intra_month():
    now = pd.Timestamp("2026-12-16 08:00", tz="Asia/Bangkok")
    h = dn.header(True, now, True)
    assert "SIMULATED" in h and "INTRA-MONTH" in h and "OFFICIAL" in h and "FAILED" not in h
    assert "SIMULATED" not in dn.header(False, now, True)
    assert "do NOT trade" in dn.header(True, now, False)


def test_is_simulated_flag_and_editor_save_drops_it(tmp_path):
    p = tmp_path / "h.json"
    p.write_text(json.dumps({**ZERO, "simulated": True}), encoding="utf-8")
    assert dn.is_simulated(p) and ls.validate_holdings(ls.load_holdings(p)) == []
    h, _, _, _ = he.parse_form({"cash_thb": ["1"], "cash_usd": ["1"], "gold_baht": ["0"]}, {}, None)
    he.save_holdings(h, p, tmp_path / "bk")
    assert not dn.is_simulated(p)


@pytest.fixture()
def fake_env(monkeypatch, tmp_path):
    monkeypatch.setattr(dn, "run_signal", lambda *a, **k: (0, "ORDER SHEET\n  BUY QQQ qty=1", ""))
    monkeypatch.setattr(notify, "load_dotenv", lambda path=None: None)
    return tmp_path / "notify_log.txt"


def test_missing_credentials_is_logged_and_sends_nothing(monkeypatch, fake_env):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    called = []
    monkeypatch.setattr(notify, "send_detailed", lambda *a, **k: called.append(1))
    assert dn.run(["--no-refresh"], log_path=fake_env) == 2 and not called
    assert "credentials MISSING" in fake_env.read_text(encoding="utf-8")


def test_successful_send_logs_status_never_secrets(monkeypatch, fake_env):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", SECRET_CHAT)
    sent = []

    class Resp:
        status = 200
        def read(self): return b'{"ok": true}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda req, timeout=0: sent.append(req.full_url) or Resp())
    assert dn.run(["--no-refresh"], log_path=fake_env) == 0 and len(sent) == 1
    log = fake_env.read_text(encoding="utf-8")
    assert "telegram_http=200" in log and "result=OK" in log
    assert SECRET_TOKEN not in log and SECRET_CHAT not in log


def test_http_error_is_logged_without_token(monkeypatch, fake_env):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", SECRET_CHAT)

    def boom(req, timeout=0):
        raise notify.urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(notify.urllib.request, "urlopen", boom)
    assert dn.run(["--no-refresh"], log_path=fake_env) == 1
    log = fake_env.read_text(encoding="utf-8")
    assert "telegram_http=401" in log and "result=FAILED" in log and SECRET_TOKEN not in log


def test_failed_signal_is_sent_as_a_warning_not_an_order_sheet(monkeypatch, fake_env):
    monkeypatch.setattr(dn, "run_signal", lambda *a, **k: (1, "", "Refresh failed: X"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", SECRET_CHAT)
    texts = []
    monkeypatch.setattr(notify, "send_detailed", lambda t, d=False: texts.append(t) or {"ok": True, "http_status": 200, "error": None})
    assert dn.run(["--no-refresh"], log_path=fake_env) == 1
    assert "do NOT trade" in texts[0] and "Refresh failed" in texts[0]


def test_dry_run_sends_nothing(monkeypatch, fake_env, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert dn.run(["--no-refresh", "--dry-run"], log_path=fake_env) == 0
    assert "ORDER SHEET" in capsys.readouterr().out and "DRY-RUN" in fake_env.read_text(encoding="utf-8")


def test_daily_bat_is_crlf_and_runs_the_job():
    raw = (ROOT / "DAILY0800.bat").read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    assert b"daily_notify.py" in raw and b"pause" not in raw.lower()


def test_extract_sheet_drops_refresh_progress_and_wrote_line():
    out = "fetching SET\nOK   ^SET.BK  last x\n  [1/70] A ...\nHitRun P3  signal as of 2026-12-14\nline2\nwrote D:\\x.json\n"
    assert dn.extract_sheet(out) == "HitRun P3  signal as of 2026-12-14\nline2"
    assert dn.extract_sheet("a\nb") == "a\nb"

"""Fix-7: holdings input form (holdings_editor.py) - validation shared with live_signal, safe save, local-only server."""
import hashlib
import http.client
import json
import threading
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd
import pytest

import dashboard as dash
import holdings_editor as he
import live_signal as ls
from config import ROOT

GOOD = {"thai": {"cash_thb": 12000, "positions": {"ADVANC": 300, "PTT": 1000}, "gold_baht": 0.5},
        "us": {"cash_usd": 12.5, "positions": {"QQQ": 11.25, "GLDM": 0, "SGOV": 44}}}


def fields(**kw):
    base = {"cash_thb": ["12000"], "gold_baht": ["0.5"], "cash_usd": ["12.5"],
            "th_sym": ["ADVANC", "PTT"], "th_qty": ["300", "1,000"],
            "us_sym": ["QQQ", "GLDM", "SGOV"], "us_qty": ["11.25", "0", "44"]}
    base.update(kw)
    return base


def msgs(errors):
    return " | ".join(m for _, m in errors)


# --- shared validation / loader in live_signal ---------------------------------------------------------------
def test_validate_holdings_accepts_example_and_zero_template():
    assert ls.validate_holdings(json.loads((ROOT / "holdings.example.json").read_text(encoding="utf-8"))) == []
    assert ls.validate_holdings({"thai": {"cash_thb": 0, "positions": {}, "gold_baht": 0.0},
                                 "us": {"cash_usd": 0, "positions": {"QQQ": 0, "GLDM": 0, "SGOV": 0}}}) == []
    assert ls.validate_holdings({"thai": {}, "us": {}}) == []


@pytest.mark.parametrize("bad", [
    {"thai": {"positions": {"PTT": 1.5}}, "us": {}},
    {"thai": {"cash_thb": -1}, "us": {}},
    {"thai": {"gold_baht": float("nan")}, "us": {}},
    {"thai": {}, "us": {"cash_usd": "abc"}},
    {"thai": {}, "us": {"positions": {"QQQ": -2}}},
    {"thai": {}},
    [],
])
def test_validate_holdings_rejects_bad(bad):
    assert ls.validate_holdings(bad)


def test_load_holdings_tolerates_bom_and_rejects_non_object(tmp_path):
    p = tmp_path / "h.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps(GOOD).encode("utf-8"))
    assert ls.load_holdings(p) == GOOD
    p.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(ValueError):
        ls.load_holdings(p)


def test_thai_orders_still_rejects_fractional_shares(cfg):
    with pytest.raises(ValueError, match="whole shares"):
        ls.thai_positions({"positions": {"PTT": 2.5}})


# --- form parsing --------------------------------------------------------------------------------------------
def test_parse_form_valid_builds_schema(cfg):
    h, errors, notes, _ = he.parse_form(fields(), cfg, {"ADVANC", "PTT"})
    assert errors == [] and notes == []
    assert h == GOOD and list(h) == ["thai", "us"] and list(h["thai"]) == ["cash_thb", "positions", "gold_baht"]
    assert isinstance(h["thai"]["gold_baht"], float) and isinstance(h["thai"]["positions"]["PTT"], int)


def test_parse_form_refuses_fractional_thai_shares(cfg):
    h, errors, _, _ = he.parse_form(fields(th_qty=["300.5", "1000"]), cfg)
    assert h is None and "whole numbers" in msgs(errors) and errors[0][0] == "thai"


def test_parse_form_us_fractional_ok_and_qqqm_dropped_with_note(cfg):
    h, errors, notes, _ = he.parse_form(fields(us_sym=["QQQ", "QQQM", "SGOV"], us_qty=["1.5", "10", "2"]), cfg)
    assert errors == [] and h["us"]["positions"] == {"QQQ": 1.5, "SGOV": 2}
    assert "QQQM" in msgs(notes) and "DCA" in msgs(notes)


@pytest.mark.parametrize("kw,needle", [
    (dict(cash_thb=["-5"]), "negative"),
    (dict(cash_thb=["abc"]), "not a number"),
    (dict(cash_usd=["nan"]), "not allowed"),
    (dict(cash_usd=["inf"]), "not allowed"),
    (dict(th_sym=["PTT", "ptt.bk"]), "twice"),
    (dict(th_sym=["PTT", ""], th_qty=["1", "5"]), "no ticker"),
    (dict(th_sym=["PTT", "ADVANC"], th_qty=["1", ""]), "required"),
    (dict(us_sym=["QQQ", "QQQ", "SGOV"]), "twice"),
    (dict(us_qty=["-1", "0", "0"]), "negative"),
    (dict(th_sym=["P TT", "ADVANC"]), "invalid ticker"),
])
def test_parse_form_rejects(cfg, kw, needle):
    h, errors, _, _ = he.parse_form(fields(**kw), cfg)
    assert h is None and needle in msgs(errors)


def test_parse_form_normalises_tickers_and_blank_rows(cfg):
    h, errors, _, _ = he.parse_form(fields(th_sym=["ptt.bk", "", "advanc"], th_qty=["10", "", "5"]), cfg)
    assert errors == [] and h["thai"]["positions"] == {"PTT": 10, "ADVANC": 5}


def test_parse_form_warns_on_ticker_outside_universe(cfg):
    _, errors, notes, _ = he.parse_form(fields(th_sym=["ZZZZ", "PTT"]), cfg, {"PTT"})
    assert errors == [] and "ZZZZ" in msgs(notes)


# --- saving --------------------------------------------------------------------------------------------------
def test_save_writes_utf8_no_bom_and_backs_up_previous(tmp_path):
    path, bdir = tmp_path / "holdings.json", tmp_path / "bk"
    path.write_text(json.dumps({"thai": {}, "us": {}}), encoding="utf-8")
    old = path.read_bytes()
    info = he.save_holdings(GOOD, path, bdir, now=pd.Timestamp("2026-12-13 21:00:05"))
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and raw.endswith(b"\n")
    assert ls.load_holdings(path) == GOOD
    assert info["backup"].name == "holdings_20261213_210005.json" and info["backup"].read_bytes() == old
    assert not list(tmp_path.glob("*.tmp"))
    # second save in the same second must not overwrite the first backup
    info2 = he.save_holdings(GOOD, path, bdir, now=pd.Timestamp("2026-12-13 21:00:05"))
    assert info2["backup"] != info["backup"] and info["backup"].read_bytes() == old


def test_save_first_time_has_no_backup(tmp_path):
    info = he.save_holdings(GOOD, tmp_path / "holdings.json", tmp_path / "bk")
    assert info["backup"] is None and not (tmp_path / "bk").exists()


def test_save_refuses_invalid_and_leaves_file_untouched(tmp_path):
    path = tmp_path / "holdings.json"
    path.write_text("ORIGINAL", encoding="utf-8")
    bad = {"thai": {"cash_thb": 0, "positions": {"PTT": 1.5}, "gold_baht": 0}, "us": {"cash_usd": 0, "positions": {}}}
    with pytest.raises(ValueError):
        he.save_holdings(bad, path, tmp_path / "bk")
    assert path.read_text(encoding="utf-8") == "ORIGINAL" and not (tmp_path / "bk").exists() and not list(tmp_path.glob("*.tmp"))


def test_form_values_prefill_and_us_defaults():
    v = he.form_values_from_holdings(None)
    assert [s for s, _ in v["us_rows"]] == ["QQQ", "GLDM", "SGOV"] and v["thai_rows"] == [] and v["cash_thb"] == "0"
    v = he.form_values_from_holdings(GOOD)
    assert v["thai_rows"] == [("ADVANC", "300"), ("PTT", "1000")] and v["cash_usd"] == "12.5" and v["gold_baht"] == "0.5"
    assert dict(v["us_rows"])["QQQ"] == "11.25"


# --- the real HTTP server (loopback only) ---------------------------------------------------------------------
@pytest.fixture()
def server(tmp_path, cfg):
    path = tmp_path / "holdings.json"
    path.write_text(json.dumps({"thai": {"cash_thb": 0, "positions": {}, "gold_baht": 0.0},
                                "us": {"cash_usd": 0, "positions": {"QQQ": 0, "GLDM": 0, "SGOV": 0}}}, indent=2), encoding="utf-8")
    srv = he.make_server(0, path=path, backup_dir=tmp_path / "bk", cfg=cfg, universe={"ADVANC", "PTT"},
                         dashboard=tmp_path / "none.html", token="TESTTOKEN")
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv, path, tmp_path
    srv.shutdown()
    srv.server_close()


def call(srv, method, url="/", body=None, headers=None, host=None):
    port = srv.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{port}"}
    h.update(headers or {})
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.putrequest(method, url, skip_host=True)
    for k, v in h.items():
        c.putheader(k, v)
    data = urlencode(body, doseq=True).encode() if isinstance(body, dict) else body
    if data is not None:
        c.putheader("Content-Length", str(len(data)))
    c.endheaders(data)
    r = c.getresponse()
    out = (r.status, r.read().decode("utf-8"))
    c.close()
    return out


def test_server_binds_loopback_only(server):
    srv, _, _ = server
    assert srv.server_address[0] == "127.0.0.1"
    with pytest.raises(ValueError):
        he.make_server(0, host="0.0.0.0")


def test_get_form_is_prefilled_bilingual_with_sell_warning(server):
    srv, _, _ = server
    code, page = call(srv, "GET")
    assert code == 200
    for needle in ('name="cash_thb"', 'name="gold_baht"', 'name="cash_usd"', 'value="QQQ"', 'value="GLDM"', 'value="SGOV"',
                   "ขายทั้งหมด", "full SELL order", "AP, TRUE, WHA", "QQQM", "last saved", 'name="token" value="TESTTOKEN"'):
        assert needle in page, needle


def test_post_valid_saves_file_and_shows_saved_time(server):
    srv, path, tmp = server
    before = path.read_bytes()
    code, page = call(srv, "POST", "/save", {"token": "TESTTOKEN", **fields()})
    assert code == 200 and "บันทึกแล้ว" in page and "Saved at" in page
    assert ls.load_holdings(path) == GOOD
    assert [p.read_bytes() for p in (tmp / "bk").glob("*.json")] == [before]


def test_post_invalid_is_refused_inline_and_file_untouched(server):
    srv, path, tmp = server
    before = path.read_bytes()
    code, page = call(srv, "POST", "/save", {"token": "TESTTOKEN", **fields(th_qty=["300.5", "1000"])})
    assert code == 400 and "ยังไม่ได้บันทึก" in page and "whole numbers" in page
    assert 'value="300.5"' in page          # what the user typed is kept
    assert path.read_bytes() == before and not (tmp / "bk").exists()


def test_post_qqqm_is_not_saved_and_note_shown(server):
    srv, path, _ = server
    code, page = call(srv, "POST", "/save", {"token": "TESTTOKEN", **fields(us_sym=["QQQ", "QQQM", "SGOV"], us_qty=["1", "9", "2"])})
    assert code == 200 and "NOT saved" in page and "QQQM" not in path.read_text(encoding="utf-8")


def test_post_rejects_bad_token_foreign_host_and_foreign_origin(server):
    srv, path, _ = server
    before = path.read_bytes()
    assert call(srv, "POST", "/save", {"token": "nope", **fields()})[0] == 403
    assert call(srv, "POST", "/save", {"token": "TESTTOKEN", **fields()}, host="evil.example:80")[0] == 403
    assert call(srv, "POST", "/save", {"token": "TESTTOKEN", **fields()}, headers={"Origin": "http://evil.example"})[0] == 403
    assert call(srv, "GET", host="evil.example")[0] == 403
    assert call(srv, "GET", "/etc/passwd")[0] == 404
    assert call(srv, "POST", "/other", {"token": "TESTTOKEN"})[0] == 404
    assert path.read_bytes() == before


def test_post_too_large_is_refused(server):
    srv, path, _ = server
    code, _ = call(srv, "POST", "/save", b"x" * (he.MAX_BODY + 1))
    assert code == 413


def test_values_are_html_escaped(server):
    srv, _, _ = server
    code, page = call(srv, "POST", "/save", {"token": "TESTTOKEN", **fields(th_sym=['<script>alert(1)</script>', "PTT"])})
    assert code == 400 and "<script>alert(1)" not in page and "&lt;script&gt;" in page


def test_real_holdings_file_is_not_touched_by_these_tests():
    p = ROOT / "holdings.json"
    if p.exists():
        h1 = hashlib.sha256(p.read_bytes()).hexdigest()
        he.read_current(p)
        assert hashlib.sha256(p.read_bytes()).hexdigest() == h1


# --- dashboard + bat files -------------------------------------------------------------------------------------
def test_dashboard_has_holdings_card(cfg):
    html = dash.render(cfg, {"signal": {"signal": {"mode": "P3", "asof": "2026-12-09"}}}, None, "2026-12-13 21:00")
    assert 'id="holdings-card"' in html and "HOLDINGS.bat" in html and "127.0.0.1:8765" in html


@pytest.mark.parametrize("name", ["HOLDINGS.bat", "DASHBOARD.bat", "SIGNAL.bat"])
def test_bat_files_are_crlf(name):
    raw = (ROOT / name).read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_holdings_bat_runs_the_editor():
    txt = (ROOT / "HOLDINGS.bat").read_text(encoding="utf-8")
    assert "holdings_editor.py" in txt and ".venv" in txt

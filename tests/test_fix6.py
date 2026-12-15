"""Fix-6: dashboard DATA banner reflects the real data check; no-plan state is shown separately; .bat line endings."""
from pathlib import Path

import pandas as pd
import pytest

import dashboard as dash
import live_signal as ls
from config import ROOT


def fixed_now(monkeypatch, when):
    fixed = pd.Timestamp(when)
    monkeypatch.setattr(ls, "_bangkok_now", lambda now=None: fixed if now is None else pd.Timestamp(now))


def stored(ok=True, blockers=True, orders=True, stale=None, nerr=0):
    s = {"signal": {"mode": "P3", "asof": "2026-12-09"},
         "data_checks": {"ok": ok, "stale_core_series": stale or [], "n_validation_errors": nerr},
         "orders_ready": False, "order_blockers": ["Not in the current official month-end planning window"] if blockers else [],
         "thai_orders": {"orders": [{"action": "BUY", "symbol": "THAI_HIDDEN_TEST"}] if orders else []},
         "us_orders": {"orders": [{"action": "BUY", "symbol": "US_HIDDEN_TEST"}] if orders else []},
         "rebalance": {"enabled": True, "applies_now": False, "headline": "x", "is_rebalance_month": False}}
    return s


def test_no_current_plan_keeps_data_ok_banner_when_data_check_is_ok(cfg, monkeypatch):
    fixed_now(monkeypatch, "2026-12-11 07:40")
    html = dash.render(cfg, {"signal": stored()}, None, "2026-12-11 07:40")
    assert "DATA: OK" in html and "ข้อมูลไม่พร้อมเทรด / DATA NOT OK" not in html
    assert "No current order plan" in html and "ยังไม่มีแผนเทรดรอบนี้" in html and "ORDERS BLOCKED" in html
    assert "THAI_HIDDEN_TEST" not in html and "US_HIDDEN_TEST" not in html      # orders still hidden


def test_real_data_problem_still_shows_data_not_ok(cfg, monkeypatch):
    fixed_now(monkeypatch, "2026-12-11 07:40")
    html = dash.render(cfg, {"signal": stored(ok=False, stale=["SET"])}, None, "2026-12-11 07:40")
    assert "ข้อมูลไม่พร้อมเทรด / DATA NOT OK" in html and "stale=" in html


def test_stored_signal_data_check_is_labelled_as_of_generated_time(cfg, monkeypatch):
    fixed_now(monkeypatch, "2026-12-11 07:40")
    stored_html = dash.render(cfg, {"signal": stored()}, None, "2026-12-10 19:00")           # live is None
    assert "DATA: OK (as of 2026-12-10 19:00" in stored_html
    live_html = dash.render(cfg, {"signal": {}}, stored(), "2026-12-11 07:40")               # live run
    assert "DATA: OK)" in live_html and "as of" not in live_html


def test_live_run_no_plan_is_also_data_ok_and_orders_hidden(cfg, monkeypatch):
    fixed_now(monkeypatch, "2026-12-11 07:40")
    html = dash.render(cfg, {"signal": {}}, stored(), "2026-12-11 07:40")
    assert "DATA: OK" in html and "ข้อมูลไม่พร้อมเทรด / DATA NOT OK" not in html and "THAI_HIDDEN_TEST" not in html


def test_all_bat_files_use_crlf_line_endings():
    bats = sorted(list(ROOT.glob("*.bat")) + list(ROOT.glob("*.cmd")))
    assert len(bats) >= 8
    for p in bats:
        raw = p.read_bytes()
        assert b"\r\n" in raw, p.name
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{p.name} has bare LF"
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{p.name} has BOM"

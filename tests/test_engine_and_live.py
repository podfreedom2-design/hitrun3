"""Engine sanity (costs, lots, cash) + live_signal / notify safety checks."""
import json
import os

import pandas as pd
import pytest

import live_signal as ls
import notify
from backtest import windows


def test_costs_monotone(cfg, runner):
    c = [windows(runner.portfolio("P3", cost_mult=m)["equity"], cfg, "P3")["full"]["cagr"] for m in (1, 2, 3)]
    assert c[0] > c[1] > c[2]


def test_zero_cost_is_better_than_base(cfg, runner):
    z = windows(runner.portfolio("P3", cost_mult=0.0)["equity"], cfg, "P3")["full"]["cagr"]
    b = windows(runner.portfolio("P3")["equity"], cfg, "P3")["full"]["cagr"]
    assert z > b


def test_trade_log_lots_and_cash_non_negative(runner):
    tr = []
    runner.portfolio("P3", trades=tr)
    df = pd.DataFrame(tr)
    th = df[(df.sleeve == "THAI") & (df.symbol != "THGOLD") & (df.side == "BUY")]
    assert (th.qty % 100 == 0).all(), "Thai stock trades must be whole 100-share lots (buys)"
    us = df[(df.sleeve == "US") & df.side.eq("BUY") & df.symbol.isin(["QQQ", "GLD", "SGOV"])]
    assert (us.qty % 1 == 0).all()
    assert (df.fee_thb >= 0).all()


def test_load_market_fx_cleaning(runner):
    assert runner.mkt.info["fx_spikes_dropped"] >= 1
    assert 30 < runner.mkt.fx_usd.iloc[-1] < 40


def test_notify_never_prints_token(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:SECRET-TOKEN-XYZ")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    notify.send("hello", dry_run=True)
    out = capsys.readouterr().out
    assert "SECRET-TOKEN-XYZ" not in out and "present" in out


def test_no_hardcoded_secrets_in_source():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    pat = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b")
    for p in list(root.glob("*.py")) + list(root.glob("*.md")) + list(root.glob("*.yaml")) + list(root.glob(".env*")):
        assert not pat.search(p.read_text(encoding="utf-8")), f"token-like string in {p.name}"


def test_no_broker_code():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    bad = ("place_order", "submit_order", "create_order", "ib_insync", "alpaca", "ccxt")
    for p in root.glob("*.py"):
        t = p.read_text(encoding="utf-8").lower()
        for b in bad:
            assert b not in t, f"{b} in {p.name}"


def test_snapshot_signal_is_available_but_never_an_order_sheet(cfg):
    from config import resolve

    res = ls.build(cfg, resolve(cfg["backtest"]["snapshot_dir"]), asof="2026-11-30", mode="P3", capital=300000, fresh=True)
    assert res["dry_run"] is True
    sig = res["signal"]
    assert sig["thai_regime"] == "CASH" and sig["us_target"] == "SGOV"       # 30 Nov 2026 reference state
    t, u = res["thai_orders"], res["us_orders"]
    assert t["orders"] == [] and abs(t["sleeve_nav_thb"] - 150000) < 1
    assert not u["orders"] and not res["orders_ready"]
    assert any("Frozen snapshot" in reason for reason in res["order_blockers"])
    assert sum(sig["target_weights"].values()) == pytest.approx(1.0)


def test_live_orders_stocks_branch(cfg, runner):
    """Force a historical STOCKS month and check lot sizing / affordability logic."""
    d = next(d for d in runner.ends if runner._dec_thai[d]["regime"] == "STOCKS" and d.year == 2024)
    from data import load_market

    m = load_market(cfg, end=d, risk_symbol="QQQ")
    sig = ls.compute_signal(cfg, m, d, "P3", d)
    assert sig["thai_regime"] == "STOCKS" and len(sig["thai_names"]) <= 5
    t = ls.thai_orders(cfg, m, sig, {"cash_thb": 300000}, d)
    buys = [o for o in t["orders"] if o["action"] == "BUY"]
    assert buys and all(o["shares"] % 100 == 0 for o in buys)
    assert sum(o["gross_thb"] for o in buys) <= 300000

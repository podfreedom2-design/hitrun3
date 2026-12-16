"""Variant A (6-monthly 50/50 sleeve rebalance) and B (A + graded SET SMA100/150/200 exposure) – research only."""
import pandas as pd
import pytest

from backtest import windows
from variants import graded_exposure, live_variant_signal, run_variant, summarize


@pytest.fixture(scope="module")
def runs(runner):
    return {v: run_variant(runner, v) for v in ("A", "B")}


def test_variant_A_default_on_B_off(cfg):
    assert cfg["variants"]["A_enabled"] is True         # Task-4: A = official default
    assert cfg["variants"]["B_enabled"] is False        # B stays paper-trade only
    assert cfg["split"] == {"thai": 0.5, "us": 0.5}


def test_variant_headline_numbers(cfg, runs):
    # regression values of our engine (reviewer claimed A 17.95/-20.49/0.88, B 17.93/-15.66/1.14)
    a, b = summarize(runs["A"]["equity"], cfg, "A"), summarize(runs["B"]["equity"], cfg, "B")
    assert a["cagr"] == pytest.approx(0.1793, abs=3e-4) and a["max_dd"] == pytest.approx(-0.2051, abs=3e-4)
    assert b["cagr"] == pytest.approx(0.1791, abs=3e-4) and b["max_dd"] == pytest.approx(-0.1568, abs=3e-4)
    assert b["calmar"] > 1.1 and a["calmar"] > 0.85


def test_rebalance_only_jun_dec_and_fee(runs):
    for v in ("A", "B"):
        tr = runs[v]["transfers"]
        assert tr, v
        assert {pd.Timestamp(t["date"]).month for t in tr} <= {6, 12}
        for t in tr:
            assert t["fee_thb"] == pytest.approx(t["amount_thb"] * 0.004)
            assert t["amount_thb"] == pytest.approx(abs(t["thai_before"] - t["us_before"]) / 2, rel=1e-6)


def test_sleeves_near_50_50_after_rebalance(runs):
    r = runs["A"]
    for t in r["transfers"]:
        d = pd.Timestamp(t["date"])
        th, us = r["thai_eq"].loc[d], r["us_eq"].loc[d]
        assert abs(th / (th + us) - 0.5) < 0.01, d


def test_graded_exposure_respected(runner, runs):
    st = pd.DataFrame(runs["B"]["thai_stats"])
    for _, row in st.iterrows():
        d = pd.Timestamp(row["date"])
        k, _ = graded_exposure(runner.mkt, d)
        assert row["exposure"] == pytest.approx(k / 3)
        if row["regime"] == "STOCKS" and row["n_stocks"] >= 4:
            assert row["cash_pct"] >= (1 - k / 3) - 0.02, d          # never more than k/3 in stocks (+lot slack)
        if row["regime"] == "GOLD":
            assert k == 0


def test_no_rebalance_variant_is_p3(cfg, runner):
    p = windows(runner.portfolio("P3")["equity"], cfg, "P3")["full"]
    a0 = summarize(run_variant(runner, "A", rebalance_months=0)["equity"], cfg, "A0")
    assert a0["cagr"] == pytest.approx(p["cagr"], abs=1e-9)


def test_live_variant_signal(cfg, runner):
    d = runner.ends[-1]
    s = live_variant_signal(cfg, runner.mkt, d, "SGOV")
    assert s["paper_trade_only"] is True and 0 <= s["k"] <= 3
    assert s["thai_stock_exposure"] == pytest.approx(s["k"] / 3)
    assert (s["thai_regime"] == "STOCKS") == (s["k"] > 0)

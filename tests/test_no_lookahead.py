"""Signals at month t must use only data <= t.  Three independent checks."""
import numpy as np
import pandas as pd
import pytest

import signals as sg
from backtest import thai_decisions, us_decisions
from data import load_market


def _sample_dates(runner, k=14):
    ends = runner.ends
    idx = np.linspace(2, len(ends) - 1, k).astype(int)
    return [ends[i] for i in idx]


def test_decisions_identical_when_future_data_is_removed(cfg, runner):
    """Rebuild the whole Market with every raw series truncated at t; the decision at t must be unchanged."""
    for d in _sample_dates(runner):
        m = load_market(cfg, end=d)
        full_t = runner._dec_thai[d]
        cut_t = thai_decisions(m, cfg, [d])[d]
        assert full_t["regime"] == cut_t["regime"], d
        assert [r["symbol"] for r in full_t["names"]] == [r["symbol"] for r in cut_t["names"]], d
        assert [round(r["mom"], 12) for r in full_t["names"]] == [round(r["mom"], 12) for r in cut_t["names"]], d
        for mode in ("P3", "P2"):
            assert runner._dec_us[mode][d] == us_decisions(m, cfg, mode, [d])[d], (mode, d)


def test_decisions_identical_when_future_data_is_garbage(cfg, runner):
    """Replace all data AFTER t by wild random values; decisions at t must not move."""
    rng = np.random.default_rng(0)
    d = runner.ends[100]
    m = runner.mkt

    def corrupt(s):
        s = s.copy()
        mask = s.index > d
        s[mask] = rng.uniform(0.01, 1e6, mask.sum())
        return s

    import copy
    m2 = copy.copy(m)
    m2.set_px = corrupt(m.set_px)
    m2.gold = corrupt(m.gold)
    m2.risk_usd, m2.gld_usd = corrupt(m.risk_usd), corrupt(m.gld_usd)
    m2.thai_adj = {k: corrupt(v) for k, v in m.thai_adj.items()}
    m2.set_sma = sg.sma(m2.set_px, 200).dropna()
    m2.gold_sma = sg.sma(m2.gold, 200).dropna()
    m2.risk_sma = sg.sma(m2.risk_usd, 200).dropna()
    m2.gld_sma = sg.sma(m2.gld_usd, 200).dropna()
    assert thai_decisions(m2, cfg, [d])[d]["regime"] == runner._dec_thai[d]["regime"]
    assert [r["symbol"] for r in thai_decisions(m2, cfg, [d])[d]["names"]] == [r["symbol"] for r in runner._dec_thai[d]["names"]]
    for mode in ("P3", "P2"):
        assert us_decisions(m2, cfg, mode, [d])[d] == runner._dec_us[mode][d]


def test_rolling_sma_is_causal(runner):
    s = runner.mkt.set_px
    full = sg.sma(s, 200)
    for cut in (500, 1500, 3000):
        part = sg.sma(s.iloc[:cut], 200)
        assert np.allclose(full.iloc[:cut].dropna().values, part.dropna().values)


def test_equity_before_first_signal_is_flat_cash(runner):
    """No position can exist before the first month-end decision (2012-01-31)."""
    p = runner.portfolio("P3")
    first = runner.ends[0]
    pre = p["equity"][p["equity"].index < first]
    assert len(pre) > 0 and pre.nunique() == 1


def test_exec_delay_pushes_trades_after_signal(runner):
    from backtest import exec_schedule

    sch = exec_schedule(runner.ends, runner._thai_cal, 1, runner.days[0], runner.days[-1])
    assert all(ed > sd for ed, sd in sch.items())

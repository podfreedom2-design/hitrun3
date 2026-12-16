"""Unit tests for pure signal functions (synthetic data, no files)."""
import numpy as np
import pandas as pd
import pytest

import signals as sg


def mk(vals, start="2020-01-01", freq="B"):
    return pd.Series(vals, index=pd.bdate_range(start, periods=len(vals), freq=freq), dtype=float)


# ---- SMA -------------------------------------------------------------------
def test_sma_values_and_warmup():
    s = mk(range(1, 11))  # 1..10
    m = sg.sma(s, 3)
    assert m.iloc[:2].isna().all()
    assert m.iloc[2] == pytest.approx(2.0)
    assert m.iloc[-1] == pytest.approx(9.0)


def test_sma_needs_full_window():
    s = mk(range(1, 200))  # 199 obs
    assert sg.sma(s, 200).isna().all()
    s2 = mk(range(1, 201))
    assert sg.sma(s2, 200).iloc[-1] == pytest.approx(100.5)


def test_is_above_sma_strict_and_undefined():
    s = mk([10] * 5 + [11])
    sm = sg.sma(s, 3).dropna()
    assert sg.is_above_sma(s, sm, s.index[-1])           # 11 > mean(10,10,11)
    flat = mk([10] * 6)
    assert not sg.is_above_sma(flat, sg.sma(flat, 3).dropna(), flat.index[-1])  # equal -> False (strict)
    assert not sg.is_above_sma(s, sm, s.index[0])         # SMA undefined at start -> False


# ---- momentum ----------------------------------------------------------------
def test_momentum_basic_and_insufficient():
    s = mk([100] * 5 + [150] * 5)
    assert sg.momentum(s, s.index[-1], 5) == pytest.approx(0.5)   # P[t]/P[t-5]-1 = 150/100-1
    assert sg.momentum(s, s.index[-1], 10) is None                 # needs 11 obs, has 10
    assert sg.momentum(s, s.index[3], 5) is None


def test_momentum_ignores_future_and_nan():
    s = mk([100, 101, np.nan, 103, 104, 105, 999])
    d = s.index[5]
    a = sg.momentum(s, d, 3)
    s2 = s.copy()
    s2.iloc[6] = 1.0   # change the future -> same answer
    assert sg.momentum(s2, d, 3) == a
    # NaN is skipped: obs up to d = [100,101,103,104,105]; lookback 3 -> 105/101-1
    assert a == pytest.approx(105 / 101 - 1)


def test_momentum_nonpositive_base():
    s = mk([0, 1, 2, 3])
    assert sg.momentum(s, s.index[-1], 3) is None


# ---- ranking: ties, missing data, stale ---------------------------------------
def panel(**cols):
    return {k: v for k, v in cols.items()}


def test_rank_orders_filters_nonpositive_and_limits_n():
    p = panel(A=mk([100] * 5 + [110]), B=mk([100] * 5 + [150]), C=mk([100] * 5 + [90]), D=mk([100] * 5 + [120]))
    r = sg.rank_momentum(p, p["A"].index[-1], n=2, lookback=5, min_mom=0.0)
    assert [x["symbol"] for x in r] == ["B", "D"]
    r_all = sg.rank_momentum(p, p["A"].index[-1], n=10, lookback=5)
    assert "C" not in [x["symbol"] for x in r_all]       # negative momentum excluded


def test_rank_tie_keeps_column_order():
    p = panel(Z=mk([100] * 5 + [120]), A=mk([100] * 5 + [120]), M=mk([100] * 5 + [120]))
    r = sg.rank_momentum(p, p["Z"].index[-1], n=3, lookback=5)
    assert [x["symbol"] for x in r] == ["Z", "A", "M"]    # deterministic: universe order, NOT alphabetical


def test_rank_zero_momentum_excluded():
    p = panel(A=mk([100] * 6), B=mk([100] * 5 + [101]))
    r = sg.rank_momentum(p, p["A"].index[-1], n=5, lookback=5, min_mom=0.0)
    assert [x["symbol"] for x in r] == ["B"]


def test_rank_missing_history_skipped():
    short = mk([100, 110, 120])
    p = panel(A=mk([100] * 5 + [130]), NEW=short)
    r = sg.rank_momentum(p, p["A"].index[-1], n=5, lookback=5)
    assert [x["symbol"] for x in r] == ["A"]


def test_rank_missing_values_inside_series():
    s = mk([100, np.nan, 100, 100, 100, 100, 130])
    p = panel(A=s)
    # only 6 non-NaN obs -> lookback 5 needs 6 obs -> ok; lookback 6 needs 7 -> excluded
    assert len(sg.rank_momentum(p, s.index[-1], lookback=5)) == 1
    assert len(sg.rank_momentum(p, s.index[-1], lookback=6)) == 0


def test_rank_stale_guard():
    a = mk([100] * 5 + [150])
    b = mk([100] * 5 + [200], start="2019-06-03")   # stops long before a ends (suspended)
    p = panel(A=a, B=b)
    d = a.index[-1]
    assert [x["symbol"] for x in sg.rank_momentum(p, d, lookback=5)][0] == "B"           # backtest default: no guard
    assert [x["symbol"] for x in sg.rank_momentum(p, d, lookback=5, max_stale_days=5)] == ["A"]  # live guard


# ---- regimes ------------------------------------------------------------------
def test_thai_regime_priority():
    up = mk(list(range(1, 40)))
    dn = mk(list(range(40, 1, -1)))
    f = lambda s: sg.sma(s, 5).dropna()
    d = up.index[-1]
    assert sg.thai_regime(up, f(up), dn, f(dn), d) == "STOCKS"
    assert sg.thai_regime(dn, f(dn), up, f(up), d) == "GOLD"
    assert sg.thai_regime(dn, f(dn), dn, f(dn), d) == "CASH"


# ---- US targets ---------------------------------------------------------------
def us_case(risk_path, gld_path, mode):
    r, g = mk(risk_path), mk(gld_path)
    f = lambda s: sg.sma(s, 5).dropna()
    return sg.us_target(mode, r, f(r), g, f(g), r.index[-1], "SGOV", lookback=5)


def test_us_p2_only_looks_at_risk():
    up, dn = list(range(10, 30)), list(range(30, 10, -1))
    assert us_case(up, dn, "P2") == "RISK"
    assert us_case(dn, up, "P2") == "SGOV"


def test_us_p3_picks_higher_momentum_among_valid():
    a = list(range(100, 120))                 # +~25% over 5 obs? small slope
    b = [100 + 3 * i for i in range(20)]      # steeper
    assert us_case(a, b, "P3") == "GLD"
    assert us_case(b, a, "P3") == "RISK"


def test_us_p3_requires_positive_momentum_and_sma():
    dn = list(range(30, 10, -1))
    up = list(range(10, 30))
    assert us_case(dn, dn, "P3") == "SGOV"
    assert us_case(dn, up, "P3") == "GLD"


def test_us_p3_exact_tie_prefers_risk_asset():
    p = list(range(10, 30))
    assert us_case(p, p, "P3") == "RISK"


def test_us_invalid_mode():
    with pytest.raises(ValueError):
        us_case([1] * 10, [1] * 10, "P9")


# ---- month-end handling -----------------------------------------------------------
def test_true_month_ends_uses_last_trading_day_present():
    idx = pd.DatetimeIndex(["2024-01-30", "2024-01-31", "2024-02-28", "2024-02-29", "2024-03-27", "2024-03-28",
                            "2024-04-02"])
    ends = sg.true_month_ends(idx)
    assert list(ends.strftime("%Y-%m-%d")) == ["2024-01-31", "2024-02-29", "2024-03-28", "2024-04-02"]


def test_true_month_ends_weekend_and_holiday():
    # 2023-12-29 is the last bday (Dec 30/31 weekend); 2024-03-28 (Thu) is last present day (Good Friday 29th closed)
    idx = pd.DatetimeIndex(["2023-12-28", "2023-12-29", "2024-01-02", "2024-03-27", "2024-03-28", "2024-04-01"])
    ends = sg.true_month_ends(idx)
    assert pd.Timestamp("2023-12-29") in ends and pd.Timestamp("2024-03-28") in ends
    assert pd.Timestamp("2024-01-02") in ends  # only Jan bar present here -> that is its "month end"


def test_last_on_or_before_semantics():
    s = mk([1, 2, 3], start="2024-01-02")
    assert sg.last_on_or_before(s, "2024-01-01") is None
    assert sg.last_on_or_before(s, "2024-01-03") == 2.0
    assert sg.last_on_or_before(s, "2024-12-31") == 3.0   # carries last value (holiday / stale)
    assert sg.last_on_or_before(pd.Series(dtype=float), "2024-01-03") is None


# ---- fx / t-bill / weights -------------------------------------------------------------
def test_fx_spike_cleaning_only_drops_reverting_spikes():
    fx = mk([33, 33, 40, 33, 33, 34.5, 36, 36], freq="B")   # 40 reverts (bad tick); 33->34.5->36 are real moves
    cl, dropped = sg.clean_fx_spikes(fx, 0.025)
    assert fx.index[2] in dropped and cl.iloc[2] == 33
    assert cl.iloc[-1] == 36


def test_tbill_index_monotone():
    irx = mk([4.0] * 30)
    idx = sg.tbill_tr_index(irx)
    assert idx.is_monotonic_increasing and idx.iloc[0] == 1.0 and idx.iloc[-1] > 1.0


def test_target_weights_sum_to_one():
    names = [{"symbol": f"S{i}.BK"} for i in range(5)]
    w = sg.target_weights("P3", "STOCKS", names, "GLD")
    assert sum(w.values()) == pytest.approx(1.0)
    assert w["GLD"] == pytest.approx(0.5) and w["S0.BK"] == pytest.approx(0.1)
    w2 = sg.target_weights("P3", "GOLD", [], "GLD")
    assert w2 == {"THGOLD": 0.5, "GLD": 0.5}      # 100% gold when both sleeves hold gold
    w3 = sg.target_weights("P3", "CASH", [], "SGOV")
    assert sum(w3.values()) == pytest.approx(1.0)

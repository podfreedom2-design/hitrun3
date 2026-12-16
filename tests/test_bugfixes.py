"""Tests for the Dec-2026 external-review bug fixes (1: SET calendar, 2: refresh basis, 3a-3d engine/live)."""
import numpy as np
import pandas as pd
import pytest

import set_calendar as sc
from live_signal import classify_bar


# ───────── bug 1: SET holiday calendar / month-end status ─────────

def test_set_calendar_known_month_ends():
    assert not sc.is_trading_day("2025-12-31") and not sc.is_trading_day("2026-12-31")
    assert sc.last_trading_day_of_month(2025, 12) == pd.Timestamp("2025-12-30")
    assert sc.last_trading_day_of_month(2026, 12) == pd.Timestamp("2026-12-30")
    assert sc.is_month_end_trading_day("2025-12-30") and sc.is_month_end_trading_day("2026-12-30")
    assert not sc.is_month_end_trading_day("2026-12-29")
    assert sc.next_trading_day("2026-12-30") == pd.Timestamp("2027-01-04")   # 31 Dec + 1 Jan closed, weekend
    assert sc.last_trading_day_of_month(2026, 11) == pd.Timestamp("2026-11-30")
    assert sc.next_trading_day("2026-12-04") == pd.Timestamp("2026-12-08")    # 7 Dec (Father's Day subst.) closed


def test_set_calendar_matches_actual_set_bars(runner):
    """Every SET bar 2025-01..2026-11 is a calendar trading day and vice versa (463 days)."""
    idx = runner.mkt.set_px.index
    idx = idx[(idx >= "2025-01-01") & (idx <= "2026-11-30")]
    pred = [d for d in pd.bdate_range("2025-01-01", "2026-11-30") if sc.is_trading_day(d)]
    assert list(idx) == pred


def test_bdays_would_have_been_wrong():
    """The old check (asof + BDay(1)).month != asof.month says 30-Dec is NOT a month-end -> the bug."""
    for d in ("2025-12-30", "2026-12-30"):
        assert (pd.Timestamp(d) + pd.offsets.BDay(1)).month == 12


def _ends_through(last):
    days = [d for d in pd.bdate_range("2025-06-01", last) if sc.is_trading_day(d)]
    idx = pd.DatetimeIndex(days)
    s = pd.Series(idx.month, index=idx)
    return idx[s.ne(s.shift(-1)).to_numpy()], idx[-1]


def test_classify_30dec2025_official():
    ends, last = _ends_through("2025-12-30")
    st, le = classify_bar("2025-12-30", last, ends, now=pd.Timestamp("2025-12-30 19:00"))
    assert st == "OFFICIAL" and le == pd.Timestamp("2025-12-30")
    st, _ = classify_bar("2025-12-30", last, ends, now=pd.Timestamp("2026-01-03 09:00"))
    assert st == "OFFICIAL"


def test_classify_30dec2026_official_after_close_candidate_before():
    ends, last = _ends_through("2026-12-30")
    assert classify_bar("2026-12-30", last, ends, now=pd.Timestamp("2026-12-30 18:00"))[0] == "OFFICIAL"
    assert classify_bar("2026-12-30", last, ends, now=pd.Timestamp("2026-12-30 11:00"))[0] == "CANDIDATE"
    ends2, last2 = _ends_through("2026-12-29")
    st, le = classify_bar("2026-12-29", last2, ends2, now=pd.Timestamp("2026-12-29 18:00"))
    assert st == "INDICATIVE" and le == pd.Timestamp("2026-11-30")


def test_classify_completed_month_official():
    ends, last = _ends_through("2027-01-05")
    assert classify_bar("2026-12-30", last, ends, now=pd.Timestamp("2027-01-05 18:00"))[0] == "OFFICIAL"


def test_holiday_coverage_warning():
    assert sc.coverage_warning("2026-12-02") is None          # 2026 + 2027 present
    assert "2028" in (sc.coverage_warning("2027-12-02") or "")


# ───────── bug 2: refresh never splices two adjustment bases ─────────

def _hist(n=3000, start="2012-01-02", seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    close = 50 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "adjclose": close * 0.9,
                       "volume": 1000}, index=idx)
    df.index.name = "date"
    return df


def _write(tmp_path, df, name="X_BK.csv"):
    p = tmp_path / name
    df.reset_index().to_csv(p, index=False)
    return p


def test_dividend_rebases_whole_history(tmp_path):
    from data import _merge_write, _replace_full, read_ohlc

    full = _hist()
    old = full.iloc[:-20]
    p = _write(tmp_path, old)
    new = full.copy()
    ex = new.index[-10]                            # ex-dividend after the cached history ended
    new.loc[new.index < ex, "adjclose"] *= 0.97    # Yahoo re-bases every older adjclose
    rep = _replace_full(p, new)
    assert "error" not in rep
    assert rep["adjclose_vs_old"]["kind"] == "rebase" and rep["close_vs_old"]["kind"] == "identical"
    got = read_ohlc(p).set_index("date")
    assert np.allclose(got["adjclose"].to_numpy(), new["adjclose"].to_numpy())      # single basis
    # the OLD incremental splice would have mixed bases: 12m momentum off by ~3 %
    p2 = _write(tmp_path, old, "Y_BK.csv")
    _merge_write(p2, new.iloc[-34:], keep_old_on_overlap=True, replace_recent_days=14)
    bad = read_ohlc(p2).set_index("date")["adjclose"]
    ratio = bad / new["adjclose"]
    assert ratio.max() / ratio.min() > 1.02


def test_reverse_split_rebases_close_and_adjclose(tmp_path):
    from data import _replace_full, read_ohlc

    full = _hist(seed=3)
    old = full.iloc[:-15]
    p = _write(tmp_path, old)
    new = full.copy()
    ev = new.index[-5]
    new.loc[new.index < ev, ["open", "high", "low", "close", "adjclose"]] *= 10.0   # 1:10 reverse split
    rep = _replace_full(p, new)
    assert "error" not in rep
    assert rep["close_vs_old"]["kind"] == "rebase" and rep["adjclose_vs_old"]["kind"] == "rebase"
    assert rep["close_vs_old"]["factor"] == pytest.approx(0.1)
    got = read_ohlc(p)
    assert len(got) == len(new) and np.allclose(got["close"].to_numpy(), new["close"].to_numpy())


def test_truncated_history_rejected_old_kept(tmp_path):
    from data import _replace_full, read_ohlc

    full = _hist()
    p = _write(tmp_path, full)
    rep = _replace_full(p, full.iloc[-300:])
    assert "error" in rep and "truncated" in rep["error"]
    assert len(read_ohlc(p)) == len(full)
    assert (tmp_path / "X_BK.csv.rejected").exists()


def test_monthly_bars_rejected(tmp_path):
    """Yahoo range=max silently returns monthly bars – must be rejected, never written."""
    from data import _replace_full

    full = _hist()
    p = _write(tmp_path, full)
    rep = _replace_full(p, full.resample("ME").last())
    assert "error" in rep


def test_corrupt_new_history_rejected(tmp_path):
    from data import _replace_full, read_ohlc

    full = _hist()
    p = _write(tmp_path, full)
    new = full.copy()
    new.iloc[1000:1010, new.columns.get_loc("adjclose")] *= 1.5     # adjustment factor goes up then down
    rep = _replace_full(p, new)
    assert "error" in rep and "decreases" in rep["error"]
    assert np.allclose(read_ohlc(p)["adjclose"].to_numpy(), full["adjclose"].to_numpy())


def test_mixed_old_cache_is_repaired(tmp_path):
    from data import _replace_full, read_ohlc

    full = _hist()
    old = full.copy()
    old.iloc[-400:, old.columns.get_loc("adjclose")] *= 1.03          # legacy splice left two bases in the file
    p = _write(tmp_path, old)
    rep = _replace_full(p, full)
    assert "error" not in rep and rep["adjclose_vs_old"]["kind"] == "mixed"
    assert np.allclose(read_ohlc(p)["adjclose"].to_numpy(), full["adjclose"].to_numpy())


def test_refresh_pulls_full_history_and_fails_loudly(tmp_path, monkeypatch, cfg):
    import data

    full = _hist()
    calls = []

    def fake_dl(sym, start=None, tries=4, pause=1.5):
        calls.append((sym, start))
        if sym == "BAD.BK":
            return full.iloc[-50:]
        return full

    for s in ("AAA.BK", "BAD.BK"):
        _write(tmp_path, full.iloc[:-5], data.safe_name(s) + ".csv")
    monkeypatch.setattr(data, "_yf_download", fake_dl)
    monkeypatch.setattr(data, "load_universe", lambda c: ["AAA.BK", "BAD.BK"])
    monkeypatch.setattr("time.sleep", lambda *_: None)
    rep = data.refresh(cfg, tmp_path, only=["AAA.BK", "BAD.BK"])
    assert all(st is None for _, st in calls)                   # full history, never incremental
    assert "error" not in rep["AAA.BK"] and "error" in rep["BAD.BK"]
    assert data._print_refresh_summary(rep) == 1


# ───────── bug 3: engine + live ─────────

def test_3a_no_sgov_churn_when_parked(runner, legacy_runner):
    us_t = runner._dec_us["P3"]
    ends = list(runner.ends)
    stay = {d for i, d in enumerate(ends) if i and us_t[d] == "SGOV" and us_t[ends[i - 1]] == "SGOV"}
    assert len(stay) >= 5

    def churn(r):
        tr = []
        r.portfolio("P3", trades=tr)
        sells = [t for t in tr if t["sleeve"] == "US" and t["symbol"] == "SGOV" and t["side"] == "SELL"
                 and pd.Timestamp(t["date"]) in stay]
        return len(sells), sum(t["fee_thb"] for t in tr if t["sleeve"] == "US")

    (n_new, fee_new), (n_old, fee_old) = churn(runner), churn(legacy_runner)
    assert n_new == 0 and n_old == len(stay)
    assert fee_new < fee_old


def test_3b_gold_marked_at_bid(runner, cfg):
    from backtest import ThaiSleeve

    d = next(e for e in runner.ends if runner._dec_thai[e]["regime"] == "GOLD")
    a = ThaiSleeve(runner.mkt, cfg, 150000, gold_mark_bid=False)
    b = ThaiSleeve(runner.mkt, cfg, 150000, gold_mark_bid=True)
    for s in (a, b):
        s.sell_phase(d, "GOLD")
        s.buy_phase(d, "GOLD", [])
    sh = b.holdings["GOLD"]
    assert a.value(d)[0] - b.value(d)[0] == pytest.approx(sh * cfg["thai"]["gold_sell_spread_thb"])


def test_3d_backtest_uses_stale_filter(runner, cfg):
    assert runner._stale == cfg["live"]["max_stale_days"]
    import signals as sg

    s = pd.Series(np.linspace(1, 2, 400), index=pd.bdate_range("2020-01-01", periods=400))
    dt = s.index[-1] + pd.Timedelta(days=30)
    assert sg.rank_momentum({"X": s}, dt, 5, 252, 0.0, None)
    assert not sg.rank_momentum({"X": s}, dt, 5, 252, 0.0, runner._stale)


def test_3c_us_orders_prices_any_held_symbol(cfg):
    import copy

    from config import resolve
    from data import load_market
    from live_signal import compute_signal, us_orders

    snap = resolve(cfg["backtest"]["snapshot_dir"])
    mkt = load_market(cfg, snap, risk_symbol="QQQ")
    asof = pd.Timestamp("2026-11-27")
    sig = compute_signal(cfg, mkt, asof, "P3", asof)
    c2 = copy.deepcopy(cfg)
    c2["us"]["ignore_symbols"] = []                      # price an arbitrary held symbol (QQQM) from the data dir
    u = us_orders(c2, mkt, sig, {"cash_usd": 0, "positions": {"QQQM": 10, "SGOV": 5}}, asof, 32.0, snap)
    assert u["ref_prices_usd"]["QQQM"] and u["ref_prices_usd"]["QQQM"] > 50
    assert u["sleeve_nav_usd"] > 10 * 50
    sells = [o for o in u["orders"] if o["action"] == "SELL" and o["symbol"] == "QQQM"]
    assert sells and sells[0]["shares"] == 10 and sells[0]["gross_usd"] > 500
    u2 = us_orders(cfg, mkt, sig, {"positions": {"ZZZZ": 3}}, asof, 32.0, snap)
    assert any("NO PRICE" in n for n in u2["notes"])


def test_joint_engine_without_rebalance_equals_portfolio(runner):
    from backtest import run_joint

    p = runner.portfolio("P3")
    j = run_joint(runner.mkt, runner.cfg, runner.days, runner.ends, runner._dec_thai, runner._dec_us["P3"], 0)
    assert float((j["equity"] - p["equity"]).abs().max()) < 1e-6

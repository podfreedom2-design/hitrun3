import json
import shutil
from dataclasses import replace

import pandas as pd
import pytest

import data
import live_signal as ls
import set_calendar as setcal
import us_calendar as uscal
from config import resolve


@pytest.fixture(scope="module")
def live_cache(cfg, tmp_path_factory):
    p = tmp_path_factory.mktemp("healthy-cache")
    shutil.copytree(resolve(cfg["backtest"]["snapshot_dir"]), p, dirs_exist_ok=True)
    return p


def test_freshness_uses_bangkok_clock_not_last_bar(cfg, live_cache):
    res = ls.build(cfg, live_cache, fresh=True, now="2026-12-10 18:57+07:00")
    assert res["bar_status"] == "OFFICIAL"  # historical bar classification, not a current plan
    assert not res["data_checks"]["ok"] and not res["orders_ready"]
    assert {"SET", "signal asof"} <= set(res["data_checks"]["stale_core_series"])
    assert res["thai_orders"]["orders"] == res["us_orders"]["orders"] == []


def test_static_seed_required_for_history_not_daily_refresh(cfg, live_cache, runner):
    issues = data.validate_dir(cfg, live_cache, asof="2026-12-03")
    assert not any(i["symbol"] == "SET_SEED" and i["kind"] == "stale" for i in issues)
    res = ls.build(cfg, live_cache, fresh=True, now="2026-11-30 18:00")
    assert res["data_checks"]["ok"] and res["orders_ready"]
    assert res["execution_date"] == "2026-12-01"
    assert res["signal"]["us_asof"] == "2026-11-27"
    assert res["us_orders"]["orders"][0]["symbol"] == "SGOV"


def test_existing_holdings_are_never_assumed(cfg, live_cache):
    now = "2026-11-30 18:00"
    res = ls.build(cfg, live_cache, now=now)
    assert res["data_checks"]["ok"] and not res["orders_ready"]
    assert not res["us_orders"]["orders"]
    bad = ls.build(cfg, live_cache, holdings={"thai": {}}, now=now)
    assert not bad["orders_ready"] and not bad["us_orders"]["orders"]
    h = {"thai": {}, "us": {}}
    old = ls.build(cfg, live_cache, holdings=h, now=now, us_asof="thai_month_end")
    assert not old["orders_ready"] and not old["rebalance"]["applies_now"]
    expired = ls.build(cfg, live_cache, holdings=h, now="2026-12-01 17:01", asof="2026-11-30")
    assert not expired["orders_ready"]


def test_missing_expected_us_close_blocks_even_if_recent(cfg, live_cache, runner, monkeypatch):
    m = runner.mkt
    day = pd.Timestamp("2026-11-27")  # trading session even though it follows Thanksgiving
    monkeypatch.setattr(ls, "load_market", lambda *a, **k: replace(m, risk_close=m.risk_close.drop(day)))
    r = ls.build(cfg, live_cache, fresh=True, now="2026-11-30 18:00")
    assert "QQQ" in r["data_checks"]["stale_core_series"]
    assert not r["orders_ready"] and not r["us_orders"]["orders"]


def test_rebalance_can_sell_gold_partially_without_rebuying(cfg, runner):
    plan = ls.thai_orders(cfg, runner.mkt, {"thai_regime": "GOLD"}, {"gold_baht": 4}, "2026-11-30", -50000)
    assert not plan["blocked"]
    sell, = plan["orders"]
    assert sell["action"] == "SELL" and 0 < sell["baht_weight"] < 4
    assert sell["gross_thb"] - sell["est_spread_cost_thb"] >= 50000
    assert plan["target_gold_baht"] == pytest.approx(4 - sell["baht_weight"])
    assert plan["cash_after_thb"] >= 0


def test_us_fractional_exit_matches_budget(cfg, runner):
    plan = ls.us_orders(cfg, runner.mkt, {"us_target": "SGOV"}, {"positions": {"QQQ": 0.5}}, "2026-11-27", 34)
    sell, buy = plan["orders"]
    assert sell["action"] == "SELL" and sell["shares"] == 0.5 and sell["gross_usd"] > 0
    assert buy["action"] == "BUY" and isinstance(buy["shares"], int)
    assert buy["gross_usd"] + buy["est_commission_usd"] <= sell["gross_usd"] - sell["est_commission_usd"]
    assert plan["cash_after_usd"] >= 0


@pytest.mark.parametrize("target,held", [("SGOV", "UNKNOWN"), ("GLDM", "GLDM"), ("SGOV", "GLDM")])
def test_us_unpriced_holding_never_sells_or_funds_other_orders(cfg, runner, target, held):
    hold = {"cash_usd": 1000, "positions": {held: 100}}
    plan = ls.us_orders(cfg, runner.mkt, {"us_target": target}, hold, "2026-11-27", 34)
    assert plan["blocked"] and not plan["orders"]


def test_us_does_not_sell_parked_position_to_charge_fee_on_existing_shares(cfg, runner):
    plan = ls.us_orders(cfg, runner.mkt, {"us_target": "SGOV"}, {"positions": {"SGOV": 40}},
                        "2026-11-27", 34)
    assert not plan["blocked"] and plan["orders"] == []
    assert plan["target_shares"] == {"SGOV": 40}


def test_refresh_failure_replaces_old_sheet_and_does_not_notify(tmp_path, monkeypatch):
    out = tmp_path / "signal.json"
    out.write_text('{"orders_ready": true}', encoding="utf-8")
    monkeypatch.setattr(ls, "refresh", lambda *args: {"QQQ": {"error": "failed"}})
    monkeypatch.setattr(ls, "build", lambda *args, **kw: pytest.fail("built a signal after failed refresh"))
    assert ls.main(["--refresh", "--notify", "--json", str(out)]) == 1
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["orders_ready"] is False and "Refresh failed" in r["order_blockers"][0]


def test_refresh_cannot_mutate_the_frozen_snapshot(cfg):
    with pytest.raises(ValueError, match="frozen snapshot"):
        data.refresh(cfg, resolve(cfg["backtest"]["snapshot_dir"]))


def test_short_source_updates_overlap_without_losing_days(tmp_path):
    path = tmp_path / "set.csv"
    before = pd.DataFrame({"close": [100, 101]}, index=pd.to_datetime(["2026-11-27", "2026-11-30"]))
    after = pd.DataFrame({"close": [103]}, index=pd.to_datetime(["2026-11-30"]))
    data._merge_write(path, before, False)
    data._merge_write(path, after, True, replace_recent_days=60, preserve_uncovered=True)
    assert data.read_ohlc(path)["close"].tolist() == [100, 103]


def test_refresh_drops_unclosed_daily_equity_bars():
    df = pd.DataFrame({"close": [100., 110.]}, index=pd.to_datetime(["2026-11-27", "2026-11-30"]))
    assert len(data._closed_equity_rows(df, "Asia/Bangkok", 17, "2026-11-30 16:00+07:00")) == 1
    assert len(data._closed_equity_rows(df, "Asia/Bangkok", 17, "2026-11-30 17:01+07:00")) == 2
    assert len(data._closed_equity_rows(df, "America/New_York", 16, "2026-11-30 18:00+07:00")) == 1


def test_signal_cutoff_and_joint_execution_are_causal(runner, cfg):
    assert uscal.prior_session("2026-11-27") == pd.Timestamp("2026-11-25")
    assert ls._next_common_session(pd.Timestamp("2026-12-30")) == pd.Timestamp("2027-01-04")
    signal_date = pd.Timestamp("2020-02-28")  # decision flips if the same-date US close is read
    assert runner._dec_us["P3"][signal_date] != runner._official_dec_us["P3"][signal_date]
    sig = ls.compute_signal(cfg, runner.mkt, signal_date, "P3", uscal.prior_session(signal_date))
    expected = runner._official_dec_us["P3"][signal_date]
    assert sig["us_signal_asset"] == ("QQQ" if expected == "RISK" else expected)
    schedule = runner.official_schedule(1)
    assert all(trade > decision for trade, decision in schedule.items())
    assert set(schedule) <= (set(runner.mkt.set_px.index) & set(runner.mkt.risk_close.index))
    assert pd.Timestamp("2026-11-30") not in schedule.values()  # last signal has no later fill in snapshot
    out = runner.official("P3")
    assert all(pd.Timestamp(t["signal_date"]).month in (6, 12) for t in out["transfers"])
    assert all(t["date"] > t["signal_date"] for t in out["transfers"])


def test_incomplete_or_future_month_end_is_not_official():
    ends = pd.to_datetime(["2026-05-29", "2026-06-29", "2026-07-14"])
    assert ls.classify_bar("2026-06-29", ends[-1], ends, now="2026-07-14 18:00")[0] == "INDICATIVE"
    end = setcal.last_trading_day_of_month(2026, 12)
    assert ls.classify_bar(end, end, [end], now="2026-12-10 18:00")[0] != "OFFICIAL"

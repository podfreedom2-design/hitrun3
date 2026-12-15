"""Task-4 change log: (1) QQQ not QQQM traded, (2) GLDM traded (GLD signals), (3) variant A (6m 50/50 rebalance) is default."""
import copy
import dataclasses
import json

import pandas as pd
import pytest

import live_signal as ls
import signals as sg
import set_calendar as setcal
from backtest import windows
from config import resolve
from data import Market, load_market, validate_dir
import data as D


@pytest.fixture(scope="module")
def snap(cfg):
    return resolve(cfg["backtest"]["snapshot_dir"])


def _first_month_end(runner, label):
    return next(d for d in runner.ends if d.year >= 2021 and runner._dec_us["P3"][d] == label)


# ───────────────────────── 1 + 2: ticker mapping ─────────────────────────


def test_config_symbols(cfg):
    us = cfg["us"]
    assert us["risk_symbol_live"] == "QQQ" and us["risk_symbol_backtest"] == "QQQ"
    assert us["gold_symbol"] == "GLD" and us["gold_trade_symbol"] == "GLDM"
    assert us["park_symbol"] == "SGOV"
    assert us["ignore_symbols"] == ["QQQM"]


def test_trade_symbol_mapping(cfg):
    assert ls.trade_symbol(cfg, "GLD") == "GLDM"
    assert ls.trade_symbol(cfg, "QQQ") == "QQQ"
    assert ls.trade_symbol(cfg, "SGOV") == "SGOV" and ls.trade_symbol(cfg, "TBILL") == "TBILL"


def test_signal_never_recommends_qqqm_or_gld(cfg, runner, snap):
    seen = set()
    for d in list(runner.ends)[-60:]:
        m = load_market(cfg, snap, end=d)
        sig = ls.compute_signal(cfg, m, d, "P3", d)
        seen.add(sig["us_target"])
        assert sig["us_target"] in {"QQQ", "GLDM", "SGOV", "TBILL"}
        assert not any("QQQM" in k for k in sig["target_weights"])
        assert "GLD" not in sig["target_weights"]                    # gold is shown under its traded name
    assert {"QQQ", "GLDM"} <= seen or "QQQ" in seen


def test_gold_signal_asset_is_gld_traded_as_gldm(cfg, runner, snap):
    d = _first_month_end(runner, "GLD")
    m = load_market(cfg, snap, end=d)
    sig = ls.compute_signal(cfg, m, d, "P3", d)
    assert sig["us_signal_asset"] == "GLD" and sig["us_target"] == "GLDM"
    assert sig["inputs"]["GLD"]["sma200"]                           # signal inputs still come from GLD history
    assert sig["target_weights"]["GLDM"] == pytest.approx(0.5)


def test_risk_signal_is_qqq(cfg, runner, snap):
    d = _first_month_end(runner, "RISK")
    m = load_market(cfg, snap, end=d, risk_symbol=cfg["us"]["risk_symbol_live"])
    sig = ls.compute_signal(cfg, m, d, "P3", d)
    assert sig["us_target"] == "QQQ" and "QQQ" in sig["inputs"]


def test_orders_never_touch_qqqm(cfg, snap):
    m = load_market(cfg, snap, end="2026-11-27", risk_symbol="QQQ")
    asof = pd.Timestamp("2026-11-27")
    sig = ls.compute_signal(cfg, m, asof, "P3", asof)
    u = ls.us_orders(cfg, m, sig, {"cash_usd": 0, "positions": {"QQQM": 80, "VGT": 3, "SGOV": 5}}, asof, 33.0, snap)
    assert all(o["symbol"] != "QQQM" for o in u["orders"])
    assert "QQQM" not in u["target_shares"]
    assert u["sleeve_nav_usd"] < 5 * 120 + 3 * 1000                  # QQQM value is NOT part of the sleeve NAV
    assert any("QQQM" in n and "ignored" in n for n in u["notes"])
    assert "QQQM" in ls.render({"signal": sig, "thai_orders": {"sleeve_nav_thb": 0, "orders": [], "notes": []},
                                "us_orders": u, "rebalance_note": "", "data_checks": {"ok": True}})


def _gold_market(cfg, runner, snap, gldm=None):
    d = _first_month_end(runner, "GLD")
    m = load_market(cfg, snap, end=d)
    if gldm is not None:
        m = dataclasses.replace(m, gldm_close=gldm)
    return d, m


def test_gldm_order_uses_gldm_price_not_gld(cfg, runner, snap):
    d, m0 = _gold_market(cfg, runner, snap)
    gld_px = sg.last_on_or_before(m0.gld_close, d)
    idx = pd.date_range(d - pd.Timedelta(days=60), d, freq="B")
    gldm = pd.Series(gld_px / 7.0, index=idx)                         # synthetic GLDM price, clearly different from GLD
    d, m = _gold_market(cfg, runner, snap, gldm)
    sig = ls.compute_signal(cfg, m, d, "P3", d)
    u = ls.us_orders(cfg, m, sig, {"cash_usd": 10000.0}, d, 33.0, snap)
    buy = next(o for o in u["orders"] if o["symbol"] == "GLDM")
    p = float(gldm.iloc[-1])
    assert buy["ref_price_usd"] == pytest.approx(p) and buy["shares"] == int(10000 // (p * (1 + cfg["live"]["commission_us_pct"])))
    assert all(o["symbol"] != "GLD" for o in u["orders"])


def test_gldm_missing_blocks_orders(cfg, runner, snap):
    d, m = _gold_market(cfg, runner, snap)                            # snapshot has no GLDM file -> empty series
    assert len(m.gldm_close) == 0
    sig = ls.compute_signal(cfg, m, d, "P3", d)
    u = ls.us_orders(cfg, m, sig, {"cash_usd": 5000.0}, d, 33.0, snap)       # must not raise
    assert u["blocked"] and not u["orders"]
    assert any("GLDM PRICE UNAVAILABLE" in n for n in u["notes"])
    assert u["gold_trade_price_ok"] is False
    txt = ls.render({"signal": sig, "thai_orders": {"sleeve_nav_thb": 0, "orders": [], "notes": []}, "us_orders": u,
                     "rebalance_note": "", "data_checks": {"ok": True}})
    assert "PRICE UNAVAILABLE" in txt


def test_gldm_stale_blocks_orders(cfg, runner, snap):
    d, m0 = _gold_market(cfg, runner, snap)
    old = pd.Series([70.0, 71.0], index=[d - pd.Timedelta(days=40), d - pd.Timedelta(days=30)])
    d, m = _gold_market(cfg, runner, snap, old)
    p, warn = ls.gldm_price(cfg, m, d)
    assert p is None and "stale" in warn
    sig = ls.compute_signal(cfg, m, d, "P3", d)
    u = ls.us_orders(cfg, m, sig, {"cash_usd": 1000.0}, d, 33.0, snap)
    assert u["blocked"] and not u["orders"]


def test_data_checks_warn_but_do_not_block_when_gldm_missing(cfg, snap):
    m = load_market(cfg, snap, risk_symbol="QQQ")
    chk = ls.data_checks(cfg, m, "2026-11-30", snap)
    assert any("GLDM" in w for w in chk["warnings"])
    assert "GLDM" not in chk["stale_core_series"]
    issues = validate_dir(cfg, snap, "2026-11-30")
    gl = [i for i in issues if i["symbol"] == "GLDM"]
    assert gl and all(i["level"] == "warn" for i in gl)               # optional series: warning, never an error


def test_refresh_includes_gldm_and_its_failure_is_not_fatal(tmp_path, monkeypatch, cfg, capsys):
    full = pd.DataFrame({"date": pd.bdate_range("2018-06-26", periods=400),
                         "open": 50.0, "high": 51.0, "low": 49.0, "close": 50.0, "volume": 1000.0, "adjclose": 50.0}).set_index("date")
    calls = []

    def fake_dl(sym, start=None, tries=4, pause=1.5):
        calls.append(sym)
        if sym == "GLDM":
            raise RuntimeError("yahoo says no")
        return full

    monkeypatch.setattr(D, "_yf_download", fake_dl)
    monkeypatch.setattr("time.sleep", lambda *_: None)
    rep = D.refresh(cfg, tmp_path, only=["GLDM"])
    assert calls == ["GLDM"]                                            # GLDM is part of the Yahoo refresh list
    assert rep["GLDM"].get("optional") is True and "error" in rep["GLDM"]
    assert D._print_refresh_summary(rep) == 0                           # GLDM failure -> warning only
    assert "WARNING (optional" in capsys.readouterr().out
    assert D._print_refresh_summary({"QQQ": {"error": "x"}}) == 1       # a core failure is still fatal


# ───────────────────────── 3: variant A default, rebalance timing + amount ─────────────────────────


def test_rebalance_months_are_june_and_december():
    assert [m for m in range(1, 13) if sg.is_rebalance_month(m, 6)] == [6, 12]
    assert [m for m in range(1, 13) if sg.is_rebalance_month(m, 3)] == [3, 6, 9, 12]
    assert not any(sg.is_rebalance_month(m, 0) for m in range(1, 13))


def test_plan_rebalance_amounts():
    p = sg.plan_rebalance(180000, 120000, 0.004)
    assert p["direction"] == "THAI->US" and p["amount_thb"] == pytest.approx(30000)
    assert p["fee_thb"] == pytest.approx(120) and p["thai_after"] == pytest.approx(150000) and p["us_after"] == pytest.approx(149880)
    q = sg.plan_rebalance(100000, 160000, 0.004)
    assert q["direction"] == "US->THAI" and q["amount_thb"] == pytest.approx(30000)
    assert q["thai_after"] == pytest.approx(129880) and q["us_after"] == pytest.approx(130000)
    assert sg.plan_rebalance(150000, 150000.5)["direction"] == "NONE"


def test_official_default_is_variant_a(cfg, runner):
    from variants import run_variant

    assert runner.rebalance_cfg() == {"enabled": True, "months": 6, "transfer_cost": 0.004}
    off = runner.official("P3", delay=0)  # legacy Variant A regression, not the live convention
    a = run_variant(runner, "A")
    assert float((off["equity"] - a["equity"]).abs().max()) < 1e-6
    w = windows(off["equity"], cfg, "P3")["full"]
    assert w["cagr"] == pytest.approx(0.1793, abs=3e-4) and w["max_dd"] == pytest.approx(-0.2051, abs=3e-4)
    assert w["calmar"] == pytest.approx(0.874, abs=0.005)


def test_a_disabled_gives_independent_sleeves(cfg, runner):
    c = copy.deepcopy(cfg)
    c["variants"]["A_enabled"] = False
    from backtest import Runner

    r2 = Runner(c, mkt=runner.mkt)
    assert r2.official("P3")["transfers"] == []
    p = r2.portfolio("P3")
    assert float((r2.official("P3", delay=0)["equity"] - p["equity"]).abs().max()) < 1e-6
    assert r2.official("P3")["equity"].equals(runner.official("P3", rebalance_months=0)["equity"])


def test_backtest_transfers_only_on_jun_dec_month_ends_with_cost(runner):
    tr = runner.official("P3")["transfers"]
    ends = {str(d.date()) for d in runner.ends}
    assert tr and all(t["signal_date"] in ends and pd.Timestamp(t["signal_date"]).month in (6, 12) for t in tr)
    assert all(t["date"] > t["signal_date"] for t in tr)
    # every Jun/Dec decision date in the backtest window produced a transfer (unless already 50/50)
    jd = [d for d in runner.ends if d.month in (6, 12) and d >= runner.start]
    assert len(tr) == len(jd)
    for t in tr:
        plan = sg.plan_rebalance(t["thai_before"], t["us_before"], 0.004)
        assert t["amount_thb"] == pytest.approx(plan["amount_thb"], rel=1e-9)
        assert t["fee_thb"] == pytest.approx(plan["fee_thb"], rel=1e-9)
        assert t["from"] == ("THAI" if plan["direction"] == "THAI->US" else "US")


def test_rebalance_info_timing_30dec2026(cfg):
    # 30 Dec 2026 is the last SET trading day of 2026 (31 Dec holiday) and a rebalance month
    assert str(setcal.last_trading_day_of_month(2026, 12).date()) == "2026-12-30"
    on = ls.rebalance_info(cfg, "2026-12-30", "OFFICIAL", 180000, 120000, 33.9, True)
    assert on["is_rebalance_month"] and on["applies_now"] and on["decision_date"] == "2026-12-30"
    assert on["direction"] == "THAI->US" and on["amount_thb"] == pytest.approx(30000)
    assert on["amount_usd"] == pytest.approx(30000 / 33.9, abs=0.01) and on["fee_thb"] == pytest.approx(120)
    cand = ls.rebalance_info(cfg, "2026-12-30", "CANDIDATE", 150000, 150000, 33.9, False)
    assert not cand["applies_now"] and cand["direction"] == "NONE"
    early = ls.rebalance_info(cfg, "2026-12-02", "INDICATIVE", 180000, 120000, 33.9, True)
    assert early["is_rebalance_month"] and not early["applies_now"]
    assert early["decision_date"] == "2026-12-30" and early["days_to_decision"] == 28
    nov = ls.rebalance_info(cfg, "2026-11-30", "OFFICIAL", 180000, 120000, 33.9, True)
    assert not nov["is_rebalance_month"] and not nov["applies_now"] and nov["decision_date"] == "2026-12-30"
    jan = ls.rebalance_info(cfg, "2027-01-04", "INDICATIVE", 150000, 150000, 33.9, False)
    assert jan["decision_date"] == "2027-06-30" and not jan["is_rebalance_month"]
    jun = ls.rebalance_info(cfg, "2026-06-30", "OFFICIAL", 100000, 160000, 33.0, True)
    assert jun["applies_now"] and jun["direction"] == "US->THAI" and jun["amount_thb"] == pytest.approx(30000)
    d = ls.rebalance_info(copy.deepcopy(cfg) | {"variants": {"A_enabled": False}}, "2026-12-30", "OFFICIAL", 1, 2, 33.0, True)
    assert d == {"enabled": False}


def test_rebalance_without_holdings_shows_formula_and_example(cfg, snap):
    rb = ls.rebalance_info(cfg, "2026-12-30", "OFFICIAL", 150000, 150000, 33.9, False)
    txt = "\n".join(ls._rebalance_lines(rb))
    assert "REBALANCE PLAN" in txt and "moved =" in txt
    assert "example" in txt and "30,000" in txt and "THAI -> US" in txt
    res = ls.build(cfg, snap, asof="2026-11-30", mode="P3", capital=300000)
    assert res["rebalance"]["decision_date"] == "2026-12-30" and res["rebalance"]["leg_values_known"] is False
    assert "SLEEVE REBALANCE" in ls.render(res)


def test_live_build_applies_transfer_on_rebalance_day(cfg, snap, tmp_path):
    import shutil
    cache = tmp_path / "live"
    shutil.copytree(snap, cache)
    h = {"thai": {"cash_thb": 200000}, "us": {"cash_usd": 0, "positions": {"SGOV": 20, "QQQM": 50}}}
    res = ls.build(cfg, cache, asof="2026-06-30", now="2026-06-30 18:00", mode="P3", holdings=h)
    rb = res["rebalance"]
    assert rb["applies_now"] and rb["direction"] == "THAI->US"
    assert rb["thai_value_thb"] == pytest.approx(200000)
    assert rb["amount_thb"] == pytest.approx((rb["thai_value_thb"] - rb["us_value_thb"]) / 2, abs=0.01)
    # order sheets are sized on the post-transfer sleeve values (~50/50 minus the transfer cost)
    assert res["thai_orders"]["sleeve_nav_thb"] == pytest.approx(rb["thai_after_thb"], abs=1)
    assert res["us_orders"]["sleeve_nav_thb"] == pytest.approx(rb["us_after_thb"], rel=0.002)
    assert all(o["symbol"] != "QQQM" for o in res["us_orders"]["orders"])
    txt = ls.render(res)
    assert "TRANSFER THAI -> US" in txt and "REBALANCE PLAN" in txt and "$" in txt
    # one day earlier in the month = not the decision day -> indicative only, order sheet untouched
    res2 = ls.build(cfg, snap, asof="2026-06-29", now="2026-06-29 18:00", mode="P3", holdings=h)
    assert res2["rebalance"]["is_rebalance_month"] and not res2["rebalance"]["applies_now"]
    assert res2["thai_orders"]["sleeve_nav_thb"] == pytest.approx(200000, abs=1)

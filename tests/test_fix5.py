"""Fix-5 regression tests: plan window vs US session, exit codes, halted stocks, THGOLD freshness, gold step."""
import copy
import json
import shutil
from dataclasses import replace

import pandas as pd
import pytest

import backtest as bt
import dashboard as dash
import live_signal as ls
import signals as sg
import us_calendar as uscal
from config import resolve


@pytest.fixture(scope="module")
def live_cache(tmp_path_factory, cfg):
    p = tmp_path_factory.mktemp("fix5-cache")
    shutil.copytree(resolve(cfg["backtest"]["snapshot_dir"]), p, dirs_exist_ok=True)
    return p


def fixed_now(monkeypatch, when):
    fixed = pd.Timestamp(when)
    monkeypatch.setattr(ls, "_bangkok_now", lambda now=None: fixed if now is None else pd.Timestamp(now))


# ───────────── fix 1: plan window covers the US session of the execution day ─────────────
def test_plan_window_30_dec_2026_runs_to_5_jan_0500(cfg):
    w = ls.plan_window(cfg, "2026-12-30")
    assert w["execution_date"] == pd.Timestamp("2027-01-04")           # 31 Dec + 1 Jan SET holidays, weekend
    assert w["thai_until"] == pd.Timestamp("2027-01-04 17:00")
    assert (w["us_open"], w["us_close"]) == (pd.Timestamp("2027-01-04 21:30"), pd.Timestamp("2027-01-05 04:00"))  # EST
    assert w["us_until"] == w["until"] == pd.Timestamp("2027-01-05 05:00") and not w["early_close"]


def test_plan_window_is_dst_aware_and_knows_early_closes(cfg):
    w = ls.plan_window(cfg, "2026-06-30")                                 # EDT: US close 03:00 Bangkok
    assert w["us_close"] == pd.Timestamp("2026-07-02 03:00") and w["until"] == pd.Timestamp("2026-07-02 04:00")
    assert uscal.is_early_close("2026-11-27") and uscal.is_early_close("2026-12-24") and uscal.is_early_close("2025-07-03")
    assert not uscal.is_early_close("2026-12-23") and not uscal.is_early_close("2026-07-03")   # Jul 3 2026 is a holiday
    assert uscal.session_bounds_bangkok("2026-11-27")[1] == pd.Timestamp("2026-11-28 01:00")
    c2 = copy.deepcopy(cfg)
    c2["live"]["us_plan_buffer_hours"] = 2
    assert ls.plan_window(c2, "2026-12-30")["until"] == pd.Timestamp("2027-01-05 06:00")


def test_us_leg_still_open_after_set_close_then_expires(cfg, live_cache):
    # signal 30 Jun 2026 (QQQ target) -> execution Wed 1 Jul; EDT: US session closes Thu 2 Jul 03:00 Bangkok
    open_ = ls.build(cfg, live_cache, fresh=True, now="2026-07-01 12:00")
    assert open_["orders_ready"] and open_["execution_date"] == "2026-07-01" and open_["signal"]["asof"] == "2026-06-30"
    assert open_["plan_window"]["thai_leg_open"]
    late = ls.build(cfg, live_cache, fresh=True, now="2026-07-02 02:00")   # SET closed, US session still running
    assert late["orders_ready"] and not late["plan_window"]["thai_leg_open"] and late["us_orders"]["orders"]
    assert late["thai_orders"]["orders"] == [] and any("THAI LEG WINDOW CLOSED" in n for n in late["thai_orders"]["notes"])
    assert late["data_checks"]["ok"] and late["orders_valid_until_bangkok"] == "2026-07-02T04:00:00"
    gone = ls.build(cfg, live_cache, fresh=True, now="2026-07-02 04:01")
    assert not gone["orders_ready"] and any("planning window" in b for b in gone["order_blockers"])
    txt = ls.render(late)
    assert "THAI leg" in txt and "CLOSED" in txt and "US leg" in txt and "Thu 02 Jul 03:00" in txt and "expires Thu 02 Jul 04:00" in txt


def test_old_signal_day_is_not_stale_while_plan_window_is_open(cfg, runner, live_cache):
    asof, now = pd.Timestamp("2025-12-30"), pd.Timestamp("2026-01-06 02:00")      # 7 days after the signal, plan open to 6 Jan 05:00
    w = ls.plan_window(cfg, asof)
    kw = dict(now=now, us_dt=uscal.prior_session(asof))
    assert w["until"] == pd.Timestamp("2026-01-06 05:00")
    assert "signal asof" not in ls.data_checks(cfg, runner.mkt, asof, live_cache, window_until=w["until"], **kw)["stale_core_series"]
    assert "signal asof" in ls.data_checks(cfg, runner.mkt, asof, live_cache, **kw)["stale_core_series"]


def test_backtest_fills_both_legs_on_common_session_close_like_live(runner):
    sched = runner.official_schedule(1)
    assert sched and all(uscal.is_session(e) and e in runner.mkt.set_px.index for e in sched)
    assert all(e == ls._next_common_session(s) for e, s in list(sched.items())[-12:])   # same rule as the live plan window


def test_dashboard_hides_thai_sheet_after_set_close_but_keeps_us(cfg, monkeypatch):
    fixed_now(monkeypatch, "2027-01-05 01:00")
    stored = {"signal": {"mode": "P3"}, "data_checks": {"ok": True}, "orders_ready": True, "execution_date": "2027-01-04",
              "orders_valid_until_bangkok": "2027-01-05T05:00:00",
              "plan_window": {"signal_date": "2026-12-30", "execution_date": "2027-01-04",
                              "valid_from_bangkok": "2026-12-30T17:00:00", "thai_leg_valid_until_bangkok": "2027-01-04T17:00:00",
                              "us_session_open_bangkok": "2027-01-04T21:30:00", "us_session_close_bangkok": "2027-01-05T04:00:00",
                              "us_leg_valid_until_bangkok": "2027-01-05T05:00:00", "us_early_close": False, "thai_leg_open": True},
              "thai_orders": {"orders": [{"action": "BUY", "symbol": "THAI_ORDER_TEST"}]},
              "us_orders": {"orders": [{"action": "BUY", "symbol": "US_ORDER_TEST", "shares": 1}]}}
    html = dash.render(cfg, {"signal": stored}, None, "2027-01-05 01:00")
    assert "THAI_ORDER_TEST" not in html and "US_ORDER_TEST" in html and "THAI LEG CLOSED" in html


# ───────────── fix 2: exit codes ─────────────
def test_missing_or_invalid_holdings_exit_nonzero_but_publish_blocked_json(cfg, live_cache, tmp_path, monkeypatch, capsys):
    fixed_now(monkeypatch, "2026-11-30 18:00")
    sent = []
    monkeypatch.setattr("notify.send", lambda txt: sent.append(txt))
    out = tmp_path / "sig.json"
    assert ls.main(["--cache", str(live_cache), "--json", str(out), "--notify"]) == 1       # no --holdings / --fresh
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["orders_ready"] is False and r["input_errors"] and "--holdings" in r["input_errors"][0]
    assert "INPUT ERROR" in capsys.readouterr().err and not sent                              # no Telegram on failure
    neg = tmp_path / "neg.json"
    neg.write_text('{"thai": {"cash_thb": -5}, "us": {}}', encoding="utf-8")
    assert ls.main(["--cache", str(live_cache), "--holdings", str(neg), "--json", str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["input_errors"]
    ok = tmp_path / "ok.json"
    ok.write_text('{"thai": {}, "us": {}}', encoding="utf-8")
    assert ls.main(["--cache", str(live_cache), "--holdings", str(ok), "--json", str(out)]) == 0
    assert ls.main(["--cache", str(live_cache), "--fresh", "--json", str(out), "--notify"]) == 0 and len(sent) == 1


def test_bat_files_stop_on_failure_with_bilingual_message():
    from config import ROOT
    for name in ("SIGNAL.bat", "NOTIFY.bat"):
        raw = (ROOT / name).read_bytes()
        txt = raw.decode("utf-8")
        assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")          # CRLF: labels/goto are safe
        assert txt.count("|| goto failed") >= 4 and "exit /b 1" in txt and "holdings.json" in txt
        assert "ผิดพลาด" in txt and "FAILED" in txt


# ───────────── fix 3: halted stocks ─────────────
def _stock_case(cfg, runner, asof="2026-10-30"):
    sig = ls.compute_signal(cfg, runner.mkt, asof, "P3", uscal.prior_session(asof))
    assert sig["thai_regime"] == "STOCKS" and len(sig["thai_names"]) == 5
    return sig, [r["symbol"].removesuffix(".BK") for r in sig["thai_names"]]


def _cut(m, sym, last_day):
    raw = dict(m.thai_raw)
    s = raw[sym + ".BK"]
    raw[sym + ".BK"] = s[s.index <= pd.Timestamp(last_day)]
    return replace(m, thai_raw=raw)


def test_halted_candidate_uses_last_price_with_note_and_does_not_block(cfg, runner):
    sig, names = _stock_case(cfg, runner)
    m = _cut(runner.mkt, names[0], "2026-10-28")                        # no bar for 29 and 30 Oct
    plan = ls.thai_orders(cfg, m, sig, {"cash_thb": 5_000_000}, "2026-10-30")
    assert not plan["blocked"]
    assert any(n.startswith(f"{names[0]}: price from 2026-10-28, possibly halted/suspended - check before trading") for n in plan["notes"])
    assert {o["symbol"] for o in plan["orders"]} == set(names)           # whole sheet goes ahead
    assert next(o for o in plan["orders"] if o["symbol"] == names[0])["price_date"] == "2026-10-28"


def test_candidate_without_any_recent_price_is_skipped_rest_goes_ahead(cfg, runner):
    sig, names = _stock_case(cfg, runner)
    m = _cut(runner.mkt, names[0], "2026-10-01")                        # 29 days old > max_stale_days
    plan = ls.thai_orders(cfg, m, sig, {"cash_thb": 5_000_000}, "2026-10-30")
    assert not plan["blocked"] and {o["symbol"] for o in plan["orders"]} == set(names[1:])
    assert any(names[0] in n and "skipped" in n and "cash" in n for n in plan["notes"])
    assert plan["target_shares"].keys() == set(names[1:])


def test_held_stock_without_price_still_blocks(cfg, runner):
    sig, names = _stock_case(cfg, runner)
    m = _cut(runner.mkt, names[0], "2026-10-01")
    plan = ls.thai_orders(cfg, m, sig, {"cash_thb": 5_000_000, "positions": {names[0]: 100}}, "2026-10-30")
    assert plan["blocked"] and not plan["orders"] and any("NO PRICE" in n and names[0] in n for n in plan["notes"])


# ───────────── fix 4: THGOLD vs the real Bangkok date ─────────────
def test_thgold_checked_against_real_date_not_only_signal_date(cfg, runner, live_cache):
    asof = pd.Timestamp("2026-11-30")
    now = pd.Timestamp("2026-11-30 18:00")
    g = runner.mkt.gold
    old = replace(runner.mkt, gold=g[g.index <= pd.Timestamp("2026-11-26")])      # 4 days behind today (limit 3), within the old 5-day signal-date limit
    chk = ls.data_checks(cfg, old, asof, live_cache, now=now, us_dt=uscal.prior_session(asof))
    assert "THGOLD (vs today)" in chk["stale_core_series"] and "THGOLD" not in chk["stale_core_series"] and not chk["ok"]
    fresh = replace(runner.mkt, gold=g[g.index <= pd.Timestamp("2026-11-27")])    # Friday bar: 3 days behind -> still within the limit
    chk2 = ls.data_checks(cfg, fresh, asof, live_cache, now=now, us_dt=uscal.prior_session(asof))
    assert "THGOLD (vs today)" not in chk2["stale_core_series"]
    assert chk2["lag"]["THGOLD (vs today)"]["days_behind"] == 3


# ───────────── fix 5: configurable gold step ─────────────
def _gold(cfg, mkt, hold, adj, step=None):
    c = copy.deepcopy(cfg)
    if step is not None:
        c["live"]["gold_sell_step_baht"] = step
    return ls.thai_orders(c, mkt, {"thai_regime": "GOLD", "thai_names": []}, hold, "2026-11-30", adj)


def test_gold_sell_rounds_up_to_step_and_covers_transfer(cfg, runner):
    assert cfg["live"]["gold_sell_step_baht"] == 0.01
    plan = _gold(cfg, runner.mkt, {"gold_baht": 4}, -50000)
    sell, = plan["orders"]
    w = sell["baht_weight"]
    assert abs(w / 0.01 - round(w / 0.01)) < 1e-6
    assert sell["gross_thb"] - sell["est_spread_cost_thb"] >= 50000 and plan["cash_after_thb"] >= 0
    bid = ls._price(runner.mkt.gold, "2026-11-30", 5) - cfg["thai"]["gold_sell_spread_thb"]
    assert w * bid - 50000 < 0.01 * bid                                   # rounded up by less than one step
    big = _gold(cfg, runner.mkt, {"gold_baht": 4}, -20000, step=0.5)["orders"][0]["baht_weight"]
    assert big == 0.5
    capped = _gold(cfg, runner.mkt, {"gold_baht": 0.4}, -20000, step=0.5)
    assert capped["orders"][0]["baht_weight"] == 0.4 and not capped["blocked"]    # capped at the holding (still covers the need)


def test_gold_buy_rounds_down_to_step(cfg, runner):
    for step in (0.01, 0.5):
        o, = _gold(cfg, runner.mkt, {"cash_thb": 100000}, 0, step=step)["orders"]
        assert o["action"] == "BUY" and abs(o["baht_weight"] / step - round(o["baht_weight"] / step)) < 1e-6
        assert o["gross_thb"] + o["est_fee_thb"] <= 100000
        assert 100000 - (o["gross_thb"] + o["est_fee_thb"]) < step * o["ref_price_thb"] + 1


def test_invalid_gold_step_is_rejected(cfg):
    c = copy.deepcopy(cfg)
    c["live"]["gold_sell_step_baht"] = 0
    with pytest.raises(ValueError):
        ls.gold_step(c)

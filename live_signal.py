"""live_signal.py — compute the CURRENT P3/P2 target and a DRY-RUN order sheet.   *** NO BROKER EXECUTION. ***

It only reads price files and (optionally) a holdings JSON, then prints / writes the orders you would place by hand
at your Thai broker (Thai sleeve) and on Webull (US sleeve).

  python live_signal.py                                   # signal only (no holdings)
  python live_signal.py --fresh                           # explicit first deployment of capital_thb
  python live_signal.py --capital 300000 --holdings holdings.json
  python live_signal.py --refresh                         # update data/cache from the web first
  python live_signal.py --mode P2 --asof 2026-11-30 --json results/signal.json --notify

holdings.json (both accounts required; individual fields can be omitted for zero):
  {"thai": {"cash_thb": 150000, "positions": {"ADVANC": 300, "PTT": 1000}, "gold_baht": 0.0},
   "us":   {"cash_usd": 0, "positions": {"SGOV": 44}}}

Official rules = P3 + variant A (Task-4): on the Jun + Dec month-end the Thai and US sleeves are brought back to 50/50.
With a holdings.json the transfer direction + THB/USD amount are computed from the two sleeve values; without one the
sleeves are assumed 50/50 (fresh deployment) and only the formula + an example are shown.  QQQM (POD's personal DCA pot)
is never traded by the system and is ignored if it appears in holdings.json.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import pandas as pd

import signals as sg
from config import ROOT, load_config, resolve
import set_calendar as setcal
import us_calendar as uscal
from data import Market, load_market, load_series, refresh, validate_dir

NO_EXEC = "DRY-RUN ONLY — this program never connects to a broker. / โปรแกรมนี้ไม่ส่งคำสั่งซื้อขายจริง"


def trade_symbol(cfg: dict, signal_asset: str) -> str:
    """Signal asset -> instrument that is actually bought/sold.  'GLD' (signal series) -> GLDM; QQQ/SGOV/TBILL unchanged."""
    if signal_asset == cfg["us"]["gold_symbol"]:
        return cfg["us"].get("gold_trade_symbol") or signal_asset
    return signal_asset


def _fmt_pct(x):
    return "n/a" if x is None else f"{x:+.1%}"


def _bar_date(ser, dt):
    day = sg.last_date_on_or_before(ser, dt)
    return None if day is None else str(day.date())


def _amount(x):
    v = float(x)
    if not math.isfinite(v) or v < 0:
        raise ValueError(f"invalid cash or quantity: {x!r}")
    return v


def _qty(x):
    return int(x) if float(x).is_integer() else x


def _positions(hold, normalize):
    out = {}
    for symbol, amount in (hold.get("positions") or {}).items():
        symbol = normalize(symbol)
        q = _amount(amount)
        if q:
            out[symbol] = out.get(symbol, 0) + q
    return out


def _price(ser, asof, max_age):
    d = sg.last_date_on_or_before(ser, asof)
    if d is None or (pd.Timestamp(asof) - d).days > max_age:
        return None
    p = sg.last_on_or_before(ser, asof)
    return p if p is not None and math.isfinite(p) and p > 0 else None


def compute_signal(cfg: dict, mkt: Market, asof, mode: str, us_dt=None) -> dict:
    """All signal inputs + decisions as of `asof` (Thai calendar date) – US data up to `us_dt` (default asof)."""
    s = cfg["signals"]
    us_dt = pd.Timestamp(us_dt) if us_dt is not None else pd.Timestamp(asof)
    asof = pd.Timestamp(asof)
    reg = sg.thai_regime(mkt.set_px, mkt.set_sma, mkt.gold, mkt.gold_sma, asof)
    stale = cfg["live"]["max_stale_days"]
    ranking = sg.rank_momentum(mkt.thai_adj, asof, max(10, s["top_n"]), s["mom_days"], s["min_mom"], stale)
    names = ranking[: s["top_n"]] if reg == "STOCKS" else []
    sgov_listed = pd.Timestamp(cfg["us"]["sgov_listed"])
    park = "SGOV" if us_dt >= sgov_listed else "TBILL"
    us_tgt = sg.us_target(mode, mkt.risk_usd, mkt.risk_sma, mkt.gld_usd, mkt.gld_sma, us_dt, park, s["mom_days"])
    px = sg.last_on_or_before
    risk_label = mkt.risk_symbol
    inputs = {
        "SET": {"close": px(mkt.set_px, asof), "sma200": px(mkt.set_sma, asof), "bar_date": _bar_date(mkt.set_px, asof)},
        "THGOLD": {"close": px(mkt.gold, asof), "sma200": px(mkt.gold_sma, asof), "bar_date": _bar_date(mkt.gold, asof)},
        risk_label: {"close": px(mkt.risk_usd, us_dt), "sma200": px(mkt.risk_sma, us_dt), "mom12m": sg.momentum(mkt.risk_usd, us_dt, s["mom_days"]),
                     "bar_date": _bar_date(mkt.risk_usd, us_dt)},
        "GLD": {"close": px(mkt.gld_usd, us_dt), "sma200": px(mkt.gld_sma, us_dt), "mom12m": sg.momentum(mkt.gld_usd, us_dt, s["mom_days"]),
                "bar_date": _bar_date(mkt.gld_usd, us_dt)},
        "USDTHB": px(mkt.fx_usd, asof),
    }
    for k in ("SET", "THGOLD", risk_label, "GLD"):
        v = inputs[k]
        v["gap_vs_sma"] = (v["close"] / v["sma200"] - 1) if v["close"] and v["sma200"] else None
    signal_asset = risk_label if us_tgt == "RISK" else us_tgt       # QQQ | GLD | SGOV/TBILL (what the signal picked)
    us_asset = trade_symbol(cfg, signal_asset)                       # QQQ | GLDM | SGOV/TBILL (what you actually trade)
    sp = cfg["split"]
    weights = sg.target_weights(mode, reg, names, us_asset, sp["thai"], sp["us"], s["top_n"])
    return {"asof": str(asof.date()), "us_asof": str(us_dt.date()), "mode": mode, "thai_regime": reg, "thai_names": names,
            "thai_ranking_top10": ranking, "us_target": us_asset, "us_signal_asset": signal_asset, "inputs": inputs, "target_weights": weights}


def _price_dated(ser, asof, max_age):
    """(price, bar_date) of the last valid bar <= asof that is at most max_age days old, else (None, None)."""
    d = sg.last_date_on_or_before(ser, asof)
    if d is None or (pd.Timestamp(asof) - d).days > max_age:
        return None, None
    p = sg.last_on_or_before(ser, asof)
    return (p, d) if p is not None and math.isfinite(p) and p > 0 else (None, None)


def gold_step(cfg: dict) -> float:
    """Smallest THGOLD trade increment in baht-weight (live.gold_sell_step_baht, default 0.01)."""
    step = float(cfg["live"].get("gold_sell_step_baht", 0.01))
    if not math.isfinite(step) or step <= 0:
        raise ValueError(f"live.gold_sell_step_baht must be > 0, got {step!r}")
    return step


def _ceil_step(x: float, step: float) -> float:
    return round(math.ceil(x / step - 1e-9) * step, 6)


def _floor_step(x: float, step: float) -> float:
    return round(math.floor(x / step + 1e-9) * step, 6)


def thai_positions(hold):
    """Thai stock positions, tickers normalised (upper-case, no .BK); whole shares only. Shared by the order
    sheet and the holdings validator / dashboard editor so both apply exactly the same rule."""
    pos = _positions(hold, lambda k: k.strip().upper().removesuffix(".BK"))
    if any(q != int(q) for q in pos.values()):
        raise ValueError("Thai stock holdings must be whole shares")
    return pos


def validate_holdings(h) -> list[str]:
    """Return the list of problems in a holdings dict (empty list = valid). Same checks the order sheet applies."""
    if not isinstance(h, dict) or not all(isinstance(h.get(k), dict) for k in ("thai", "us")):
        return ["Holdings must contain both thai and us accounts (empty objects are allowed)"]
    try:
        _amount(h["thai"].get("cash_thb", 0.0))
        _amount(h["thai"].get("gold_baht", 0.0))
        thai_positions(h["thai"])
        _amount(h["us"].get("cash_usd", 0.0))
        _positions(h["us"], lambda k: k.strip().upper())
    except (ValueError, TypeError, AttributeError) as exc:
        return [f"Invalid holdings: {exc}"]
    return []


def load_holdings(path) -> dict:
    """Read a holdings JSON file (UTF-8, a BOM written by old Notepad is tolerated); the CLI and the editor share this."""
    h = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(h, dict):
        raise ValueError("--holdings must contain a JSON object with thai and us accounts")
    return h


def thai_orders(cfg: dict, mkt: Market, sig: dict, hold: dict, asof, cash_adjust: float = 0.0) -> dict:
    """Plan sells first; size buys only from net cash after the transfer and fees.

    Prices: the last close within live.max_stale_days is used (a halted stock keeps its last price, flagged in notes).
    A held stock with no usable price blocks the sheet; a not-held candidate with no usable price is skipped (cash)."""
    th = cfg["thai"]
    comm = cfg["live"]["commission_th_pct"]
    max_age = cfg["live"]["max_stale_days"]
    step = gold_step(cfg)
    asof = pd.Timestamp(asof).normalize()
    cash = _amount(hold.get("cash_thb", 0.0)) + cash_adjust
    pos = thai_positions(hold)
    gold_baht = _amount(hold.get("gold_baht", 0.0))
    gold_px = _price(mkt.gold, asof, max_age)
    bid = (gold_px or 0) - th["gold_sell_spread_thb"]
    reg = sig["thai_regime"]
    cand = [r["symbol"].removesuffix(".BK") for r in sig["thai_names"]] if reg == "STOCKS" else []
    prices, pdates = {}, {}
    for s_ in set(pos) | set(cand):
        prices[s_], pdates[s_] = _price_dated(mkt.thai_raw.get(s_ + ".BK"), asof, max_age)
    problems = [f"NO PRICE (missing/stale) for held {s_}" for s_ in sorted(pos) if prices[s_] is None]
    notes = []
    names = []
    for s_ in cand:
        if prices[s_] is None and s_ not in pos:
            notes.append(f"{s_}: no price within {max_age} days - skipped, its slot stays in cash")
        else:
            names.append(s_)
    for s_ in sorted(set(pos) | set(names)):
        if prices[s_] is not None and pdates[s_] < asof:
            notes.append(f"{s_}: price from {pdates[s_].date()}, possibly halted/suspended - check before trading")
    if (gold_baht or reg == "GOLD") and bid <= 0:
        problems.append("NO PRICE (missing/stale) for THGOLD")
    nav = cash + sum(q * (prices[s_] or 0) for s_, q in pos.items()) + gold_baht * max(bid, 0)
    orders = []
    target_sh: dict[str, int] = {}

    def stock(side, sym, q):
        nonlocal cash
        p = prices[sym]
        gross = round(q * p, 2)
        fee = round(gross * comm, 2)
        cash += gross - fee if side == "SELL" else -(gross + fee)
        o = {"action": side, "symbol": sym, "shares": int(q), "ref_price_thb": p, "gross_thb": gross, "est_fee_thb": fee}
        if pdates[sym] < asof:
            o["price_date"] = str(pdates[sym].date())
        orders.append(o)

    if not problems:
        lot = th["lot"]
        slot = max(nav, 0) / cfg["signals"]["top_n"]
        desired = {s_: int(slot // (prices[s_] * lot)) * lot for s_ in names}
        for sym, cur in sorted(pos.items()):
            keep = min(cur, desired.get(sym, 0))
            if keep < cur:
                stock("SELL", sym, cur - keep)
            if keep:
                target_sh[sym] = int(keep)
        if reg != "GOLD":
            sell_gold = gold_baht
        else:
            need = max(-cash, 0)
            sell_gold = min(gold_baht, _ceil_step(need / bid, step)) if need > 1e-6 else 0.0
        if sell_gold > 0:
            gross = round(sell_gold * gold_px, 2)
            spread = round(sell_gold * th["gold_sell_spread_thb"], 2)
            cash += gross - spread
            gold_baht = round(gold_baht - sell_gold, 6)
            orders.append({"action": "SELL", "symbol": "THGOLD (gold bar)", "baht_weight": round(sell_gold, 6),
                           "ref_price_thb": gold_px, "gross_thb": gross, "est_spread_cost_thb": spread})
        if cash < -1e-6 and reg == "STOCKS":
            # Free extra board lots from retained names if fees or lot sizing leave the transfer short.
            for sym, have in sorted(target_sh.items()):
                if cash >= -1e-6:
                    break
                q = min(have, math.ceil(-cash / (prices[sym] * (1 - comm) * lot)) * lot)
                stock("SELL", sym, q)
                target_sh[sym] -= q
        if cash < -1e-6:
            problems.append("Insufficient settled/estimated sale proceeds for Thai transfer")
        if not problems and reg == "STOCKS":
            for sym in names:
                have = target_sh.get(sym, 0)
                p = prices[sym]
                n = min((desired[sym] - have) // lot, int(cash // (p * lot * (1 + comm))))
                while n > 0 and round(p * lot * n, 2) + round(round(p * lot * n, 2) * comm, 2) > cash + 1e-8:
                    n -= 1
                if n > 0:
                    stock("BUY", sym, n * lot)
                    target_sh[sym] = have + n * lot
                elif not have:
                    notes.append(f"{sym}: no affordable board lot in its slot")
        if not problems and reg == "GOLD" and not sell_gold:
            fee = th["gold_fee_thb"]
            q = _floor_step(max(0, cash - fee) / gold_px, step)
            if q > 0 and round(q * gold_px, 2) + fee <= cash + 1e-8:
                gross = round(q * gold_px, 2)
                cash -= gross + fee
                gold_baht = round(gold_baht + q, 6)
                orders.append({"action": "BUY", "symbol": "THGOLD (gold bar)", "baht_weight": q,
                               "ref_price_thb": gold_px, "gross_thb": gross, "est_fee_thb": fee})
    return {"sleeve_nav_thb": round(nav, 2), "regime": reg, "orders": [] if problems else orders,
            "notes": [*notes, *problems], "blocked": bool(problems), "cash_after_thb": round(cash, 2),
            "target_shares": {s_: q for s_, q in target_sh.items() if q} if not problems else {},
            "target_gold_baht": round(gold_baht, 4) if not problems else None,
            "gold_step_baht": step}


def gldm_price(cfg: dict, mkt: Market, us_dt, cache_dir: Path | None = None) -> tuple[float | None, str | None]:
    """Raw GLDM close for the required US session, or a diagnostic if unavailable."""
    sym = cfg["us"].get("gold_trade_symbol") or cfg["us"]["gold_symbol"]
    ser = mkt.gldm_close if mkt.gold_trade_symbol == sym else None
    if ser is None or not len(ser):
        return None, f"{sym} price file missing/empty in the data dir (run FETCH.bat)"
    d = sg.last_date_on_or_before(ser, us_dt)
    lag = (pd.Timestamp(us_dt) - d).days if d is not None else None
    if lag is None or lag > 0:
        return None, f"{sym} last bar {d.date() if d is not None else 'n/a'} is stale ({lag} days behind {pd.Timestamp(us_dt).date()})"
    p = _price(ser, us_dt, 0)
    return (p, None) if p is not None else (None, f"{sym} has no valid raw close")


def us_orders(cfg: dict, mkt: Market, sig: dict, hold: dict, us_dt, fx: float, cache_dir: Path | None = None,
              cash_adjust_usd: float = 0.0) -> dict:
    """Whole-share buys, exact sells of existing fractions, and net-cash sizing."""
    comm = cfg["live"]["commission_us_pct"]
    cash = _amount(hold.get("cash_usd", 0.0)) + cash_adjust_usd
    ignored = {x.upper() for x in cfg["us"].get("ignore_symbols", [])}
    allpos = _positions(hold, lambda k: k.strip().upper())
    pos = {k: v for k, v in allpos.items() if k not in ignored}
    risk = mkt.risk_symbol
    gtrade = cfg["us"].get("gold_trade_symbol") or cfg["us"]["gold_symbol"]
    gp, gwarn = gldm_price(cfg, mkt, us_dt, cache_dir)
    age = 0  # time cutoff already resolves to a scheduled US session
    raw = {risk: _price(mkt.risk_close, us_dt, age), "GLD": _price(mkt.gld_close, us_dt, age),
           "SGOV": _price(mkt.sgov_close, us_dt, age)}
    if gtrade != "GLD":
        raw[gtrade] = gp
    notes = [f"{s} in holdings is ignored: it is your personal DCA pot (never traded here)."
             for s in sorted(set(allpos) & ignored)]
    for sym in sorted(set(pos) - set(raw)):
        ser = load_series(Path(cache_dir), sym, "close") if cache_dir is not None else None
        raw[sym] = _price(ser, us_dt, age)
    tgt_asset = sig["us_target"]
    problems = [f"NO PRICE (missing/stale) for {s}" for s in sorted(set(pos) | {tgt_asset}) if not raw.get(s)]
    if gp is None and (gtrade in pos or tgt_asset == gtrade):
        notes.append(f"{gtrade} PRICE UNAVAILABLE: {gwarn}")
    nav = cash + sum(q * (raw.get(s) or 0) for s, q in pos.items())
    orders = []

    def amounts(sym, q):
        gross = round(q * raw[sym], 2)
        return gross, round(gross * comm, 2)

    def order(side, sym, q):
        nonlocal cash
        gross, fee = amounts(sym, q)
        cash += gross - fee if side == "SELL" else -(gross + fee)
        pos[sym] = pos.get(sym, 0) + (-q if side == "SELL" else q)
        orders.append({"action": side, "symbol": sym, "shares": _qty(q), "ref_price_usd": raw[sym],
                       "gross_usd": gross, "gross_thb": round(gross * fx, 0), "est_commission_usd": fee})

    def buyable(sym, budget):
        n = max(0, int(budget // (raw[sym] * (1 + comm))))
        while n > 0 and sum(amounts(sym, n)) > budget + 1e-8:
            n -= 1
        return n

    def raise_cash(sym, required):
        held = pos.get(sym, 0)
        if held > 0 and required > cash + 1e-8:
            q = min(held, math.ceil((required - cash) / (raw[sym] * (1 - comm))))
            gross, fee = amounts(sym, q)
            if q < held and cash + gross - fee < required - 1e-8:
                q = min(held, q + 1)
            order("SELL", sym, q)

    if not problems:
        for sym, q in sorted(pos.items()):
            if sym not in (tgt_asset, "SGOV"):
                order("SELL", sym, q)
        if cash < -1e-6:
            raise_cash("SGOV", 0)
            if tgt_asset != "SGOV":
                raise_cash(tgt_asset, 0)
        if cash < -1e-6:
            problems.append("Insufficient settled/estimated sale proceeds for US transfer")
        else:
            if tgt_asset != "SGOV":
                gross, fee = amounts("SGOV", pos["SGOV"]) if pos.get("SGOV") else (0, 0)
                n = buyable(tgt_asset, cash + gross - fee)
                if n:
                    raise_cash("SGOV", sum(amounts(tgt_asset, n)))
                    n = buyable(tgt_asset, cash)
                    if n:
                        order("BUY", tgt_asset, n)
            if raw["SGOV"] and not any(o["symbol"] == "SGOV" and o["action"] == "SELL" for o in orders):
                n = buyable("SGOV", cash)
                if n:
                    order("BUY", "SGOV", n)
    return {"sleeve_nav_usd": round(nav, 2), "sleeve_nav_thb": round(nav * fx, 0), "target": tgt_asset,
            "orders": [] if problems else orders,
            "target_shares": {s: _qty(q) for s, q in pos.items() if q > 1e-8} if not problems else {},
            "fx_usdthb": fx, "ref_prices_usd": raw, "gold_trade_price_ok": gp is not None, "gold_trade_warning": gwarn,
            "blocked": bool(problems), "cash_after_usd": round(cash, 2),
            "notes": [*notes, *problems]}


def data_checks(cfg: dict, mkt: Market, asof, cache_dir: Path, *, now=None, us_dt=None, window_until=None) -> dict:
    max_stale = cfg["live"]["max_stale_days"]
    asof = pd.Timestamp(asof).normalize()
    now = _bangkok_now(now)
    expected_set = _last_closed_set(now)
    required_us = uscal.prior_session(asof)
    us_dt = required_us if us_dt is None else pd.Timestamp(us_dt)
    lag = {}
    stale = []

    def check(name, series, cutoff, *, exact=False):
        dates = [sg.last_date_on_or_before(s, cutoff) for s in series]
        d = min(dates) if all(x is not None for x in dates) else None
        age = (cutoff - d).days if d is not None else None
        lag[name] = {"last_bar": str(d.date()) if d is not None else None, "days_behind": age}
        if age is None or age > (0 if exact else max_stale) or any(_price(s, cutoff, max_stale) is None for s in series):
            stale.append(name)

    check("SET", (mkt.set_px,), expected_set, exact=True)
    if _price(mkt.set_px, asof, 0) is None or asof > expected_set:
        stale.append("SET signal bar")
    check("THGOLD", (mkt.gold,), asof)
    # THGOLD must also be fresh against the real Bangkok date (gold bars are published daily incl. weekends)
    g_lag = int(cfg["live"].get("gold_max_stale_days", 2))
    g_last = sg.last_date_on_or_before(mkt.gold, now.normalize())
    g_age = (now.normalize() - g_last).days if g_last is not None else None
    lag["THGOLD (vs today)"] = {"last_bar": str(g_last.date()) if g_last is not None else None, "days_behind": g_age}
    if g_age is None or g_age > g_lag:
        stale.append("THGOLD (vs today)")
    check(mkt.risk_symbol, (mkt.risk_usd, mkt.risk_close), us_dt, exact=True)
    check("GLD", (mkt.gld_usd, mkt.gld_close), us_dt, exact=True)
    if us_dt >= pd.Timestamp(cfg["us"]["sgov_listed"]):
        check("SGOV", (mkt.sgov_usd, mkt.sgov_close), us_dt, exact=True)
    fx_series = load_series(cache_dir, cfg["us"]["fx_symbol"], end=asof - pd.Timedelta(days=1))
    check("USDTHB", (fx_series,), asof - pd.Timedelta(days=1))
    stale_thai = [s for s, ser in mkt.thai_adj.items() if _price(ser, asof, max_stale) is None]
    issues = validate_dir(cfg, cache_dir, check_stale=False)
    errs = [i for i in issues if i["level"] == "error"]
    in_window = window_until is not None and now < pd.Timestamp(window_until)   # official plan still open: old signal day is expected
    if (now.normalize() - asof).days > max_stale and not in_window:
        stale.append("signal asof")
    gt = cfg["us"].get("gold_trade_symbol")
    gw = gldm_price(cfg, mkt, us_dt, cache_dir)[1] if gt else None
    return {"lag": lag, "stale_core_series": stale, "stale_thai_symbols": stale_thai, "n_validation_errors": len(errs),
            "validation_errors": errs[:10], "warnings": [gw] if gw else [], "ok": not stale and not errs}


def rebalance_info(cfg: dict, asof, status: str, thai_nav_thb: float, us_nav_thb: float, fx: float, legs_known: bool) -> dict:
    """Variant A (official default): Jun + Dec official month-end -> bring the Thai and US sleeves back to 50/50.

    `applies_now` identifies an official rebalance plan; it does not mean cash is available to transfer."""
    vc = cfg.get("variants") or {}
    n, cost = int(vc.get("rebalance_months", 6)), float(vc.get("transfer_cost", 0.004))
    asof = pd.Timestamp(asof).normalize()
    if not vc.get("A_enabled", False) or not n or not fx:
        return {"enabled": False}
    fmt = lambda d: f"{d.day} {d.strftime('%b %Y')}"
    this_ok = sg.is_rebalance_month(asof.month, n)
    d_this = setcal.last_trading_day_of_month(asof.year, asof.month)
    if this_ok and asof <= d_this:
        decision = d_this
    else:                                       # next rebalance month (Jun / Dec for N=6)
        y, m = asof.year, asof.month
        for _ in range(24):
            m += 1
            if m > 12:
                m, y = 1, y + 1
            if sg.is_rebalance_month(m, n):
                break
        decision = setcal.last_trading_day_of_month(y, m)
    applies = this_ok and status == "OFFICIAL" and asof == d_this
    plan = sg.plan_rebalance(thai_nav_thb, us_nav_thb, cost)
    ex = sg.plan_rebalance(180000.0, 120000.0, cost)
    out = {
        "enabled": True, "every_n_months": n, "transfer_cost": cost,
        "is_rebalance_month": bool(this_ok), "decision_date": str(decision.date()),
        "days_to_decision": int((decision - asof).days), "applies_now": bool(applies),
        "leg_values_known": bool(legs_known), "usdthb": fx,
        "thai_value_thb": round(plan["thai_before"], 2), "us_value_thb": round(plan["us_before"], 2),
        "direction": plan["direction"], "amount_thb": round(plan["amount_thb"], 2), "amount_usd": round(plan["amount_thb"] / fx, 2),
        "fee_thb": round(plan["fee_thb"], 2), "fee_usd": round(plan["fee_thb"] / fx, 2),
        "thai_after_thb": round(plan["thai_after"], 2), "us_after_thb": round(plan["us_after"], 2),
        "formula": "moved = |Thai value - US value| / 2 ; send it from the richer leg to the poorer leg ; "
                   f"cost = {cost:.1%} of moved (the poorer leg receives moved x {1 - cost:.3f})",
        "example": {"thai_thb": 180000, "us_thb": 120000, "direction": ex["direction"], "amount_thb": round(ex["amount_thb"]),
                    "fee_thb": round(ex["fee_thb"], 2), "thai_after_thb": round(ex["thai_after"]), "us_after_thb": round(ex["us_after"])},
    }
    if applies:
        head = f"REBALANCE PLAN (decision {fmt(decision)}; execute only after cash settles)"
    elif this_ok:
        head = f"REBALANCE MONTH — transfer on the official month-end {fmt(decision)} (in {out['days_to_decision']} days); amounts below are indicative"
    else:
        head = f"Next sleeve rebalance: {fmt(decision)} (in {out['days_to_decision']} days) — nothing to transfer today"
    out["headline"] = head
    return out


def _rebalance_lines(rb: dict) -> list[str]:
    if not rb or not rb.get("enabled"):
        return []
    L = ["", f"SLEEVE REBALANCE (variant A, 50/50 every {rb['every_n_months']} months): {rb['headline']}"]
    if rb["is_rebalance_month"] or rb["applies_now"]:
        if not rb["leg_values_known"]:
            L.append("  no verified account values; no transfer instruction.")
            L.append("  " + rb["formula"])
            e = rb["example"]
            L.append(f"  example: Thai {e['thai_thb']:,} THB / US {e['us_thb']:,} THB -> move {e['amount_thb']:,} THB "
                     f"{e['direction'].replace('->', ' -> ')} (cost {e['fee_thb']:,.0f} THB) -> Thai {e['thai_after_thb']:,} / US {e['us_after_thb']:,}")
            L.append("  to see your real amount: python live_signal.py --holdings holdings.json (cash + positions of both sleeves)")
        else:
            L.append(f"  Thai leg {rb['thai_value_thb']:,.0f} THB | US leg {rb['us_value_thb']:,.0f} THB (USDTHB {rb['usdthb']:.2f})")
            if rb["direction"] == "NONE":
                L.append("  already 50/50 (within 1 THB) -> no transfer.")
            else:
                d = rb["direction"].replace("->", " -> ")
                label = "TRANSFER" if rb["applies_now"] else "PREVIEW TRANSFER"
                L.append(f"  {label} {d}: {rb['amount_thb']:,.0f} THB (~ ${rb['amount_usd']:,.2f}); est. FX/transfer cost "
                         f"{rb['fee_thb']:,.0f} THB (~ ${rb['fee_usd']:,.2f}) -> Thai {rb['thai_after_thb']:,.0f} / US {rb['us_after_thb']:,.0f} THB")
                if rb["applies_now"]:
                    L.append("  (sell first; wait for settlement and transfer credit, then recheck prices/buying power before buying)")
                else:
                    L.append("  (preview only; do not make a transfer from this preview)")
    else:
        L.append("  " + rb["formula"])
    return L


def render(res: dict) -> str:
    L = []
    sig = res["signal"]
    L.append(f"HitRun {sig['mode']}  signal as of {sig['asof']} (US data {sig['us_asof']})   {res['rebalance_note']}")
    L.append(NO_EXEC)
    L.append("-" * 78)
    i = sig["inputs"]
    for k, v in i.items():
        if k == "USDTHB":
            L.append(f"USDTHB {v:.3f}" if v is not None else "USDTHB n/a")
            continue
        extra = f"  12m {_fmt_pct(v.get('mom12m'))}" if "mom12m" in v else ""
        quote = lambda x: f"{x:,.2f}" if x is not None else "n/a"
        L.append(f"{k:7s} {quote(v['close']):>10}  SMA200 {quote(v['sma200']):>10}  gap {_fmt_pct(v['gap_vs_sma'])}{extra}   [{v['bar_date']}]")
    L.append("")
    sig_asset = sig.get("us_signal_asset")
    traded = f"{sig['us_target']}" + (f" (signal asset {sig_asset}, traded as {sig['us_target']})" if sig_asset and sig_asset != sig["us_target"] else "")
    rp = (res.get("us_orders") or {}).get("ref_prices_usd") or {}
    L.append("US order prices (raw close): " + ", ".join(f"{k} {v:,.2f}" if v else f"{k} n/a" for k, v in rp.items() if k != "GLD"
                                                       or sig.get("us_signal_asset") == "GLD") + "   [GLD = signal series only]")
    L.append(f"Thai sleeve regime : {sig['thai_regime']}   | US sleeve target : {traded}")
    if sig["thai_regime"] == "STOCKS":
        L.append("Top-5: " + ", ".join(f"{r['symbol'].replace('.BK', '')} {r['mom']:+.0%}" for r in sig["thai_names"]))
    L.append("Target weights: " + ", ".join(f"{k} {v:.0%}" for k, v in sig["target_weights"].items()))
    L.append("")
    t, u = res["thai_orders"], res["us_orders"]
    L.append(f"THAI sleeve NAV {t['sleeve_nav_thb']:,.0f} THB")
    for o in t["orders"] or [{"action": "-", "symbol": "no orders"}]:
        L.append("  " + "  ".join(f"{k}={v}" for k, v in o.items()))
    for n in t["notes"]:
        L.append("  note: " + n)
    L.append(f"US sleeve NAV {u['sleeve_nav_usd']:,.2f} USD (~{u['sleeve_nav_thb']:,.0f} THB @ {u['fx_usdthb']:.2f})")
    for o in u["orders"] or [{"action": "-", "symbol": "no orders"}]:
        L.append("  " + "  ".join(f"{k}={v}" for k, v in o.items()))
    for n in u.get("notes", []):
        L.append("  note: " + n)
    L.extend(_rebalance_lines(res.get("rebalance")))
    vp = res.get("variant_paper") or {}
    if vp and "error" not in vp:
        L.append("")
        L.append(f"[PAPER-TRADE ONLY] variant {vp['variant']}: SET above {vp['k']}/3 of SMA "
                 f"{'/'.join(vp['set_smas'])} -> Thai stocks {vp['thai_stock_exposure']:.0%} ({vp['thai_regime']}), "
                 f"US {vp['us_target']}; next 50/50 sleeve rebalance {vp['next_sleeve_rebalance']}")
    d = res["data_checks"]
    L.append("")
    if "orders_ready" in res:
        if res["orders_ready"]:
            L.extend(plan_lines(res))
        else:
            L.extend(f"ORDERS BLOCKED: {reason}" for reason in res["order_blockers"])
    for w in d.get("warnings", []):
        L.append(f"WARNING: {w}")
    L.append("DATA: " + ("OK" if d["ok"] else f"!! NOT OK  stale={d['stale_core_series']} stale_thai={len(d['stale_thai_symbols'])} validation_errors={d['n_validation_errors']}"))
    return "\n".join(L)


def plan_lines(res: dict) -> list[str]:
    """Human-readable Thai-leg / US-leg timing (all Bangkok time) for the console, Telegram and dashboard."""
    w = res.get("plan_window") or {}
    f = lambda t: pd.Timestamp(t).strftime("%a %d %b %H:%M")
    us_note = " (early close)" if w.get("us_early_close") else ""
    L = [f"ORDER PLAN — signal {w.get('signal_date')} · execution day {w.get('execution_date')} · all times Bangkok. "
         "Verify prices and settled funds first. / ใบสั่งแผน — ตรวจราคาและเงินที่เคลียร์แล้วก่อนส่งคำสั่ง",
         f"  THAI leg: trade during SET hours on {w.get('execution_date')}; Thai plan closes {f(w['thai_leg_valid_until_bangkok'])} "
         f"[{'OPEN' if w.get('thai_leg_open') else 'CLOSED'}]",
         f"  US leg  : US regular session of {w.get('execution_date')}{us_note} = {f(w['us_session_open_bangkok'])} → "
         f"{f(w['us_session_close_bangkok'])}; US plan expires {f(w['us_leg_valid_until_bangkok'])}"]
    return L


def _bangkok_now(now=None) -> pd.Timestamp:
    now = pd.Timestamp.now(tz="Asia/Bangkok") if now is None else pd.Timestamp(now)
    return now.tz_convert("Asia/Bangkok").tz_localize(None) if now.tzinfo is not None else now


def _last_closed_set(now):
    day = now.normalize() - pd.Timedelta(days=1 if now.hour < 17 else 0)
    while not setcal.is_trading_day(day):
        day -= pd.Timedelta(days=1)
    return day


def _next_common_session(day):
    day = setcal.next_trading_day(day)
    while not uscal.is_session(day):
        day = setcal.next_trading_day(day)
    return day


def plan_window(cfg: dict, signal_date) -> dict:
    """Timing of an official month-end plan (all naive Bangkok clock times).

    Thai leg : SET hours of the execution date (plan closes 17:00).
    US leg   : the US regular session labelled with the execution date (DST/early-close aware); the plan expires
               live.us_plan_buffer_hours (default 1) after that session's close.  Overall expiry = the later one."""
    sd = pd.Timestamp(signal_date).normalize()
    ex = _next_common_session(sd)
    us_open, us_close = uscal.session_bounds_bangkok(ex)
    buf = pd.Timedelta(hours=float(cfg["live"].get("us_plan_buffer_hours", 1)))
    thai_until = ex + pd.Timedelta(hours=17)
    us_until = us_close + buf
    return {"signal_date": sd, "execution_date": ex, "valid_from": sd + pd.Timedelta(hours=17), "thai_until": thai_until,
            "us_open": us_open, "us_close": us_close, "us_until": us_until, "early_close": uscal.is_early_close(ex),
            "until": max(thai_until, us_until)}


def _iso(t):
    return pd.Timestamp(t).isoformat()


def classify_bar(asof, last_set, ends, now=None) -> tuple[str, pd.Timestamp | None]:
    """OFFICIAL / CANDIDATE / INDICATIVE for the signal bar `asof` (bug-fix 1: real SET holiday calendar, not BDay).

    OFFICIAL   : asof is the last SET trading day of its month and its close is final (data already in a later month,
                 or the run is after 17:00 Bangkok on that day / on a later day).
    CANDIDATE  : asof is today's bar on the last SET trading day of the month, run before 17:00 Bangkok.
    INDICATIVE : anything else.  Returns (status, last_official_month_end)."""
    asof, last_set = pd.Timestamp(asof).normalize(), pd.Timestamp(last_set).normalize()
    ends = pd.DatetimeIndex(ends)
    now = _bangkok_now(now)
    last_closed = _last_closed_set(now)
    known = setcal.covered_years()
    done = [d for d in ends if d <= last_closed and
            (setcal.last_trading_day_of_month(d.year, d.month) == d if d.year in known
             else d.to_period("M") < last_set.to_period("M"))]
    last_end = done[-1] if done else None
    if asof in set(done):
        return "OFFICIAL", asof
    if (asof == now.normalize() == last_set and asof.year in known and
            asof == setcal.last_trading_day_of_month(asof.year, asof.month) and now.hour < 17):
        return "CANDIDATE", last_end
    return "INDICATIVE", last_end


def build(cfg: dict, cache_dir: Path, asof=None, mode=None, capital=None, holdings=None, us_asof=None,
          *, fresh=False, now=None) -> dict:
    mode = (mode or cfg["mode"]).upper()
    cap = _amount(cfg["capital_thb"] if capital is None else capital)
    now = _bangkok_now(now)
    expected = _last_closed_set(now)
    mkt = load_market(cfg, cache_dir, end=now.normalize(), risk_symbol=cfg["us"]["risk_symbol_live"])
    last_set = sg.last_date_on_or_before(mkt.set_px, expected)
    ends = sg.true_month_ends(mkt.set_px.index) if len(mkt.set_px) else []
    _, latest_official = classify_bar(last_set if last_set is not None else expected,
                                      last_set if last_set is not None else expected, ends, now)
    if asof is None and latest_official is not None and now < plan_window(cfg, latest_official)["until"]:
        asof = latest_official
    elif asof is None:
        asof = last_set if last_set is not None else expected
    else:
        asof = pd.Timestamp(asof).normalize()
    us_mode = us_asof or cfg["live"].get("us_asof", "prior_us_close")
    us_dt = uscal.prior_session(asof)
    if us_mode == "thai_month_end":
        us_dt = asof
    elif us_mode == "latest" and (last_set is None or asof >= last_set) and len(mkt.risk_usd):
        us_dt = min(mkt.risk_usd.index[-1], now.normalize())
    sig = compute_signal(cfg, mkt, asof, mode, us_dt)
    fx_cutoff = asof - pd.Timedelta(days=1)
    fx = _price(load_series(cache_dir, cfg["us"]["fx_symbol"], end=fx_cutoff), fx_cutoff, cfg["live"]["max_stale_days"])
    sig["inputs"]["USDTHB"] = fx
    sp = cfg["split"]
    if holdings is not None:
        h = holdings
    elif fresh:
        h = {"thai": {"cash_thb": cap * sp["thai"]}, "us": {"cash_usd": cap * sp["us"] / fx if fx else 0}}
    else:
        h = {"thai": {}, "us": {}}
    status, last_end = classify_bar(asof, last_set if last_set is not None else expected, ends, now)
    win = plan_window(cfg, asof) if status == "OFFICIAL" else None
    execution = win["execution_date"] if win else None
    chk = data_checks(cfg, mkt, asof, cache_dir, now=now, us_dt=us_dt, window_until=win["until"] if win else None)
    blockers, input_errors = [], []
    if not chk["ok"]:
        blockers.append("DATA NOT OK")
    required_inputs = ["SET", "THGOLD", mkt.risk_symbol] + (["GLD"] if mode == "P3" else [])
    if any(sig["inputs"][name]["sma200"] is None for name in required_inputs):
        blockers.append("Insufficient price history for the required moving averages")
    if mode == "P3" and any(sig["inputs"][name]["mom12m"] is None for name in (mkt.risk_symbol, "GLD")):
        blockers.append("Insufficient US price history for the P3 momentum signal")
    if Path(cache_dir).resolve() == resolve(cfg["backtest"]["snapshot_dir"]).resolve():
        blockers.append("Frozen snapshot is for research only")
    if status != "OFFICIAL" or now >= win["until"]:
        blockers.append("Not in the current official month-end planning window")
    if us_mode != "prior_us_close":
        blockers.append("US cutoff override is research only; use prior_us_close")
    if setcal.coverage_warning(asof) or (execution is not None and execution.year not in setcal.covered_years()):
        blockers.append("Missing SET calendar coverage")
    if holdings is None and not fresh:
        msg = ("Supply --holdings holdings.json for an existing account or explicitly use --fresh for initial deployment / "
               "ไม่พบพอร์ตจริง: ใส่ --holdings holdings.json หรือใช้ --fresh เฉพาะการลงทุนครั้งแรก")
        blockers.append(msg)
        input_errors.append(msg)
    if holdings is not None and (not isinstance(h, dict) or not all(isinstance(h.get(k), dict) for k in ("thai", "us"))):
        msg = "Holdings must contain both thai and us accounts (empty objects are allowed)"
        blockers.append(msg)
        input_errors.append(msg)
        h = {}

    def plans(thai_adjust=0., us_adjust=0.):
        try:
            return (thai_orders(cfg, mkt, sig, h.get("thai", {}), asof, thai_adjust),
                    us_orders(cfg, mkt, sig, h.get("us", {}), us_dt, fx or 0, cache_dir, us_adjust))
        except (ValueError, TypeError, AttributeError) as exc:
            input_errors.append(f"Invalid holdings or price input: {exc}")
            return ({"sleeve_nav_thb": 0, "orders": [], "blocked": True, "notes": [f"Invalid holdings or price input: {exc}"]},
                    {"sleeve_nav_thb": 0, "sleeve_nav_usd": 0, "fx_usdthb": fx or 0, "orders": [], "notes": []})

    t, u = plans()
    if t.get("blocked") or u.get("blocked"):
        blockers.append("At least one sleeve cannot be priced or funded; see notes")
    # variant A (official): Jun/Dec month-end 50/50 sleeve rebalance
    rb = rebalance_info(cfg, asof, status if not blockers else "INDICATIVE", t["sleeve_nav_thb"], u["sleeve_nav_thb"],
                        fx, holdings is not None and not t.get("blocked") and not u.get("blocked"))
    if rb.get("applies_now") and rb["direction"] != "NONE":
        # the transfer happens between the sell phase and the buy phase -> size the buys on the post-transfer sleeve values
        thai_adj = -rb["amount_thb"] if rb["direction"] == "THAI->US" else rb["amount_thb"] - rb["fee_thb"]
        us_adj_thb = rb["amount_thb"] - rb["fee_thb"] if rb["direction"] == "THAI->US" else -rb["amount_thb"]
        t, u = plans(thai_adj, us_adj_thb / fx)
        if t.get("blocked") or u.get("blocked"):
            blockers.append("The estimated transfer cannot be funded by the order plan")
            rb["applies_now"] = False
            rb["headline"] = "TRANSFER BLOCKED — correct holdings/prices and re-run"
    thai_leg_open = win is not None and now < win["thai_until"]
    if win is not None and not thai_leg_open and not blockers:
        t["orders"] = []
        t["notes"] = [*t.get("notes", []), f"THAI LEG WINDOW CLOSED at {_iso(win['thai_until'])} Bangkok (SET closed) - "
                                           "do not place Thai orders from this sheet; the US leg is still open."]
    if blockers:
        for sheet in (t, u):
            sheet["orders"] = []
    note = {"OFFICIAL": "[OFFICIAL MONTH-END SIGNAL — last SET trading day of the month (SET holiday calendar), close is final]",
            "CANDIDATE": "[MONTH-END CANDIDATE — today is the last SET trading day of the month but the session may not "
                         "be closed yet (before 17:00 Bangkok); re-run after the close]",
            "INDICATIVE": (f"[INDICATIVE ONLY — official signal is taken on the last SET trading day of the month; "
                           f"last completed month-end in data = {last_end.date() if last_end is not None else 'n/a'}]")}[status]
    cw = setcal.coverage_warning(asof)
    if cw:
        note += f"  !! {cw}"
    res = {"signal": sig, "thai_orders": t, "us_orders": u, "data_checks": chk, "rebalance_note": note,
           "bar_status": status, "rebalance": rb, "set_last_trading_day_of_month": str(setcal.last_trading_day_of_month(asof.year, asof.month).date()),
           "capital_thb": cap, "dry_run": True, "fresh_deployment_assumed": holdings is None and fresh,
           "orders_ready": not blockers, "order_blockers": blockers, "input_errors": input_errors,
           "execution_date": str(execution.date()) if execution is not None else None,
           "orders_valid_until_bangkok": _iso(win["until"]) if win and not blockers else None,
           "plan_window": ({"signal_date": str(win["signal_date"].date()), "execution_date": str(execution.date()),
                            "valid_from_bangkok": _iso(win["valid_from"]), "thai_leg_valid_until_bangkok": _iso(win["thai_until"]),
                            "us_session_open_bangkok": _iso(win["us_open"]), "us_session_close_bangkok": _iso(win["us_close"]),
                            "us_leg_valid_until_bangkok": _iso(win["us_until"]), "us_early_close": bool(win["early_close"]),
                            "thai_leg_open": bool(thai_leg_open)} if win else None)}
    try:   # research variant B – PAPER-TRADE ONLY, never changes the official orders above
        from variants import live_variant_signal

        res["variant_paper"] = live_variant_signal(cfg, mkt, asof, sig["us_target"])
        if last_end is not None and asof != last_end:
            o = compute_signal(cfg, mkt, last_end, mode, uscal.prior_session(last_end))
            res["variant_paper_last_official"] = live_variant_signal(cfg, mkt, last_end, o["us_target"])
    except Exception as e:  # noqa: BLE001
        res["variant_paper"] = {"error": f"{type(e).__name__}: {e}"}
    if last_end is not None and asof != last_end:
        res["last_official_month_end_signal"] = compute_signal(cfg, mkt, last_end, mode, uscal.prior_session(last_end))
        res["last_official_month_end_signal"]["note"] = f"decision at {last_end.date()} using the prior US close"
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--mode", choices=["P3", "P2"])
    ap.add_argument("--capital", type=float)
    account = ap.add_mutually_exclusive_group()
    account.add_argument("--holdings")
    account.add_argument("--fresh", action="store_true", help="explicit first deployment; not for an existing account")
    ap.add_argument("--asof")
    ap.add_argument("--us-asof", choices=["prior_us_close", "latest", "thai_month_end"],
                    help="default: prior US close; other cutoffs are research-only")
    ap.add_argument("--cache", help="data dir (default live.cache_dir; falls back to the frozen snapshot if cache is empty)")
    ap.add_argument("--refresh", action="store_true", help="refresh data/cache from the web first")
    ap.add_argument("--json")
    ap.add_argument("--notify", action="store_true", help="send the summary via Telegram (env credentials)")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    cache = Path(a.cache) if a.cache else resolve(cfg["live"]["cache_dir"])

    def publish(payload):
        if a.json:
            path = Path(a.json)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, indent=1, default=float, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)

    try:
        if a.refresh:
            report = refresh(cfg, cache)
            failures = [sym for sym, item in report.items() if "error" in item and not item.get("optional")]
            if failures:
                raise ValueError(f"Refresh failed: {', '.join(failures)}")
        if not any(cache.glob("*.csv")):
            print(f"!! {cache} is empty -> FROZEN SNAPSHOT (research only). Run with --refresh for current data.")
            cache = resolve(cfg["backtest"]["snapshot_dir"])
        holdings = load_holdings(a.holdings) if a.holdings else None
        res = build(cfg, cache, a.asof, a.mode, a.capital, holdings, a.us_asof, fresh=a.fresh)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        msg = f"{exc}; no order sheet or notification generated."
        print(msg, file=sys.stderr)
        publish({"dry_run": True, "orders_ready": False, "order_blockers": [msg], "data_checks": {"ok": False}})
        return 1
    txt = render(res)
    print(txt)
    if "last_official_month_end_signal" in res:
        o = res["last_official_month_end_signal"]
        print(f"\nLast official month-end ({o['asof']}): Thai={o['thai_regime']}  US={o['us_target']}")
    if a.json:
        publish(res)
        print("wrote", a.json)
    rc = 0 if res["data_checks"]["ok"] and not res.get("input_errors") else 1
    for e in res.get("input_errors") or []:
        print(f"INPUT ERROR: {e}", file=sys.stderr)
    if a.notify and rc == 0:
        from notify import send
        send(txt)
    return rc


if __name__ == "__main__":
    sys.exit(main())

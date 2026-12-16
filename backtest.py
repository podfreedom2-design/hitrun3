"""Backtest engine for HitRun P3 / P2 (two independent sleeves: Thai V3 sleeve + US sleeve).

Faithful re-implementation of the SS-21 reference (/workspace/portfolio-300k-design/run_ss21.py):
  * decisions are taken at the Thai (SET) true month-end close; prices for the US sleeve are the last US close <= that date
  * Thai sleeve : 100-share lots sized on RAW close, economic shares = spend / adjclose, marks & sells at adjclose,
                  full liquidate-and-rebuy every month while in STOCKS (conservative: pays 2 x 0.168 % monthly)
  * THGOLD      : bought at the (sell/ask) series price + 5 THB fee, sold at price - 200 THB/baht spread
  * US sleeve   : 1-share lots on RAW close, economic shares = spend / adjclose, leftover parked in SGOV (T-bill TR before Jun-2020)
  * sleeves are independent (initial split only, no monthly wires)
Run:  python backtest.py            -> writes results/ (see README)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import signals as sg
import set_calendar
from config import ROOT, load_config, resolve
from data import Market, load_market
from us_calendar import prior_session

px = sg.last_on_or_before


# ───────────────────────────── scheduling & decisions ─────────────────────────────


def exec_schedule(signal_dates, sleeve_cal: pd.DatetimeIndex, delay: int, first_day: pd.Timestamp, last_day: pd.Timestamp) -> dict:
    """exec_date -> signal_date.  delay=0: trade on the signal date.  delay=k: k-th trading day (of the sleeve's own
    calendar) after the signal date.  Executions that would fall after `last_day` are dropped."""
    out = {}
    for sd in signal_dates:
        sd = pd.Timestamp(sd)
        if delay <= 0:
            ed = sd
        else:
            pos = sleeve_cal.searchsorted(sd, side="right") + delay - 1
            if pos >= len(sleeve_cal):
                continue
            ed = sleeve_cal[pos]
        if ed > last_day:
            continue
        out[max(ed, first_day) if delay > 0 else ed] = sd
    return out


def thai_decisions(mkt: Market, cfg: dict, signal_dates, max_stale_days=None) -> dict:
    s = cfg["signals"]
    out = {}
    for d in signal_dates:
        reg = sg.thai_regime(mkt.set_px, mkt.set_sma, mkt.gold, mkt.gold_sma, d)
        names = (sg.rank_momentum(mkt.thai_adj, d, s["top_n"], s["mom_days"], s["min_mom"], max_stale_days)
                 if reg == "STOCKS" else [])
        out[pd.Timestamp(d)] = {"regime": reg, "names": names}
    return out


def us_decisions(mkt: Market, cfg: dict, mode: str, signal_dates, *, prior_us_close: bool = False) -> dict:
    out = {}
    sgov_listed = pd.Timestamp(cfg["us"]["sgov_listed"])
    for d in signal_dates:
        cutoff = prior_session(d) if prior_us_close else pd.Timestamp(d)
        park = "SGOV" if (cutoff >= sgov_listed and px(mkt.sgov_thb, cutoff)) else "TBILL"
        out[pd.Timestamp(d)] = sg.us_target(mode, mkt.risk_usd, mkt.risk_sma, mkt.gld_usd, mkt.gld_sma, cutoff, park,
                                            cfg["signals"]["mom_days"])
    return out


# ───────────────────────────── Thai sleeve ─────────────────────────────


class ThaiSleeve:
    """Stateful Thai sleeve (V3 stocks / THGOLD / cash).  Same trade logic as the SS-21 reference.

    Flags (all default to the SS-21 legacy behaviour):
      gold_mark_bid   : mark THGOLD at the bid (series price - 200 THB spread) instead of the ask (bug-fix 3b)
      gold_topup_min  : when already holding gold and the regime stays GOLD, put spare cash > this into gold
                        (only matters after a sleeve transfer; None = never top up)
    """

    def __init__(self, mkt: Market, cfg: dict, capital: float, cost_mult: float = 1.0, trades: list | None = None,
                 gold_mark_bid: bool = False, gold_topup_min: float | None = None):
        th = cfg["thai"]
        self.mkt, self.cfg, self.trades = mkt, cfg, trades
        self.lot, self.top_n = th["lot"], cfg["signals"]["top_n"]
        self.cost = th["cost_side"] * cost_mult
        self.gold_fee = th["gold_fee_thb"] * cost_mult
        self.gold_spread = th["gold_sell_spread_thb"] * cost_mult
        self.gold_mark_bid = gold_mark_bid
        self.gold_topup_min = gold_topup_min
        self.cash = float(capital)
        self.holdings: dict[str, float] = {}
        self.regime = "CASH"

    def log(self, dt, side, sym, qty, price, gross, fee, note=""):
        if self.trades is not None:
            self.trades.append({"date": str(pd.Timestamp(dt).date()), "sleeve": "THAI", "side": side, "symbol": sym,
                                "qty": qty, "price_thb": price, "gross_thb": gross, "fee_thb": fee, "note": note})

    def gold_mark(self, dt):
        p = px(self.mkt.gold, dt)
        if p is None:
            return None
        return max(p - self.gold_spread, 0.0) if self.gold_mark_bid else p

    def value(self, dt):
        tot = self.cash
        vals = {}
        for sym, sh in self.holdings.items():
            p = self.gold_mark(dt) if sym == "GOLD" else px(self.mkt.thai_adj.get(sym), dt)
            if p is None:
                continue
            vals[sym] = sh * p
            tot += sh * p
        return tot, vals

    def liquidate_stocks(self, dt):
        for sym in [s for s in list(self.holdings) if s != "GOLD"]:
            p = px(self.mkt.thai_adj.get(sym), dt)
            if p is None:
                continue
            gross = self.holdings[sym] * p
            f = gross * self.cost
            self.cash += gross - f
            self.log(dt, "SELL", sym, self.holdings[sym], p, gross, f)
            del self.holdings[sym]

    def liquidate_gold(self, dt, frac: float = 1.0):
        if "GOLD" not in self.holdings:
            return
        p = px(self.mkt.gold, dt)
        if p is None:
            return
        if frac >= 1.0:
            sh = self.holdings.pop("GOLD")
        else:
            sh = self.holdings["GOLD"] * frac
            self.holdings["GOLD"] -= sh
        self.cash += sh * max(p - self.gold_spread, 0.0)
        self.log(dt, "SELL", "THGOLD", sh, p - self.gold_spread, sh * p, sh * self.gold_spread, "spread charged on sell")

    def buy_stocks(self, dt, names, budget):
        if not names or budget <= 0:
            return
        slot = budget / self.top_n
        n_picked = 0
        for r in names:
            if n_picked >= self.top_n:
                break
            sym = r["symbol"]
            p_raw = px(self.mkt.thai_raw.get(sym), dt)
            p_adj = px(self.mkt.thai_adj.get(sym), dt)
            if p_raw is None or p_raw <= 0:
                p_raw = p_adj
            if p_adj is None or p_adj <= 0 or p_raw is None or p_raw <= 0:
                continue
            lot_cost = self.lot * p_raw
            nlot = int(slot // lot_cost)
            if nlot < 1:
                continue
            gross = nlot * lot_cost
            f = gross * self.cost
            if gross + f > self.cash + 1e-6:
                continue
            self.holdings[sym] = self.holdings.get(sym, 0) + gross / p_adj
            self.cash -= gross + f
            n_picked += 1
            self.log(dt, "BUY", sym, nlot * self.lot, p_raw, gross, f, f"{nlot} lots; mom12m={r['mom']:+.1%}")

    def buy_gold(self, dt, budget):
        p = px(self.mkt.gold, dt)
        if p is None or p <= 0 or budget <= self.gold_fee:
            return
        sh = max(budget - self.gold_fee, 0) / p
        self.cash -= sh * p + self.gold_fee
        self.holdings["GOLD"] = self.holdings.get("GOLD", 0.0) + sh
        if -1 < self.cash < 0:
            self.cash = 0.0
        self.log(dt, "BUY", "THGOLD", sh, p, sh * p, self.gold_fee, "baht-weight units")

    # decision = sell phase (+ optional transfer in between) + buy phase
    def sell_phase(self, dt, new_reg):
        if new_reg != "STOCKS":
            self.liquidate_stocks(dt)
        if new_reg != "GOLD":
            self.liquidate_gold(dt)
        if new_reg == "STOCKS" and self.regime == "STOCKS" and any(k != "GOLD" for k in self.holdings):
            self.liquidate_stocks(dt)

    def buy_phase(self, dt, new_reg, names, exposure: float = 1.0):
        if new_reg == "STOCKS":
            self.buy_stocks(dt, names, self.cash * exposure)
        elif new_reg == "GOLD":
            if "GOLD" not in self.holdings:
                self.buy_gold(dt, self.cash)
            elif self.gold_topup_min is not None and self.cash > self.gold_topup_min:
                self.buy_gold(dt, self.cash)
        self.regime = new_reg

    def withdraw(self, dt, amount: float) -> float:
        """Raise `amount` THB of cash (called between sell and buy phase, so normally the cash is already there;
        only kept gold may have to be sold).  Returns the cash actually removed."""
        if self.cash < amount and "GOLD" in self.holdings:
            tot, vals = self.value(dt)
            gv = vals.get("GOLD", 0.0)
            if gv > 0:
                self.liquidate_gold(dt, min(1.0, (amount - self.cash) / gv * 1.01))
        take = min(amount, self.cash)
        self.cash -= take
        return take

    def deposit(self, amount: float):
        self.cash += amount

    def stats_row(self, dt, signal_date, nav):
        return {"date": str(dt.date()), "signal_date": str(pd.Timestamp(signal_date).date()), "regime": self.regime,
                "nav": nav, "n_stocks": sum(1 for k in self.holdings if k != "GOLD"),
                "cash": self.cash, "cash_pct": self.cash / nav if nav else 0,
                "names": ",".join(k for k in self.holdings if k != "GOLD")}


def run_thai_sleeve(mkt: Market, cfg: dict, capital: float, days, schedule: dict, decisions: dict,
                    cost_mult: float = 1.0, trades: list | None = None, start=None, gold_mark_bid: bool = False):
    """schedule: exec_date -> signal_date ; decisions: signal_date -> {regime, names[, exposure]}."""
    START = pd.Timestamp(start or cfg["backtest"]["start"])
    sl = ThaiSleeve(mkt, cfg, capital, cost_mult, trades, gold_mark_bid=gold_mark_bid)
    eq, lot_stats = [], []
    for dt in days:
        dt = pd.Timestamp(dt).normalize()
        record = dt >= START
        if dt in schedule:
            sig = decisions[schedule[dt]]
            sl.sell_phase(dt, sig["regime"])
            sl.buy_phase(dt, sig["regime"], sig["names"], sig.get("exposure", 1.0))
            if record:
                lot_stats.append(sl.stats_row(dt, schedule[dt], sl.value(dt)[0]))
        if record:
            eq.append((dt, sl.value(dt)[0]))
    s = pd.Series(dict(eq), name="equity").sort_index().clip(lower=0)
    return s, lot_stats


# ───────────────────────────── US sleeve ─────────────────────────────


class USSleeve:
    """Stateful US sleeve (QQQ/QQQM, GLD, SGOV / synthetic T-bill), valued in THB.

    park_notrade (bug-fix 3a): when the target is the park asset that is already held, keep it (no sell/re-buy churn).
    """

    def __init__(self, mkt: Market, cfg: dict, capital: float, cost_mult: float = 1.0, trades: list | None = None,
                 cost_side_override=None, park_notrade: bool = False):
        self.mkt, self.cfg, self.trades = mkt, cfg, trades
        self.cost = (cfg["us"]["cost_side"] if cost_side_override is None else cost_side_override) * cost_mult
        self.sgov_listed = pd.Timestamp(cfg["us"]["sgov_listed"])
        self.park_notrade = park_notrade
        self.cash = float(capital)
        self.pos: dict[str, float] = {}
        self._mode = "switch"
        self._tgt = None

    def thb(self, sym, dt):
        m = self.mkt
        return px({"QQQ": m.risk_thb, "GLD": m.gld_thb, "SGOV": m.sgov_thb, "TBILL": m.tbill_thb}[sym], dt)

    def raw_thb(self, sym, dt):
        m = self.mkt
        fx = px(m.fx_usd, dt)
        raw = {"QQQ": m.risk_close, "GLD": m.gld_close, "SGOV": m.sgov_close}.get(sym)
        if raw is None:
            return self.thb(sym, dt)
        r = px(raw, dt)
        return r * fx if (r and fx) else self.thb(sym, dt)

    def log(self, dt, side, sym, qty, price, gross, fee, note=""):
        if self.trades is not None:
            lab = self.mkt.risk_symbol if sym == "QQQ" else sym
            self.trades.append({"date": str(pd.Timestamp(dt).date()), "sleeve": "US", "side": side, "symbol": lab,
                                "qty": qty, "price_thb": price, "gross_thb": gross, "fee_thb": fee, "note": note})

    def value(self, dt):
        tot = self.cash
        parts = {}
        for sym, sh in self.pos.items():
            p = self.thb(sym, dt)
            if p:
                parts[sym] = sh * p
                tot += sh * p
        return tot, parts

    def sell(self, dt, sym, frac: float = 1.0):
        sh = self.pos.get(sym, 0.0)
        if sh <= 0:
            return
        p = self.thb(sym, dt)
        if p is None:
            return
        if frac < 1.0:
            sh = sh * frac
        gross = sh * p
        f = 0.0 if sym == "TBILL" else gross * self.cost
        self.cash += gross - f
        if frac >= 1.0:
            self.pos.pop(sym, None)
        else:
            self.pos[sym] -= sh
        self.log(dt, "SELL", sym, sh, p, gross, f)

    def sell_all(self, dt, keep=()):
        for sym in list(self.pos):
            if sym not in keep:
                self.sell(dt, sym)

    def buy_shares(self, dt, sym, budget):
        if budget <= 0:
            return
        if sym == "TBILL":
            p = self.thb("TBILL", dt)
            if not p or p <= 0:
                return
            self.pos["TBILL"] = self.pos.get("TBILL", 0.0) + budget / p
            self.cash -= budget
            self.log(dt, "BUY", "TBILL", budget / p, p, budget, 0.0, "synthetic T-bill (pre-SGOV)")
            return
        p_raw, p_adj = self.raw_thb(sym, dt), self.thb(sym, dt)
        if not p_raw or not p_adj or p_raw <= 0 or p_adj <= 0:
            return
        n = int(budget // (p_raw * (1 + self.cost)))
        if n < 1:
            return
        gross = n * p_raw
        f = gross * self.cost
        if gross + f > self.cash + 1e-6:
            n = int(self.cash // (p_raw * (1 + self.cost)))
            if n < 1:
                return
            gross = n * p_raw
            f = gross * self.cost
        self.pos[sym] = self.pos.get(sym, 0.0) + gross / p_adj
        self.cash -= gross + f
        self.log(dt, "BUY", sym, n, p_raw, gross, f, f"{n} share(s)")

    def park_symbol(self, dt):
        return "SGOV" if (pd.Timestamp(dt) >= self.sgov_listed and px(self.mkt.sgov_thb, dt)) else "TBILL"

    def sell_phase(self, dt, tgt):
        tgt = "QQQ" if tgt == "RISK" else tgt
        self._tgt = tgt
        risk_held = [s for s in self.pos if s in ("QQQ", "GLD")]
        if tgt in ("QQQ", "GLD") and risk_held == [tgt]:
            self._mode = "same_risk"
            self.sell_all(dt, keep=(tgt,))
        elif self.park_notrade and tgt in ("SGOV", "TBILL") and list(self.pos) == [tgt]:
            self._mode = "same_park"
        else:
            self._mode = "switch"
            self.sell_all(dt)

    def buy_phase(self, dt):
        tgt = self._tgt
        if self._mode == "same_risk":
            if self.cash > 1:
                self.buy_shares(dt, tgt, self.cash)
            if self.cash > 1:
                self.buy_shares(dt, self.park_symbol(dt), self.cash)
        elif self._mode == "same_park":
            if self.cash > 1:
                self.buy_shares(dt, tgt, self.cash)
        else:
            self.buy_shares(dt, tgt, self.cash)
            if self.cash > 1 and tgt in ("QQQ", "GLD"):
                self.buy_shares(dt, self.park_symbol(dt), self.cash)

    def withdraw(self, dt, amount: float) -> float:
        if self.cash < amount:
            tot, parts = self.value(dt)
            held = sum(parts.values())
            if held > 0:
                frac = min(1.0, (amount - self.cash) / held * (1 + self.cost) * 1.001)
                for sym in list(self.pos):
                    self.sell(dt, sym, frac)
        take = min(amount, self.cash)
        self.cash -= take
        return take

    def deposit(self, amount: float):
        self.cash += amount

    def stats_row(self, dt, signal_date, nav):
        parts = self.value(dt)[1]
        risk_v = sum(parts.get(s, 0.0) for s in ("QQQ", "GLD"))
        return {"date": str(dt.date()), "signal_date": str(pd.Timestamp(signal_date).date()), "target": self._tgt,
                "nav": nav, "pct_risk": risk_v / nav if nav else 0, "cash": self.cash}


def run_us_sleeve(mkt: Market, cfg: dict, capital: float, days, schedule: dict, targets: dict,
                  cost_mult: float = 1.0, trades: list | None = None, start=None, cost_side_override=None,
                  park_notrade: bool = False):
    START = pd.Timestamp(start or cfg["backtest"]["start"])
    sl = USSleeve(mkt, cfg, capital, cost_mult, trades, cost_side_override, park_notrade)
    eq, stats = [], []
    for dt in days:
        dt = pd.Timestamp(dt).normalize()
        record = dt >= START
        if dt in schedule:
            sl.sell_phase(dt, targets[schedule[dt]])
            sl.buy_phase(dt)
            if record:
                stats.append(sl.stats_row(dt, schedule[dt], sl.value(dt)[0]))
        if record:
            eq.append((dt, sl.value(dt)[0]))
    s = pd.Series(dict(eq), name="equity").sort_index().clip(lower=0)
    return s, stats


# ───────────────────────────── joint (sleeve-rebalancing) engine – variants A / B ─────────────────────────────


def run_joint(mkt: Market, cfg: dict, days, ends, thai_dec: dict, us_tg: dict, rebalance_months: int = 6,
              transfer_cost: float = 0.004, cost_mult: float = 1.0, thai_cost_mult: float | None = None,
              trades: list | None = None, start=None, gold_mark_bid: bool = True, park_notrade: bool = True,
              rebalance_phase: int = 0, us_cost_side: float | None = None, schedule: dict | None = None):
    """Run both sleeves on a joint execution schedule (legacy same-close if omitted).
    On scheduled rebalance decisions (month number % N == phase, Jun/Dec for N=6),
    the sleeves are brought back to 50/50 of total NAV between
    the sell phase and the buy phase; the moved amount pays `transfer_cost` (FX + transfer).  rebalance_months=0 ->
    independent sleeves (identical to Runner.portfolio with the same flags)."""
    START = pd.Timestamp(start or cfg["backtest"]["start"])
    cap, sp = cfg["capital_thb"], cfg["split"]
    tcm = cost_mult if thai_cost_mult is None else thai_cost_mult
    th = ThaiSleeve(mkt, cfg, cap * sp["thai"], tcm, trades, gold_mark_bid=gold_mark_bid, gold_topup_min=1000.0)
    us = USSleeve(mkt, cfg, cap * sp["us"], cost_mult, trades, us_cost_side, park_notrade)
    schedule = {pd.Timestamp(d): pd.Timestamp(d) for d in ends} if schedule is None else schedule
    eq, t_eq, u_eq, transfers, t_stats, u_stats = [], [], [], [], [], []
    for dt in days:
        dt = pd.Timestamp(dt).normalize()
        record = dt >= START
        if dt in schedule:
            signal_date = schedule[dt]
            sig = thai_dec[signal_date]
            th.sell_phase(dt, sig["regime"])
            us.sell_phase(dt, us_tg[signal_date])
            if sg.is_rebalance_month(signal_date.month, rebalance_months, rebalance_phase):
                tv, uv = th.value(dt)[0], us.value(dt)[0]
                diff = (tv - uv) / 2.0
                if abs(diff) > 1.0:
                    src, dst = (th, us) if diff > 0 else (us, th)
                    moved = src.withdraw(dt, abs(diff))
                    fee = moved * transfer_cost * cost_mult
                    dst.deposit(moved - fee)
                    transfers.append({"date": str(dt.date()), "signal_date": str(signal_date.date()),
                                      "from": "THAI" if src is th else "US", "amount_thb": moved,
                                      "fee_thb": fee, "thai_before": tv, "us_before": uv})
                    if trades is not None:
                        trades.append({"date": str(dt.date()), "sleeve": "XFER", "side": "MOVE",
                                       "symbol": "THAI->US" if src is th else "US->THAI", "qty": 1, "price_thb": moved,
                                       "gross_thb": moved, "fee_thb": fee, "note": f"rebalance {transfer_cost:.2%}"})
            th.buy_phase(dt, sig["regime"], sig["names"], sig.get("exposure", 1.0))
            us.buy_phase(dt)
            if record:
                t_stats.append({**th.stats_row(dt, signal_date, th.value(dt)[0]), "exposure": sig.get("exposure", 1.0),
                                "us_target": us._tgt})
                u_stats.append(us.stats_row(dt, signal_date, us.value(dt)[0]))
        if record:
            a, b = th.value(dt)[0], us.value(dt)[0]
            eq.append((dt, a + b))
            t_eq.append((dt, a))
            u_eq.append((dt, b))
    mk = lambda x: pd.Series(dict(x)).sort_index().clip(lower=0)
    return {"equity": mk(eq), "thai_eq": mk(t_eq), "us_eq": mk(u_eq), "transfers": transfers, "thai_stats": t_stats,
            "us_stats": u_stats}

# ───────────────────────────── metrics ─────────────────────────────


def scale_start(eq: pd.Series, capital: float, start) -> pd.Series:
    eq = eq[eq.index >= pd.Timestamp(start)].dropna()
    if not len(eq) or float(eq.iloc[0]) <= 0:
        return eq
    return eq / float(eq.iloc[0]) * capital


def oos_scale(eq: pd.Series, capital: float, oos_start) -> pd.Series:
    s = eq[eq.index >= pd.Timestamp(oos_start)].dropna()
    return s / float(s.iloc[0]) * capital if len(s) else s


def metrics(eq: pd.Series, label: str) -> dict:
    eq = eq.dropna()
    if len(eq) < 2:
        return {"label": label}
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    sv, ev = float(eq.iloc[0]), float(eq.iloc[-1])
    cagr = (ev / sv) ** (1 / years) - 1
    dd = eq / eq.cummax() - 1
    max_dd = float(dd.min())
    rets = eq.pct_change().dropna()
    sharpe = float(rets.mean() / rets.std() * np.sqrt(252)) if float(rets.std() or 0) else 0.0
    calmar = (cagr / abs(max_dd)) if max_dd < 0 else cagr
    yearly, worst = [], None
    for y, seg in eq.groupby(eq.index.year):
        prev = eq[eq.index < seg.index[0]]
        start_v = float(prev.iloc[-1]) if len(prev) else float(seg.iloc[0])
        ret = float(seg.iloc[-1]) / start_v - 1 if start_v else 0.0
        yearly.append({"year": int(y), "return": ret, "end": float(seg.iloc[-1])})
        if worst is None or ret < worst["return"]:
            worst = {"year": int(y), "return": ret}
    return {"label": label, "start": str(eq.index[0].date()), "end": str(eq.index[-1].date()), "start_value": round(sv, 2),
            "end_value": round(ev, 2), "cagr": float(cagr), "max_dd": max_dd, "sharpe": sharpe, "calmar": float(calmar),
            "total_return": ev / sv - 1, "worst_year": worst, "yearly": yearly, "n_days": int(len(eq))}


def windows(eq: pd.Series, cfg: dict, label: str) -> dict:
    """Full / IS (before oos_start, same start capital) / OOS (from oos_start, re-based to capital)."""
    cap, start, oos = cfg["capital_thb"], cfg["backtest"]["start"], cfg["backtest"]["oos_start"]
    full = scale_start(eq, cap, start)
    is_eq = eq[eq.index < pd.Timestamp(oos)].dropna()
    return {"full": metrics(full, f"{label} full"),
            "is": metrics(scale_start(is_eq, cap, start), f"{label} IS") if len(is_eq) > 2 else {},
            "oos": metrics(oos_scale(eq, cap, oos), f"{label} OOS")}


def combine(parts: list[tuple[pd.Series, float]], start) -> pd.Series:
    scaled = [scale_start(s, cap, start) for s, cap in parts]
    idx = scaled[0].index
    for s in scaled[1:]:
        idx = idx.union(s.index)
    idx = idx.sort_values()
    total = None
    for s in scaled:
        a = s.reindex(idx).ffill()
        total = a if total is None else total.add(a, fill_value=0.0)
    return total.sort_index().dropna()


# ───────────────────────────── orchestration ─────────────────────────────


LEGACY_FIXES = {"us_park_notrade": False, "gold_mark_bid": False, "backtest_max_stale_days": False}


def fixes_of(cfg: dict) -> dict:
    """Bug-fix switches (config `fixes:`).  All False = exact SS-21 legacy engine (parity reference)."""
    out = dict(LEGACY_FIXES)
    out.update({k: bool(v) for k, v in (cfg.get("fixes") or {}).items() if k in LEGACY_FIXES})
    return out


class Runner:
    """Computes decisions once, then runs sleeves under different cost / delay / mode settings."""

    def __init__(self, cfg: dict, mkt: Market | None = None, data_dir=None):
        self.cfg = cfg
        self.mkt = mkt or load_market(cfg, data_dir)
        self.days = list(self.mkt.cal)
        self.ends = list(self.mkt.ends)
        self.start = pd.Timestamp(cfg["backtest"]["start"])
        self.end = pd.Timestamp(cfg["backtest"]["end"])
        fx = fixes_of(cfg)
        self.fixes = fx
        self._stale = cfg["live"]["max_stale_days"] if fx["backtest_max_stale_days"] else None
        self._dec_thai = thai_decisions(self.mkt, cfg, self.ends, self._stale)
        self._dec_us = {m: us_decisions(self.mkt, cfg, m, self.ends) for m in ("P3", "P2")}
        self._official_dec_us = {m: us_decisions(self.mkt, cfg, m, self.ends, prior_us_close=True) for m in ("P3", "P2")}
        self._thai_cal = self.mkt.set_px.index
        self._us_cal = self.mkt.risk_usd.index

    def official_schedule(self, delay: int) -> dict:
        # Both sleeves execute only on a date with observed closes in both markets.
        known_us = self._us_cal.intersection(self.mkt.gld_usd.index)
        known_us = known_us.intersection(self.mkt.risk_close.index).intersection(self.mkt.gld_close.index)
        listed = pd.Timestamp(self.cfg["us"]["sgov_listed"])
        sgov_days = self.mkt.sgov_usd.index.intersection(self.mkt.sgov_close.index)
        known_us = known_us[(known_us < listed) | known_us.isin(sgov_days)]
        joint = self._thai_cal.intersection(known_us)
        joint = joint[joint >= self.days[0]]
        known_years = set_calendar.covered_years()
        ends = [d for d in self.ends if prior_session(d) in known_us and
                (d.year not in known_years or d == set_calendar.last_trading_day_of_month(d.year, d.month))]
        return exec_schedule(ends, joint, delay, self.days[0], self.days[-1])

    def schedules(self, delay: int):
        first = self.days[0]
        last = self.days[-1]
        return (exec_schedule(self.ends, self._thai_cal, delay, first, last),
                exec_schedule(self.ends, self._us_cal, delay, first, last))

    def thai(self, cap, cost_mult=1.0, delay=0, trades=None, decisions=None, mkt=None):
        sch, _ = self.schedules(delay)
        return run_thai_sleeve(mkt or self.mkt, self.cfg, cap, self.days, sch, decisions or self._dec_thai, cost_mult, trades,
                               gold_mark_bid=self.fixes["gold_mark_bid"])

    def us(self, cap, mode, cost_mult=1.0, delay=0, trades=None, targets=None, cost_side=None):
        _, sch = self.schedules(delay)
        return run_us_sleeve(self.mkt, self.cfg, cap, self.days, sch, targets or self._dec_us[mode], cost_mult, trades,
                             cost_side_override=cost_side, park_notrade=self.fixes["us_park_notrade"])

    def portfolio(self, mode, cost_mult=1.0, delay=0, trades=None, thai_decisions_=None, us_targets=None, mkt=None,
                  us_cost_side=None):
        cap = self.cfg["capital_thb"]
        sp = self.cfg["split"]
        tcap, ucap = cap * sp["thai"], cap * sp["us"]
        t_eq, t_st = self.thai(tcap, cost_mult, delay, trades, thai_decisions_, mkt)
        u_eq, u_st = self.us(ucap, mode, cost_mult, delay, trades, us_targets, us_cost_side)
        eq = combine([(t_eq, tcap), (u_eq, ucap)], self.start)
        return {"equity": eq, "thai_eq": t_eq, "us_eq": u_eq, "thai_stats": t_st, "us_stats": u_st}

    def rebalance_cfg(self) -> dict:
        """Official default rule set: variant A (sleeves back to 50/50 every N months) unless variants.A_enabled=false."""
        vc = self.cfg.get("variants") or {}
        on = bool(vc.get("A_enabled", False))
        return {"enabled": on, "months": int(vc.get("rebalance_months", 6)) if on else 0,
                "transfer_cost": float(vc.get("transfer_cost", 0.004))}

    def official(self, mode, cost_mult=1.0, trades=None, thai_decisions_=None, us_targets=None, mkt=None,
                 us_cost_side=None, rebalance_months=None, transfer_cost=None, thai_cost_mult=None, delay=None):
        """Official execution uses the prior US close and fills on the next common session.

        Explicit delay=0 is the legacy comparison, not a live execution assumption.
        """
        rb = self.rebalance_cfg()
        n = rb["months"] if rebalance_months is None else rebalance_months
        delay = int(self.cfg["backtest"].get("exec_delay_trading_days", 1) if delay is None else delay)
        if delay < 0:
            raise ValueError("execution delay must be non-negative")
        if not delay and not n:
            p = self.portfolio(mode, cost_mult, 0, trades, thai_decisions_, us_targets, mkt, us_cost_side)
            p["transfers"] = []
            return p
        j = run_joint(mkt or self.mkt, self.cfg, self.days, self.ends, thai_decisions_ or self._dec_thai,
                      us_targets if us_targets is not None else (self._official_dec_us if delay else self._dec_us)[mode],
                      rebalance_months=n,
                      transfer_cost=rb["transfer_cost"] if transfer_cost is None else transfer_cost,
                      cost_mult=cost_mult, thai_cost_mult=thai_cost_mult, trades=trades,
                      gold_mark_bid=self.fixes["gold_mark_bid"], park_notrade=self.fixes["us_park_notrade"],
                      us_cost_side=us_cost_side, schedule=self.official_schedule(delay) if delay else None)
        return j

    def thai_only(self, cost_mult=1.0):
        cap = self.cfg["capital_thb"]
        eq, st = self.thai(cap, cost_mult)
        return scale_start(eq, cap, self.start)


def benchmarks(r: Runner) -> dict[str, pd.Series]:
    """No-cost reference series (THB, 300k start): 50/50 buy&hold SET + QQQ; QQQ buy&hold; SET buy&hold; THGOLD buy&hold.
    SET is a price index (no dividends) – it flatters nothing, it is a weak benchmark."""
    cap = r.cfg["capital_thb"]
    m = r.mkt
    out = {}
    idx = m.set_px.index.union(m.risk_thb.index)
    idx = idx[(idx >= r.start) & (idx <= r.end)]
    a, b = m.set_px.reindex(idx).ffill(), m.risk_thb.reindex(idx).ffill()
    t0 = (a.notna() & b.notna()).idxmax()
    out["BH_50_50_SET_QQQ_nocost"] = (cap / 2 * (a / a.loc[t0]) + cap / 2 * (b / b.loc[t0]))[lambda s: s.index >= t0].dropna()
    out["BH_QQQ_THB_nocost"] = (cap * b / b.loc[t0])[lambda s: s.index >= t0].dropna()
    out["BH_SET_nocost"] = (cap * a / a.loc[t0])[lambda s: s.index >= t0].dropna()
    g = m.gold.reindex(idx).ffill()
    t1 = g.first_valid_index()
    out["BH_THGOLD_nocost"] = (cap * g / g.loc[t1])[lambda s: s.index >= t1].dropna()
    return out


def shuffled_regime_null(r: Runner, mode: str, n_runs: int = 200, seed: int = 7) -> dict:
    """Timing-skill test. Keep each month's stock ranking / asset set, but PERMUTE which month gets which regime
    (Thai: STOCKS/GOLD/CASH sequence; US: target sequence) -> same time-in-market, random timing. Full engine, full costs."""
    rng = np.random.default_rng(seed)
    cfg = r.cfg
    ends = r.ends
    thai_regs = [r._dec_thai[d]["regime"] for d in ends]
    delay = int(cfg["backtest"].get("exec_delay_trading_days", 1))
    us_tg = [(r._official_dec_us if delay else r._dec_us)[mode][d] for d in ends]
    ranks = {d: sg.rank_momentum(r.mkt.thai_adj, d, cfg["signals"]["top_n"], cfg["signals"]["mom_days"], cfg["signals"]["min_mom"], r._stale)
             for d in ends}
    res = []
    for _ in range(n_runs):
        tr = list(rng.permutation(thai_regs))
        ut = list(rng.permutation(us_tg))
        dec_t = {d: {"regime": tr[i], "names": ranks[d] if tr[i] == "STOCKS" else []} for i, d in enumerate(ends)}
        dec_u = {d: ut[i] if ut[i] not in ("SGOV", "TBILL") else
                 ("SGOV" if px(r.mkt.sgov_thb, prior_session(d) if delay else d) else "TBILL")
                 for i, d in enumerate(ends)}
        p = r.official(mode, thai_decisions_=dec_t, us_targets=dec_u)
        m = metrics(scale_start(p["equity"], cfg["capital_thb"], r.start), "null")
        res.append({"cagr": m["cagr"], "max_dd": m["max_dd"], "calmar": m["calmar"], "end_value": m["end_value"]})
    return {"runs": res}


def random_stock_null(r: Runner, n_runs: int = 200, seed: int = 11) -> dict:
    """Stock-selection test for the Thai sleeve (300k, V3 only): keep the ACTUAL regime path (timing) but pick 5 RANDOM
    names (any momentum) from the names with enough history instead of the momentum top-5.  Same universe -> same
    survivorship bias, so the gap vs actual isolates what momentum ranking adds."""
    rng = np.random.default_rng(seed)
    cfg = r.cfg
    s = cfg["signals"]
    ends = r.ends
    allr = {d: sg.rank_momentum(r.mkt.thai_adj, d, 10_000, s["mom_days"], -10.0) for d in ends}
    cap = cfg["capital_thb"]
    res = []
    for _ in range(n_runs):
        dec = {}
        for d in ends:
            reg = r._dec_thai[d]["regime"]
            pool = allr[d]
            pick = [pool[i] for i in rng.permutation(len(pool))[: s["top_n"]]] if (reg == "STOCKS" and pool) else []
            dec[d] = {"regime": reg, "names": pick}
        eq, _ = r.thai(cap, decisions=dec)
        m = metrics(scale_start(eq, cap, r.start), "rnd")
        res.append({"cagr": m["cagr"], "max_dd": m["max_dd"], "calmar": m["calmar"], "end_value": m["end_value"]})
    return {"runs": res}


def gold_overlap(r: Runner, mode: str = "P3", *, official=False) -> dict:
    """Months/days when BOTH sleeves hold gold (Thai regime GOLD and US target GLD)."""
    delay = int(r.cfg["backtest"].get("exec_delay_trading_days", 1)) if official else 0
    schedule = r.official_schedule(delay) if delay else {d: d for d in r.ends}
    ends = list(schedule)
    targets = (r._official_dec_us if delay else r._dec_us)[mode]
    thai = pd.Series([r._dec_thai[d]["regime"] for d in schedule.values()], index=ends)
    us = pd.Series([targets[d] for d in schedule.values()], index=ends)
    both = (thai == "GOLD") & (us == "GLD")
    daily = pd.Index(r.days)
    flag = pd.Series(False, index=daily)
    for i, t in enumerate(ends):
        t_next = ends[i + 1] if i + 1 < len(ends) else None
        mask = (daily >= t) & ((daily < t_next) if t_next is not None else True)
        flag.loc[mask] = bool(both.loc[t])
    # episodes of consecutive overlap months
    eps, cur = [], None
    for t, b in both.items():
        if b and cur is None:
            cur = [t, t, 1]
        elif b:
            cur[1], cur[2] = t, cur[2] + 1
        elif cur is not None:
            eps.append(cur)
            cur = None
    if cur:
        eps.append(cur)
    return {"n_months": len(ends), "both_gold_months": int(both.sum()), "both_gold_pct": float(both.mean()),
            "thai_gold_only_months": int(((thai == "GOLD") & (us != "GLD")).sum()),
            "us_gld_only_months": int(((thai != "GOLD") & (us == "GLD")).sum()),
            "any_gold_months": int(((thai == "GOLD") | (us == "GLD")).sum()),
            "overlap_days": int(flag.sum()), "total_days": int(len(flag)),
            "episodes": [{"first_signal": str(a.date()), "last_signal": str(b.date()), "months": n} for a, b, n in eps],
            "us_months": {k: int(v) for k, v in us.value_counts().items()},
            "thai_months": {k: int(v) for k, v in thai.value_counts().items()}}


# ───────────────────────────── CLI: produce all results ─────────────────────────────


def _flat(m: dict, **kw) -> dict:
    return {**kw, "start": m.get("start"), "end": m.get("end"), "cagr": m.get("cagr"), "max_dd": m.get("max_dd"),
            "calmar": m.get("calmar"), "sharpe": m.get("sharpe"), "end_value": m.get("end_value"),
            "worst_year": (m.get("worst_year") or {}).get("year"), "worst_year_ret": (m.get("worst_year") or {}).get("return")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--out", default=str(ROOT / "results"))
    ap.add_argument("--null-runs", type=int, default=200)
    ap.add_argument("--quick", action="store_true", help="skip stress / null runs")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    r = Runner(cfg)
    cap = cfg["capital_thb"]
    rows, summary, equity, transfers_info = [], {}, {}, {}
    for mode in ("P3", "P2"):
        trades: list = []
        p = r.official(mode, trades=trades)          # official = variant A (6-monthly 50/50) when enabled in config
        w = windows(p["equity"], cfg, mode)
        summary[mode] = w
        equity[mode] = scale_start(p["equity"], cap, r.start)
        for win in ("full", "is", "oos"):
            rows.append(_flat(w[win], portfolio=mode, window=win, scenario="base"))
        transfers_info[mode] = {"n": len(p.get("transfers", [])), "fees_thb": float(sum(t["fee_thb"] for t in p.get("transfers", []))),
                                "transfers": p.get("transfers", [])}
        if r.rebalance_cfg()["enabled"]:               # comparison: same signals, sleeves never rebalanced
            p0 = r.official(mode, rebalance_months=0)
            w0 = windows(p0["equity"], cfg, mode)
            summary[f"{mode}_noA"] = w0
            equity[f"{mode}_noA"] = scale_start(p0["equity"], cap, r.start)
            for win in ("full", "is", "oos"):
                rows.append(_flat(w0[win], portfolio=f"{mode}_noA", window=win, scenario="base_without_A"))
            print(mode, "(without A)", "full", f"{w0['full']['cagr']:.4%} {w0['full']['max_dd']:.4%} {w0['full']['calmar']:.4f}")
        pd.DataFrame(trades).to_csv(out / f"trades_{mode}.csv", index=False)
        pd.DataFrame(p["thai_stats"]).to_csv(out / f"thai_sleeve_monthly_{mode}.csv", index=False)
        pd.DataFrame(p["us_stats"]).to_csv(out / f"us_sleeve_monthly_{mode}.csv", index=False)
        print(mode, "full", f"{w['full']['cagr']:.4%} {w['full']['max_dd']:.4%} {w['full']['calmar']:.4f}",
              "| OOS calmar", f"{w['oos']['calmar']:.4f}")
    p1 = r.thai_only()
    equity["P1_V3_only"] = p1
    summary["P1_V3_only"] = windows(r.thai_only(), cfg, "P1")
    for win in ("full", "is", "oos"):
        rows.append(_flat(summary["P1_V3_only"][win], portfolio="P1_V3_only", window=win, scenario="base"))
    bms = benchmarks(r)
    for k, s in bms.items():
        equity[k] = s
        w = windows(s, cfg, k)
        summary[k] = w
        for win in ("full", "is", "oos"):
            if w[win]:
                rows.append(_flat(w[win], portfolio=k, window=win, scenario="benchmark"))

    stress = {}
    if not a.quick:
        # cost stress 1x/2x/3x (all costs incl. gold fee/spread), both portfolios
        for mode in ("P3", "P2"):
            for cm in (1.0, 2.0, 3.0):
                p = r.official(mode, cost_mult=cm)
                w = windows(p["equity"], cfg, mode)
                stress[f"{mode}_cost{cm:g}x"] = w
                for win in ("full", "is", "oos"):
                    rows.append(_flat(w[win], portfolio=mode, window=win, scenario=f"cost_{cm:g}x"))
            # US commission only: Webull TH 0.10%/side with Thai costs unchanged
            p = r.official(mode, us_cost_side=0.0010)
            w = windows(p["equity"], cfg, mode)
            stress[f"{mode}_us_comm_10bp"] = w
            for win in ("full", "is", "oos"):
                rows.append(_flat(w[win], portfolio=mode, window=win, scenario="us_cost_10bp_only"))
            # Compare a longer execution wait without changing the signal or dropping variant A.
            slow = max(3, int(cfg["backtest"].get("exec_delay_trading_days", 1)) + 1)
            p = r.official(mode, delay=slow)
            w = windows(p["equity"], cfg, mode)
            stress[f"{mode}_exec_delay_{slow}d"] = w
            for win in ("full", "is", "oos"):
                rows.append(_flat(w[win], portfolio=mode, window=win, scenario=f"exec_delay_{slow}d"))
            # survivorship proxy: remove 3 well-known winners from the Thai universe
            drop = {"DELTA.BK", "HANA.BK", "KCE.BK"}
            m2 = load_market(cfg, thai_drop=drop)
            r2 = Runner(cfg, mkt=m2)
            p = r2.official(mode)
            w = windows(p["equity"], cfg, mode)
            stress[f"{mode}_drop_DELTA_HANA_KCE"] = w
            for win in ("full", "is", "oos"):
                rows.append(_flat(w[win], portfolio=mode, window=win, scenario="drop_DELTA_HANA_KCE"))
        # shuffled-regime (random timing) null
        nulls = {}
        for mode in ("P3", "P2"):
            res = shuffled_regime_null(r, mode, a.null_runs)["runs"]
            df = pd.DataFrame(res)
            actual = summary[mode]["full"]
            nulls[mode] = {"n_runs": len(df), "null_cagr_mean": float(df.cagr.mean()), "null_cagr_p5": float(df.cagr.quantile(.05)),
                           "null_cagr_p95": float(df.cagr.quantile(.95)), "null_calmar_mean": float(df.calmar.mean()),
                           "null_calmar_p95": float(df.calmar.quantile(.95)), "actual_cagr": actual["cagr"],
                           "actual_calmar": actual["calmar"],
                           "p_value_cagr": float((df.cagr >= actual["cagr"]).mean()),
                           "p_value_calmar": float((df.calmar >= actual["calmar"]).mean())}
            df.to_csv(out / f"random_timing_null_{mode}.csv", index=False)
            print(mode, "null", nulls[mode])
        stress["random_timing_null"] = nulls
        rs = pd.DataFrame(random_stock_null(r, a.null_runs)["runs"])
        act = summary["P1_V3_only"]["full"]
        stress["random_stock_selection_null_thai_sleeve"] = {
            "n_runs": len(rs), "null_cagr_mean": float(rs.cagr.mean()), "null_cagr_p5": float(rs.cagr.quantile(.05)),
            "null_cagr_p95": float(rs.cagr.quantile(.95)), "null_calmar_mean": float(rs.calmar.mean()),
            "actual_cagr": act["cagr"], "actual_calmar": act["calmar"],
            "p_value_cagr": float((rs.cagr >= act["cagr"]).mean()), "p_value_calmar": float((rs.calmar >= act["calmar"]).mean())}
        rs.to_csv(out / "random_stock_selection_null_thai_sleeve.csv", index=False)
        print("stock null", stress["random_stock_selection_null_thai_sleeve"])
    overlap = {m: gold_overlap(r, m, official=True) for m in ("P3", "P2")}

    pd.DataFrame(rows).to_csv(out / "metrics.csv", index=False)
    eqdf = pd.DataFrame(equity)
    eqdf.index.name = "date"
    eqdf.to_csv(out / "equity_curves.csv", float_format="%.4f")
    yearly = {}
    for k in ("P3", "P3_noA", "P2", "P2_noA", "P1_V3_only", "BH_50_50_SET_QQQ_nocost"):
        if k not in summary:
            continue
        yearly[k] = {y["year"]: y["return"] for y in summary[k]["full"]["yearly"]}
    pd.DataFrame(yearly).rename_axis("year").to_csv(out / "yearly_returns.csv", float_format="%.6f")
    payload = {"config": {k: cfg[k] for k in ("mode", "capital_thb", "split", "signals", "thai", "us", "backtest", "variants", "fixes")},
               "data_info": r.mkt.info, "official_rules": r.rebalance_cfg(), "summary": summary, "stress": stress,
               "sleeve_transfers": transfers_info, "gold_overlap": overlap}
    (out / "metrics.json").write_text(json.dumps(payload, indent=1, default=float, ensure_ascii=False), encoding="utf-8")
    (out / "gold_overlap.json").write_text(json.dumps(overlap, indent=1), encoding="utf-8")
    make_chart(equity, out / "chart.png")
    print("wrote", out)
    return 0


def make_chart(equity: dict, path: Path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    fig, ax = plt.subplots(2, 1, figsize=(12, 9), gridspec_kw={"height_ratios": [3, 1.3]}, sharex=True)
    styles = {"P3": ("#1f4eb4", 2.2), "P3_noA": ("#8fa9de", 1.3), "P2": ("#1a9850", 2.0), "P1_V3_only": ("#d95f02", 1.2),
              "BH_50_50_SET_QQQ_nocost": ("#777777", 1.0)}
    for k, (c, lw) in styles.items():
        if k in equity:
            ax[0].plot(equity[k].index, equity[k].values, label=k, color=c, lw=lw)
            dd = equity[k] / equity[k].cummax() - 1
            ax[1].plot(dd.index, dd.values * 100, color=c, lw=lw * 0.7)
    ax[0].set_yscale("log")
    ax[0].yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v/1e6:.1f}M"))
    ax[0].set_title("HitRun P3 (with A: 6m 50/50 rebalance) vs P3_noA vs P2 — 300,000 THB start, 2012-01-04 → 2026-11-30 (log scale)")
    ax[0].axvline(pd.Timestamp("2021-01-04"), color="k", ls=":", lw=1)
    ax[0].text(pd.Timestamp("2021-02-01"), ax[0].get_ylim()[0] * 1.3, "OOS →", fontsize=9)
    ax[0].legend(loc="upper left")
    ax[0].grid(alpha=0.3)
    ax[1].set_ylabel("Drawdown %")
    ax[1].grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())

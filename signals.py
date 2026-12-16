"""Pure signal functions for HitRun P3 / P2.  No I/O, no globals, no look-ahead.

Every function that takes a date `dt` uses ONLY observations with index <= dt.
Series passed in must be sorted ascending, de-duplicated and NaN-free (data.clean_series does this).
"""
from __future__ import annotations

from typing import Iterable, Mapping

import numpy as np
import pandas as pd

# ───────────────────────────── basic helpers ─────────────────────────────


def sma(s: pd.Series, n: int = 200) -> pd.Series:
    """Simple moving average over the last n OBSERVATIONS; NaN until n observations exist.
    Rolling windows are causal (value at t uses t-n+1..t only)."""
    return s.rolling(n, min_periods=n).mean()


def last_on_or_before(s: pd.Series | None, dt) -> float | None:
    """Last non-NaN value with index <= dt, or None."""
    if s is None or len(s) == 0:
        return None
    dt = pd.Timestamp(dt)
    if s.isna().any():  # slow path, never taken for cleaned series
        s = s.dropna()
        if len(s) == 0:
            return None
    pos = s.index.searchsorted(dt, side="right") - 1
    if pos < 0:
        return None
    return float(s.iloc[pos])


def last_date_on_or_before(s: pd.Series | None, dt):
    if s is None or len(s) == 0:
        return None
    pos = s.index.searchsorted(pd.Timestamp(dt), side="right") - 1
    return None if pos < 0 else s.index[pos]


def true_month_ends(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Last trading day (present in `index`) of every calendar month."""
    s = pd.Series(1, index=index)
    return pd.DatetimeIndex(s.groupby(index.to_period("M")).apply(lambda x: x.index[-1]).values)


def momentum(s: pd.Series, dt, lookback: int = 252) -> float | None:
    """Total return over the last `lookback` observations up to dt: P[t]/P[t-lookback]-1.
    None if fewer than lookback+1 observations or a non-positive base price."""
    dt = pd.Timestamp(dt)
    pos = s.index.searchsorted(dt, side="right")
    sub = s.iloc[:pos].dropna()
    if len(sub) < lookback + 1:
        return None
    a, b = float(sub.iloc[-1]), float(sub.iloc[-(lookback + 1)])
    if b <= 0:
        return None
    return a / b - 1


def is_above_sma(px: pd.Series, px_sma: pd.Series, dt) -> bool:
    """True iff last price <= dt is STRICTLY above last SMA value <= dt (False when SMA is not yet defined)."""
    c, m = last_on_or_before(px, dt), last_on_or_before(px_sma, dt)
    return bool(c is not None and m is not None and c > m)


# ───────────────────────────── Thai sleeve ─────────────────────────────


def rank_momentum(panel: Mapping[str, pd.Series] | pd.DataFrame, dt, n: int = 5, lookback: int = 252,
                  min_mom: float = 0.0, max_stale_days: int | None = None) -> list[dict]:
    """Top-n symbols by 12m momentum (adjusted close) among those with mom > min_mom.

    * Symbols with < lookback+1 observations up to dt are skipped (missing / newly listed).
    * Ties are broken by the order of `panel` columns (stable sort) — i.e. universe-file order.
    * `max_stale_days` (live guard, None in the backtest): skip symbols whose last bar is older
      than that many calendar days before dt (suspended / delisted names must not be ranked on old prices).
    """
    dt = pd.Timestamp(dt)
    rows = []
    for col, ser in panel.items():
        pos = ser.index.searchsorted(dt, side="right")
        s = ser.iloc[:pos].dropna()
        if len(s) < lookback + 1:
            continue
        if max_stale_days is not None and (dt - s.index[-1]).days > max_stale_days:
            continue
        px_now, px_then = float(s.iloc[-1]), float(s.iloc[-(lookback + 1)])
        if px_then <= 0 or px_now <= 0:
            continue
        rows.append({"symbol": col, "mom": px_now / px_then - 1, "price": px_now})
    rows.sort(key=lambda x: x["mom"], reverse=True)  # Python sort is stable -> ties keep column order
    rows = [r for r in rows if r["mom"] > min_mom]
    return rows[:n]


def thai_regime(set_px: pd.Series, set_sma: pd.Series, gold_px: pd.Series, gold_sma: pd.Series, dt) -> str:
    """STOCKS if SET > SMA200; else GOLD if THGOLD > SMA200; else CASH."""
    if is_above_sma(set_px, set_sma, dt):
        return "STOCKS"
    if is_above_sma(gold_px, gold_sma, dt):
        return "GOLD"
    return "CASH"


# ───────────────────────────── US sleeve ─────────────────────────────


def us_target(mode: str, risk_px: pd.Series, risk_sma: pd.Series, gld_px: pd.Series, gld_sma: pd.Series,
              dt, park: str, lookback: int = 252) -> str:
    """Return 'RISK' (QQQ/QQQM), 'GLD' or `park` (SGOV / T-bill).

    P2 : RISK if risk > SMA200 else park.
    P3 : candidates = {RISK, GLD} each requiring price > SMA200 AND 12m momentum > 0;
         pick the higher 12m momentum; no candidate -> park.
         Exact tie -> RISK (tuples sorted descending, 'RISK' > 'GLD').
    """
    mode = mode.upper()
    if mode == "P2":
        return "RISK" if is_above_sma(risk_px, risk_sma, dt) else park
    if mode != "P3":
        raise ValueError(mode)
    cands = []
    for label, px, sm in (("RISK", risk_px, risk_sma), ("GLD", gld_px, gld_sma)):
        if not is_above_sma(px, sm, dt):
            continue
        m = momentum(px, dt, lookback)
        if m is not None and m > 0:
            cands.append((m, label))
    if not cands:
        return park
    cands.sort(reverse=True)
    return cands[0][1]


def target_weights(mode: str, thai_reg: str, thai_names: list[dict], us_tgt: str, w_thai: float = 0.5,
                   w_us: float = 0.5, top_n: int = 5) -> dict[str, float]:
    """Nominal portfolio weights (sleeve weight x holding weight). Gold shows up under 'THGOLD' and 'GLD'."""
    w: dict[str, float] = {}
    if thai_reg == "STOCKS" and thai_names:
        each = w_thai / top_n
        for r in thai_names[:top_n]:
            w[r["symbol"]] = w.get(r["symbol"], 0.0) + each
        w["THAI_CASH"] = w_thai - each * len(thai_names[:top_n])
    elif thai_reg == "GOLD":
        w["THGOLD"] = w_thai
    else:
        w["THAI_CASH"] = w_thai
    w[us_tgt] = w.get(us_tgt, 0.0) + w_us
    return {k: v for k, v in w.items() if v > 1e-12}


# ───────────────────────────── FX / T-bill helpers ─────────────────────────────


def clean_fx_spikes(series: pd.Series, thr: float = 0.025) -> tuple[pd.Series, list]:
    """Drop one-day |return| >= thr moves that reverse sign the next day (bad Yahoo ticks), then ffill."""
    comp = series.dropna().sort_index().copy()
    r = comp.pct_change()
    drop = []
    idx = r.dropna().index
    for i, dt in enumerate(idx):
        rt = r.loc[dt]
        if abs(rt) < thr or i + 1 >= len(idx):
            continue
        r2 = r.loc[idx[i + 1]]
        if pd.notna(r2) and np.sign(rt) != np.sign(r2) and r2 != 0:
            drop.append(dt)
    cleaned = comp.copy()
    if drop:
        cleaned.loc[drop] = np.nan
        cleaned = cleaned.ffill()
    return cleaned, drop


def tbill_tr_index(irx: pd.Series) -> pd.Series:
    """Cumulative total-return index from ^IRX (13-week T-bill yield, percent), actual/360."""
    y = irx.dropna().astype(float).sort_index() / 100.0
    if y.empty:
        return y.rename("TBILL")
    y = y[~y.index.duplicated(keep="last")]
    days = y.index.to_series().diff().dt.days.fillna(1).clip(lower=1, upper=14)
    prev = y.shift(1)
    prev.iloc[0] = y.iloc[0]
    growth = 1.0 + prev * days / 360.0
    idx = growth.cumprod()
    idx.iloc[0] = 1.0
    idx.name = "TBILL"
    return idx


def to_thb(px: pd.Series, fx: pd.Series) -> pd.Series:
    idx = px.index.union(fx.index).sort_values()
    out = (px.reindex(idx).ffill() * fx.reindex(idx).ffill()).dropna()
    out.name = px.name
    return out


# ───────────────────────────── 50/50 sleeve rebalance (variant A, official default) ─────────────────────────────


def is_rebalance_month(month: int, every_n: int = 6, phase: int = 0) -> bool:
    """True when a month-end decision date is a sleeve-rebalance date: month % N == phase % N (N=6 -> Jun & Dec).
    every_n == 0 disables the rebalance (independent sleeves)."""
    return bool(every_n) and int(month) % int(every_n) == int(phase) % int(every_n)


def plan_rebalance(thai_value: float, us_value: float, transfer_cost: float = 0.004) -> dict:
    """Bring the two sleeves back to 50/50 of their total.  Same arithmetic as backtest.run_joint:
    the richer sleeve sends |T-U|/2 (the moved amount); the transfer cost is taken from the moved amount, so the
    receiving sleeve gets moved*(1-cost).  direction: 'THAI->US' | 'US->THAI' | 'NONE'."""
    t, u = float(thai_value), float(us_value)
    diff = (t - u) / 2.0
    if abs(diff) <= 1.0:
        return {"direction": "NONE", "amount_thb": 0.0, "fee_thb": 0.0, "thai_before": t, "us_before": u,
                "thai_after": t, "us_after": u}
    moved = abs(diff)
    fee = moved * transfer_cost
    if diff > 0:
        direction, t_after, u_after = "THAI->US", t - moved, u + moved - fee
    else:
        direction, t_after, u_after = "US->THAI", t + moved - fee, u - moved
    return {"direction": direction, "amount_thb": moved, "fee_thb": fee, "thai_before": t, "us_before": u,
            "thai_after": t_after, "us_after": u_after}

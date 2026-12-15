"""Data layer: load price caches, build the Market object, validate, and (optionally) refresh from the web.

Sources
  * Thai stocks (adjclose + raw close), USD/THB, QQQ, GLD (signal), GLDM (traded gold ETF, optional), SGOV, ^IRX : Yahoo Finance
  * SET index : WSJ historical-prices CSV (seed, 2008-12-30 ->) + Yahoo ^SET.BK (Yahoo returns ~1 bar/day only)
                (fallback for refresh: CNBC .SETI)
  * THGOLD   : Thai Gold Traders Association (goldtraders.or.th) gold-bar 96.5% SELL price, daily last announcement
CLI
  python data.py validate [--cache data/cache|--snapshot]   # integrity / stale checks
  python data.py refresh                                      # update data/cache from the web (never touches the snapshot)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

import signals as sg
from config import ROOT, load_config, load_universe, resolve


def safe_name(sym: str) -> str:
    """File stem for a symbol; Windows-safe (no reserved names like COM7, no ^ or =)."""
    return re.sub(r"[^A-Za-z0-9]", "_", sym)


def path_for(data_dir: Path, sym: str) -> Path:
    return Path(data_dir) / f"{safe_name(sym)}.csv"


_RAW_CACHE: dict[str, pd.DataFrame] = {}


def read_ohlc(path: Path) -> pd.DataFrame:
    key = f"{path}:{path.stat().st_mtime_ns if path.exists() else 0}"
    if key in _RAW_CACHE:
        return _RAW_CACHE[key]
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_csv(path, parse_dates=["date"])
    df.columns = [c.lower().replace(" ", "") for c in df.columns]
    if "adjclose" not in df.columns and "close" in df.columns:
        df["adjclose"] = df["close"]
    df = df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
    _RAW_CACHE[key] = df
    return df


def clean_series(df: pd.DataFrame, field_: str, end=None) -> pd.Series:
    if df is None or not len(df) or field_ not in df.columns:
        return pd.Series(dtype=float)
    s = df.set_index("date")[field_].astype(float).sort_index()
    s = s[~s.index.duplicated(keep="last")].dropna()
    if end is not None:
        s = s[s.index <= pd.Timestamp(end)]
    return s


def load_series(data_dir: Path, sym: str, field_: str = "adjclose", end=None) -> pd.Series:
    s = clean_series(read_ohlc(path_for(data_dir, sym)), field_, end)
    s.name = sym
    return s


def load_set_index(data_dir: Path, end=None) -> pd.Series:
    """SET = WSJ seed (close) then Yahoo ^SET.BK (close); Yahoo wins on overlapping dates."""
    parts = []
    seed = load_series(data_dir, "SET_SEED", "close", end)
    if len(seed):
        parts.append(seed)
    y = load_series(data_dir, "^SET.BK", "close", end)
    if len(y):
        parts.append(y)
    if not parts:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([]), name="SET")
    s = pd.concat(parts)
    s = s[~s.index.duplicated(keep="last")].dropna().sort_index()
    s.name = "SET"
    return s


# ───────────────────────────── Market ─────────────────────────────


@dataclass
class Market:
    cal: pd.DatetimeIndex
    ends: pd.DatetimeIndex            # Thai (SET) true month-ends within [start-1M, end]
    set_px: pd.Series
    set_sma: pd.Series
    gold: pd.Series
    gold_sma: pd.Series
    thai_adj: dict                    # sym -> adjclose series (dividend-adjusted; used for signals & marks)
    thai_raw: dict                    # sym -> raw close series (used for lot sizing)
    fx_usd: pd.Series                 # cleaned USDTHB
    risk_usd: pd.Series               # QQQ adjclose (signal + traded)
    risk_close: pd.Series
    risk_sma: pd.Series
    gld_usd: pd.Series
    gld_close: pd.Series
    gld_sma: pd.Series
    sgov_usd: pd.Series
    sgov_close: pd.Series
    tbill: pd.Series
    risk_thb: pd.Series
    gld_thb: pd.Series
    sgov_thb: pd.Series
    tbill_thb: pd.Series
    risk_symbol: str = "QQQ"
    gldm_close: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))   # traded gold ETF raw close (may be empty)
    gold_trade_symbol: str = "GLDM"
    info: dict = field(default_factory=dict)


def load_market(cfg: dict, data_dir: Path | str | None = None, end=None, thai_drop=None,
                risk_symbol: str | None = None, extra_calendar: tuple = ()) -> Market:
    """Build a Market from a data directory. `end` truncates EVERY raw series before any computation
    (used by the no-look-ahead test and by as-of runs)."""
    data_dir = Path(data_dir) if data_dir else resolve(cfg["backtest"]["snapshot_dir"])
    sma_n = cfg["signals"]["sma_days"]
    risk_symbol = risk_symbol or cfg["us"]["risk_symbol_backtest"]
    start = pd.Timestamp(cfg["backtest"]["start"])
    end_ts = pd.Timestamp(end if end is not None else cfg["backtest"]["end"])

    fx_raw = load_series(data_dir, cfg["us"]["fx_symbol"], "adjclose", end_ts)
    fx_usd, dropped = sg.clean_fx_spikes(fx_raw, cfg["backtest"]["fx_spike_threshold"])
    fx_usd.name = "USDTHB_clean"

    set_px = load_set_index(data_dir, end_ts)
    gold = load_series(data_dir, cfg["thai"]["gold_symbol"], "close", end_ts)
    uni = [s for s in load_universe(cfg) if s not in (thai_drop or set())]
    thai_adj, thai_raw = {}, {}
    for s in uni:
        a = load_series(data_dir, s, "adjclose", end_ts)
        if len(a):
            thai_adj[s] = a
            thai_raw[s] = load_series(data_dir, s, "close", end_ts)

    rk_usd = load_series(data_dir, risk_symbol, "adjclose", end_ts)
    rk_close = load_series(data_dir, risk_symbol, "close", end_ts)
    gld_usd = load_series(data_dir, cfg["us"]["gold_symbol"], "adjclose", end_ts)
    gld_close = load_series(data_dir, cfg["us"]["gold_symbol"], "close", end_ts)
    gtrade = cfg["us"].get("gold_trade_symbol") or cfg["us"]["gold_symbol"]
    gldm_close = load_series(data_dir, gtrade, "close", end_ts)      # empty if missing; an order then requires a verified quote
    sgov_usd = load_series(data_dir, cfg["us"]["park_symbol"], "adjclose", end_ts)
    sgov_close = load_series(data_dir, cfg["us"]["park_symbol"], "close", end_ts)
    irx = load_series(data_dir, cfg["us"]["tbill_symbol"], "close", end_ts)
    tbill = sg.tbill_tr_index(irx)

    cal_set = set_px.index
    union = cal_set.union(rk_usd.index).union(gld_usd.index)
    for sym in extra_calendar:
        union = union.union(load_series(data_dir, sym, "adjclose", end_ts).index)
    cal = union[(union >= start) & (union <= end_ts)].sort_values()
    ends = sg.true_month_ends(cal_set)
    ends = ends[(ends >= (start - pd.offsets.MonthEnd(1))) & (ends <= end_ts)]
    return Market(
        cal=cal, ends=ends,
        set_px=set_px, set_sma=sg.sma(set_px, sma_n).dropna(),
        gold=gold, gold_sma=sg.sma(gold, sma_n).dropna(),
        thai_adj=thai_adj, thai_raw=thai_raw, fx_usd=fx_usd,
        risk_usd=rk_usd, risk_close=rk_close, risk_sma=sg.sma(rk_usd, sma_n).dropna(),
        gld_usd=gld_usd, gld_close=gld_close, gld_sma=sg.sma(gld_usd, sma_n).dropna(),
        sgov_usd=sgov_usd, sgov_close=sgov_close, tbill=tbill,
        risk_thb=sg.to_thb(rk_usd, fx_usd), gld_thb=sg.to_thb(gld_usd, fx_usd),
        sgov_thb=sg.to_thb(sgov_usd, fx_usd), tbill_thb=sg.to_thb(tbill, fx_usd),
        risk_symbol=risk_symbol, gldm_close=gldm_close, gold_trade_symbol=gtrade,
        info={"data_dir": str(data_dir), "fx_spikes_dropped": len(dropped), "n_thai_symbols": len(thai_adj),
              "universe_size": len(uni), "end": str(end_ts.date())},
    )


# ───────────────────────────── validation ─────────────────────────────


def validate_dir(cfg: dict, data_dir: Path | str, asof=None, max_stale_days: int = 5, *, check_stale=True) -> list[dict]:
    """Integrity + staleness checks on a data directory. Returns list of {level, symbol, kind, detail}."""
    data_dir = Path(data_dir)
    out: list[dict] = []

    def add(level, sym, kind, detail):
        out.append({"level": level, "symbol": sym, "kind": kind, "detail": detail})

    core = list(dict.fromkeys([cfg["thai"]["gold_symbol"], cfg["us"]["fx_symbol"], cfg["us"]["risk_symbol_backtest"],
                               cfg["us"]["risk_symbol_live"], cfg["us"]["gold_symbol"], cfg["us"]["park_symbol"],
                               cfg["us"]["tbill_symbol"], "SET_SEED", cfg["thai"]["market_symbol"]]))
    # GLDM is optional for signals, but the live order planner requires its quote if held or selected.
    optional = [x for x in (cfg["us"].get("gold_trade_symbol"),) if x and x not in core]
    uni = load_universe(cfg)
    last_dates = {}
    for sym in core + optional + uni:
        p = path_for(data_dir, sym)
        if not p.exists():
            add("error" if sym in core else "warn", sym, "missing_file", str(p.name))
            continue
        df = read_ohlc(p)
        if not len(df):
            add("error", sym, "empty", "")
            continue
        last_dates[sym] = df["date"].max()
        if df["date"].duplicated().any():
            add("warn", sym, "duplicate_dates", "")
        if sym == cfg["us"]["tbill_symbol"]:   # a yield series: zero/negative/jumpy values are legitimate
            continue
        rel = df[df["date"] >= pd.Timestamp("2011-01-01")]   # only data that can influence 2012+ signals is an ERROR
        old_part = df[df["date"] < pd.Timestamp("2011-01-01")]
        for c in ("close", "adjclose"):
            if c in df.columns:
                bad = rel[c].isna().sum()
                if bad:
                    add("warn", sym, f"nan_{c}", f"{bad} NaN rows")
                nonpos = (rel[c] <= 0).sum()
                if nonpos:
                    add("error", sym, f"nonpositive_{c}", f"{nonpos} rows <= 0 since 2011")
                nonpos_old = (old_part[c] <= 0).sum()
                if nonpos_old:
                    add("info", sym, f"nonpositive_{c}_pre2011", f"{nonpos_old} rows <= 0 before 2011 (adjclose of very old dividends; unused)")
        s = clean_series(df, "adjclose" if "adjclose" in df.columns else "close")
        s = s[s.index >= pd.Timestamp("2011-01-01")]
        r = s.pct_change().dropna()
        big = r[r.abs() > 0.35]
        for dt, v in big.items():
            # a >35% 1-day move is suspicious (unadjusted split / corporate action) – report, don't fail
            add("warn", sym, "jump_gt_35pct", f"{dt.date()} {v:+.1%}")
        gaps = s.index.to_series().diff().dt.days
        gg = gaps[gaps > 14]
        if len(gg) and sym in core:
            add("warn", sym, "gap_gt_14d", f"{len(gg)} gaps, last {gg.index[-1].date()}")
    if check_stale and last_dates:
        ref = pd.Timestamp(asof) if asof is not None else max(last_dates.values())
        historical_only = {"SET_SEED", cfg["us"]["tbill_symbol"]}
        if cfg["us"]["risk_symbol_backtest"] != cfg["us"]["risk_symbol_live"]:
            historical_only.add(cfg["us"]["risk_symbol_backtest"])
        for sym, d in last_dates.items():
            if sym in historical_only:
                continue
            lag = (ref - d).days
            if lag > max_stale_days:
                add("error" if sym in core else "warn", sym, "stale",
                    f"last bar {d.date()} is {lag} days before {ref.date()}")
    # THGOLD sanity: ratio vs. synthetic gold price (GLD*FX) should be stable; flag outliers
    try:
        g = load_series(data_dir, cfg["thai"]["gold_symbol"], "close")
        if len(g) > 300 and (g.pct_change().abs() > 0.08).any():
            n8 = int((g.pct_change().abs() > 0.08).sum())
            add("warn", cfg["thai"]["gold_symbol"], "big_daily_moves", f"{n8} days with |move|>8%")
    except Exception as e:  # pragma: no cover
        add("warn", "THGOLD", "check_failed", str(e))
    return out


def hash_dir(data_dir: Path | str) -> dict:
    data_dir = Path(data_dir)
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(data_dir.glob("*.csv"))}


# ───────────────────────────── refresh (network) ─────────────────────────────

GTA_URL = "https://www.goldtraders.or.th/api/GoldPricesDaily/pricechanges?StartDate={s}&EndDate={e}"
WSJ_SET_URL = ("https://www.wsj.com/market-data/quotes/index/TH/XBKK/SET/historical-prices/download"
               "?num_rows=20000&range_days=20000&startDate=01/01/1975&endDate={end}")
CNBC_SET_URL = "https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=.SETI"
_HTTP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"


def _merge_write(path: Path, new: pd.DataFrame, keep_old_on_overlap: bool, tol: float = 0.01,
                 replace_recent_days: int = 0, *, preserve_uncovered: bool = False) -> dict:
    """Merge `new` (indexed by date, cols open/high/low/close[/adjclose/volume]) into the CSV at `path`.
    keep_old_on_overlap=True  -> existing rows are kept, only dates after the last cached date are appended
                                (or after last-replace_recent_days if that is set)
    False                     -> full replacement by `new` (used when a full Yahoo history was pulled)
    Returns a report incl. number of overlapping rows whose raw close differs by more than tol."""
    old = read_ohlc(path) if path.exists() else pd.DataFrame()
    new = new.copy()
    new.index = pd.to_datetime(new.index).tz_localize(None).normalize()
    new.index.name = "date"
    new = new.reset_index()
    rep = {"rows_old": len(old), "rows_new": len(new), "overlap_mismatch": 0}
    if len(old):
        m = old.merge(new[["date", "close"]], on="date", suffixes=("_o", "_n"))
        m = m[m["date"] >= pd.Timestamp("2011-01-01")]   # pre-2011 raw closes are irrelevant (SMA/momentum warm-up only)
        if len(m):
            bad = m[(m["close_o"] / m["close_n"] - 1).abs() > tol]
            rep["overlap_mismatch"] = int(len(bad))
            rep["mismatch_dates"] = [str(d.date()) for d in bad["date"].tail(3)]
    if keep_old_on_overlap and len(old):
        cutoff = old["date"].max() - pd.Timedelta(days=replace_recent_days) if replace_recent_days else old["date"].max()
        keep = old[old["date"] <= cutoff]
        add = new[new["date"] > cutoff]
        if preserve_uncovered:
            keep = old[~old["date"].isin(add["date"])]
        merged = pd.concat([keep, add], ignore_index=True)
    else:
        merged = new
    merged = merged.sort_values("date").drop_duplicates("date", keep="last")
    merged.to_csv(path, index=False)
    _RAW_CACHE.clear()
    rep["rows_final"] = len(merged)
    rep["last"] = str(merged["date"].max().date())
    return rep


def _basis_steps(old: pd.DataFrame, new: pd.DataFrame, field_: str, tol: float = 0.005, recent_rows: int = 5) -> dict:
    """Compare old vs new on overlapping dates (>= 2011) for one field.  Returns
    {"kind": identical|rebase|mixed, "factor": median old/new ratio, "steps": [dates where the ratio jumps]}."""
    if field_ not in old.columns or field_ not in new.columns:
        return {"kind": "n/a"}
    m = old[["date", field_]].merge(new[["date", field_]], on="date", suffixes=("_o", "_n"))
    m = m[(m["date"] >= pd.Timestamp("2011-01-01"))].dropna()
    m = m[(m[f"{field_}_o"] > 0) & (m[f"{field_}_n"] > 0)].sort_values("date")
    if not len(m):
        return {"kind": "no-overlap"}
    # the last few cached bars may have been partial/intraday and are legitimately revised -> ignore them here
    recent = m["date"].iloc[-recent_rows:] if len(m) > recent_rows else m["date"]
    n_recent = int((np.abs(m[f"{field_}_o"] / m[f"{field_}_n"] - 1)[m["date"].isin(recent)] > tol).sum())
    m = m[~m["date"].isin(recent)] if len(m) > recent_rows else m.iloc[:0]
    if not len(m):
        return {"kind": "identical", "factor": 1.0, "n_steps": 0, "steps": [], "recent_revised": n_recent}
    r = (m[f"{field_}_o"] / m[f"{field_}_n"]).to_numpy()
    jumps = np.abs(r[1:] / r[:-1] - 1) > tol
    steps = [str(d.date()) for d in m["date"].iloc[1:][jumps]]
    fac = float(r[-1])   # factor on the most recent (settled) overlap rows
    if not steps:
        kind = "identical" if abs(fac - 1) <= tol else "rebase"
    else:
        kind = "mixed"
    return {"kind": kind, "factor": round(fac, 6), "n_steps": len(steps), "steps": steps[:5], "recent_revised": n_recent}


def _sanity_new(new: pd.DataFrame, tol: float = 0.005, adjusting: bool = True) -> list[str]:
    """Internal consistency of a freshly pulled FULL Yahoo history.  The dividend adjustment factor adjclose/close
    must lie in (0, 1+tol] and be non-decreasing in time (each ex-dividend only scales OLDER prices down)."""
    probs = []
    d = new.dropna(subset=["close"])
    d = d[d["date"] >= pd.Timestamp("2011-01-01")]
    if not len(d):
        return ["no rows since 2011"]
    if not adjusting:      # FX / rate / index series: no dividend adjustment, values may be 0 (e.g. ^IRX)
        return probs
    if (d["close"] <= 0).any():
        probs.append(f"{int((d['close'] <= 0).sum())} non-positive closes")
    if "adjclose" in d.columns and d["adjclose"].notna().any():
        f = (d["adjclose"] / d["close"]).to_numpy()
        f = f[np.isfinite(f)]
        if len(f) and (f.max() > 1 + tol or f.min() <= 0):
            probs.append(f"adjclose/close factor out of range [{f.min():.4f}, {f.max():.4f}]")
        back = np.minimum.accumulate(f[::-1])[::-1]   # factor must never be above any later factor
        bad = int((f > back * (1 + tol)).sum())
        if bad:
            probs.append(f"adjustment factor decreases over time on {bad} rows (corrupt / mixed-basis history)")
    return probs


def _replace_full(path: Path, new: pd.DataFrame, min_coverage: float = 0.95, tol: float = 0.005,
                  adjusting: bool = True) -> dict:
    """Bug-fix 2: replace the cached file by a FULL, single-basis Yahoo history (never splice old + new rows,
    which mixed two dividend/split adjustment bases).  Rejects (keeps the old file, returns {"error": ...}) when the new
    history is truncated or internally inconsistent; reports how the old file differed (identical / rebase = a
    dividend or split re-based the history / mixed = old cache was spliced from two bases and is now repaired)."""
    old = read_ohlc(path) if path.exists() else pd.DataFrame()
    new = new.copy()
    new.index = pd.to_datetime(new.index).tz_localize(None).normalize()
    new.index.name = "date"
    new = new.reset_index().sort_values("date").drop_duplicates("date", keep="last")
    rep = {"rows_old": len(old), "rows_new": len(new), "mode": "full-replace"}
    problems = _sanity_new(new, tol, adjusting)
    if len(old):
        o = old[old["date"] >= pd.Timestamp("2011-01-01")]
        n_cov = new[(new["date"] >= pd.Timestamp("2011-01-01")) & (new["date"] <= old["date"].max())]
        if len(o) and len(n_cov) < min_coverage * len(o):
            problems.append(f"truncated history: {len(n_cov)} rows vs {len(o)} cached (2011..{old['date'].max().date()})")
        if len(o) and new["date"].min() > max(o["date"].min(), pd.Timestamp("2011-01-01")) + pd.Timedelta(days=10):
            problems.append(f"history starts {new['date'].min().date()} > cached {o['date'].min().date()}")
        if adjusting:
            rep["close_vs_old"] = _basis_steps(old, new, "close", tol)
            rep["adjclose_vs_old"] = _basis_steps(old, new, "adjclose", tol)
        else:
            rep["close_vs_old"] = {"kind": "revisions", **{k: v for k, v in _basis_steps(old, new, "close", tol).items()
                                                            if k in ("n_steps", "steps")}}
            rep["adjclose_vs_old"] = {}
        rep["overlap_mismatch"] = int(rep["close_vs_old"].get("n_steps", 0) + rep["adjclose_vs_old"].get("n_steps", 0)) if adjusting else 0
    if problems:
        rej = path.with_name(path.name + ".rejected")
        new.to_csv(rej, index=False)
        rep["error"] = "REJECTED (old file kept): " + "; ".join(problems) + f"  -> new data saved to {rej.name}"
        return rep
    new.to_csv(path, index=False)
    _RAW_CACHE.clear()
    rep["rows_final"] = len(new)
    rep["last"] = str(new["date"].max().date())
    return rep


def _basis_note(rep: dict) -> str:
    bits = []
    for f in ("close", "adjclose"):
        b = rep.get(f"{f}_vs_old") or {}
        if b.get("kind") == "rebase":
            bits.append(f"{f} re-based x{1 / b['factor']:.4f} (dividend/split) – whole history replaced")
        elif b.get("kind") == "mixed":
            bits.append(f"old {f} was mixed-basis ({b['n_steps']} steps e.g. {b['steps'][:2]}) – repaired by full replace")
    return ("  [" + "; ".join(bits) + "]") if bits else ""


def _http_get(url: str, timeout: int = 45) -> bytes:
    import socket
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": _HTTP_UA})
    # timeout applies to connect AND stall; setdefault helps on some Windows builds
    old = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    finally:
        socket.setdefaulttimeout(old)


def _run_with_timeout(fn, timeout: float, label: str):
    """Run fn() in a worker thread; raise TimeoutError on stall (Windows-safe, unlike signal.alarm)."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=timeout)
        except FuturesTimeout as e:
            raise TimeoutError(f"{label} timed out after {timeout:.0f}s") from e


def _normalize_yf_df(d: pd.DataFrame) -> pd.DataFrame:
    """Flatten yfinance MultiIndex columns, rename to open/high/low/close/adjclose/volume, naive dates."""
    if d is None or not len(d):
        return pd.DataFrame()
    if isinstance(d.columns, pd.MultiIndex):
        # prefer the price-field level (Adj Close / Close / ...) over the ticker level
        lvl0 = [str(x) for x in d.columns.get_level_values(0)]
        if any(x in ("Open", "Close", "Adj Close", "High", "Low", "Volume") for x in lvl0):
            d.columns = d.columns.get_level_values(0)
        else:
            d.columns = d.columns.get_level_values(-1)
    rename = {"Open": "open", "High": "high", "Low": "low", "Close": "close",
              "Adj Close": "adjclose", "AdjClose": "adjclose", "Volume": "volume",
              "open": "open", "high": "high", "low": "low", "close": "close",
              "adjclose": "adjclose", "adj close": "adjclose", "volume": "volume"}
    d = d.rename(columns={c: rename.get(str(c), str(c).lower().replace(" ", "")) for c in d.columns})
    keep = [c for c in ("open", "high", "low", "close", "adjclose", "volume") if c in d.columns]
    d = d[keep].copy()
    d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
    d.index.name = "date"
    if "close" in d.columns:
        d = d.dropna(subset=["close"])
    if "adjclose" not in d.columns and "close" in d.columns:
        d["adjclose"] = d["close"]
    return d


def _yf_quiet():
    """Silence yfinance crumb/cookie / Pandas4 chatter — we print our own status line."""
    import contextlib, io, logging, warnings

    for n in ("yfinance", "peewee", "urllib3", "curl_cffi"):
        logging.getLogger(n).setLevel(logging.CRITICAL)
        logging.getLogger(n).propagate = False

    @contextlib.contextmanager
    def cm():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                yield
    return cm()



def fetch_yahoo_chart(sym: str, start: str | None = None, range_: str = "max") -> pd.DataFrame:
    """Daily OHLCV from Yahoo's public chart API (query1, then query2).

    This does *not* use the cookie/crumb flow that yfinance needs. On the Windows PC,
    yfinance 1.8 failed every ticker with 'Cookie/crumb fetch failed (SSLError) / possibly
    delisted', while this endpoint returned 200 for ADVANC.BK, QQQ, ^IRX, THB=X, etc.
    `^SET.BK` still only yields ~1 bar here — use fetch_set_index() for SET history.
    """
    import datetime as _dt
    import urllib.parse

    # NOTE: range=max silently returns MONTHLY bars even with interval=1d -> always use period1/period2.
    p1 = int(pd.Timestamp(start or "1985-01-01").timestamp())
    p2 = int(pd.Timestamp.now('UTC').timestamp()) + 86400
    q = f"period1={p1}&period2={p2}&interval=1d&events=div%2Csplit"
    quoted = urllib.parse.quote(sym, safe="^=")
    last_err = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{quoted}?{q}"
        try:
            raw = json.loads(_http_get(url, timeout=30))
            results = (raw.get("chart") or {}).get("result") or []
            if not results:
                err = ((raw.get("chart") or {}).get("error") or {}).get("description") or "empty chart.result"
                raise RuntimeError(err)
            res = results[0]
            ts = res.get("timestamp") or []
            quote = (res.get("indicators") or {}).get("quote") or [{}]
            q0 = quote[0] if quote else {}
            adj = ((res.get("indicators") or {}).get("adjclose") or [{}])
            adjc = (adj[0] or {}).get("adjclose") if adj else None
            if not ts or not q0:
                raise RuntimeError("chart payload missing timestamp/quote")
            idx = pd.to_datetime(ts, unit="s").tz_localize("UTC").tz_convert(None).normalize()
            df = pd.DataFrame({
                "open": q0.get("open"), "high": q0.get("high"), "low": q0.get("low"),
                "close": q0.get("close"), "volume": q0.get("volume") or 0,
            }, index=idx)
            if adjc is not None:
                df["adjclose"] = adjc
            else:
                df["adjclose"] = df["close"]
            df.index.name = "date"
            df = df.dropna(subset=["close"])
            if not len(df):
                raise RuntimeError("all close values were null")
            return df.astype(float)
        except Exception as e:  # noqa
            last_err = e
            continue
    raise RuntimeError(f"Yahoo chart API failed for {sym}: {last_err}")


def _yf_download(sym: str, start: str | None = None, tries: int = 4, pause: float = 1.5) -> pd.DataFrame:
    """Download one Yahoo symbol with retries / backoff.

    Why this exists: a tight loop of `yf.download(period='max')` for 70 tickers is what produced
    'yfinance returned no data / possibly delisted' for almost every symbol on the Windows PC
    (Yahoo crumb/rate-limit). V3 uses Ticker.history + 3 retries; we do the same, then fall back
    to yf.download. `^SET.BK` genuinely returns ~1 bar/day from Yahoo — callers must not treat a
    1-row frame as a hard failure when a cache/seed already holds the history.
    """
    import time
    import yfinance as yf  # imported lazily so tests/backtest need no network libs

    last: Exception | None = None
    # 1) public chart API (no crumb) — this is what actually works on the Windows PC
    for k in range(max(tries, 2)):
        try:
            df = fetch_yahoo_chart(sym, start=start, range_="max" if not start else "1mo")
            if len(df):
                return df
        except Exception as e:  # noqa
            last = e
            time.sleep(pause * (k + 1))
    # 2) yfinance fallback (may fail with 'Cookie/crumb fetch failed (SSLError)')
    for k in range(2):
        try:
            def _pull():
                with _yf_quiet():
                    ticker = yf.Ticker(sym)
                    if start:
                        raw = ticker.history(start=start, auto_adjust=False, raise_errors=False)
                    else:
                        raw = ticker.history(period="max", auto_adjust=False, raise_errors=False)
                    out = _normalize_yf_df(raw)
                    if not len(out):
                        kw = dict(auto_adjust=False, progress=False, threads=False, timeout=30)
                        raw2 = yf.download(sym, start=start, **kw) if start else yf.download(sym, period="max", **kw)
                        out = _normalize_yf_df(raw2)
                    return out
            df = _run_with_timeout(_pull, 40, f"yfinance {sym}")
            if len(df):
                return df
            raise RuntimeError(f"yfinance returned no data for {sym}")
        except Exception as e:  # noqa
            last = e
            time.sleep(pause * (k + 1))
    raise RuntimeError(f"{sym}: {type(last).__name__}: {last}")


def _yf_batch(symbols: list[str], start: str | None = None) -> dict[str, pd.DataFrame]:
    """One multi-ticker Yahoo call (small groups, no worker threads). Returns only symbols
    that actually came back with rows. Failures go to the per-ticker retry path.
    A 70-ticker threads=True batch is what hung the first Windows refresh."""
    import yfinance as yf

    if not symbols:
        return {}

    def _pull():
        with _yf_quiet():
            kw = dict(auto_adjust=False, progress=False, threads=False, timeout=30, group_by="ticker")
            return yf.download(symbols, start=start, **kw) if start else yf.download(symbols, period="1mo", **kw)

    raw = _run_with_timeout(_pull, 50, f"Yahoo batch of {len(symbols)}")
    out: dict[str, pd.DataFrame] = {}
    if raw is None or not len(raw):
        return out
    if len(symbols) == 1:
        d = _normalize_yf_df(raw)
        if len(d):
            out[symbols[0]] = d
        return out
    # group_by=ticker -> top level is the ticker (usually)
    if isinstance(raw.columns, pd.MultiIndex):
        level0 = set(str(x) for x in raw.columns.get_level_values(0))
        use_lvl = 0 if any(s in level0 for s in symbols) else 1
        for sym in symbols:
            try:
                sub = raw.xs(sym, axis=1, level=use_lvl)
            except Exception:
                continue
            d = _normalize_yf_df(sub)
            if len(d):
                out[sym] = d
    return out


def fetch_wsj_set() -> pd.DataFrame:
    """SET daily from the public WSJ historical-prices CSV (from 2008-12-30). Yahoo ^SET.BK typically returns 1 bar."""
    import io

    url = WSJ_SET_URL.format(end=pd.Timestamp.today().strftime("%m/%d/%Y"))
    txt = _http_get(url, timeout=60).decode("utf-8", "replace")
    df = pd.read_csv(io.StringIO(txt), skipinitialspace=True)
    df.columns = [c.strip().lower() for c in df.columns]
    if "date" not in df.columns:
        raise ValueError(f"WSJ CSV missing date column: {list(df.columns)}")
    # WSJ uses mm/dd/yy or mm/dd/yyyy depending on the export
    raw_dates = df.pop("date")
    idx = pd.to_datetime(raw_dates, format="%m/%d/%y", errors="coerce")
    if idx.isna().any():
        idx = idx.fillna(pd.to_datetime(raw_dates, format="%m/%d/%Y", errors="coerce"))
    if idx.isna().any():
        idx = pd.to_datetime(raw_dates, errors="coerce")
    df.index = idx
    df = df[df.index.notna()]
    df.index.name = "date"
    for c in ("open", "high", "low", "close"):
        if c not in df.columns:
            raise ValueError(f"WSJ CSV missing {c}")
    df = df[["open", "high", "low", "close"]].astype(float).sort_index()
    df["volume"] = 0.0
    df["adjclose"] = df["close"]
    if len(df) < 250:
        raise ValueError(f"WSJ returned only {len(df)} bars")
    return df


def fetch_cnbc_set() -> pd.DataFrame:
    """SET daily, roughly the last 1–2 years, from CNBC (.SETI). Fallback when WSJ is blocked."""
    bars = json.loads(_http_get(CNBC_SET_URL, timeout=60))["barData"]["priceBars"]
    df = pd.DataFrame(bars)
    df.index = pd.to_datetime(df["tradeTime"].str[:8], format="%Y%m%d")
    df.index.name = "date"
    df = df[["open", "high", "low", "close"]].astype(float).sort_index()
    df["volume"] = 0.0
    df["adjclose"] = df["close"]
    if len(df) < 200:
        raise ValueError(f"CNBC returned only {len(df)} bars")
    return df


def fetch_set_index() -> tuple[pd.DataFrame, str]:
    """Try WSJ (full history), then CNBC (~2y), then Yahoo ^SET.BK (often 1 bar — still useful to append today)."""
    errs = []
    for name, fn in (("WSJ", fetch_wsj_set), ("CNBC", fetch_cnbc_set)):
        try:
            return fn(), name
        except Exception as e:  # noqa
            errs.append(f"{name}: {type(e).__name__}: {e}")
    try:
        start = (pd.Timestamp.today() - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
        d = _yf_download("^SET.BK", start=start, tries=4)
        if not len(d):
            raise RuntimeError("empty")
        return d, "Yahoo ^SET.BK (typically 1 bar/day — appended onto the cached history)"
    except Exception as e:  # noqa
        errs.append(f"Yahoo: {type(e).__name__}: {e}")
    raise RuntimeError("SET index: all sources failed — " + " | ".join(errs))


def fetch_gta_gold(start_year: int) -> pd.DataFrame:
    rows = []
    for y in range(start_year, pd.Timestamp.today().year + 1):
        j = json.loads(_http_get(GTA_URL.format(s=f"{y}-01-01", e=f"{y}-12-31"), timeout=120))
        if isinstance(j, list):
            rows += j
    if not rows:
        raise RuntimeError("goldtraders.or.th returned no rows")
    d = pd.DataFrame(rows)
    d = d[(d["bL_SellPrice"] > 0) & (d["bL_BuyPrice"] > 0)]
    d["t"] = pd.to_datetime(d["asTime"])
    d = d.sort_values(["t", "seq"])
    d["date"] = d["t"].dt.normalize()
    g = d.groupby("date").agg(open=("bL_SellPrice", "first"), high=("bL_SellPrice", "max"),
                              low=("bL_SellPrice", "min"), close=("bL_SellPrice", "last"))
    g["volume"] = 0.0
    return g.astype(float)


def _cache_last(cache_dir: Path, sym: str):
    p = path_for(cache_dir, sym)
    if not p.exists():
        return None
    df = read_ohlc(p)
    return df["date"].max() if len(df) else None


def _closed_equity_rows(df: pd.DataFrame, zone: str, close_hour: int, now=None) -> pd.DataFrame:
    """Yahoo may publish a dated daily bar while the session is still open."""
    now = pd.Timestamp.now(tz=zone) if now is None else pd.Timestamp(now).tz_convert(zone)
    today = now.tz_localize(None).normalize()
    dates = pd.to_datetime(df.index).tz_localize(None).normalize()
    return df[(dates < today) | ((dates == today) & (now.hour >= close_hour))]


def refresh(cfg: dict, cache_dir: Path | str, only: list[str] | None = None, full: bool = False) -> dict:
    """Update the live cache. NEVER touches the frozen snapshot.

    Yahoo tickers: FULL history every time (chart API range=max), validated by _replace_full (bug-fix 2).
    `full` is kept for CLI compatibility (always full now).
    SET uses WSJ, then CNBC, then Yahoo (Yahoo alone is not a history source).
    THGOLD uses the Gold Traders Association API.
    """
    import time

    cache_dir = Path(cache_dir)
    snapshot = resolve(cfg["backtest"]["snapshot_dir"]).resolve()
    if cache_dir.resolve() == snapshot or snapshot in cache_dir.resolve().parents:
        raise ValueError("Cannot refresh the frozen snapshot; use the live cache.")
    cache_dir.mkdir(parents=True, exist_ok=True)
    if not any(cache_dir.glob("*.csv")):
        snap = resolve(cfg["backtest"]["snapshot_dir"])
        for p in snap.glob("*.csv"):
            shutil.copy(p, cache_dir / p.name)
        print(f"seeded cache from {snap}", flush=True)
    report: dict = {}

    # ── SET first (WSJ/CNBC/Yahoo) so a Yahoo-only failure does not block the index ──
    if not only or "^SET.BK" in only or cfg["thai"]["market_symbol"] in (only or []):
        print("fetching SET index (WSJ, then CNBC, then Yahoo ^SET.BK) ...", flush=True)
        try:
            # Seed a missing file; a short recent-only SET overlay is normal.
            set_path = path_for(cache_dir, "^SET.BK")
            cur = read_ohlc(set_path) if set_path.exists() else pd.DataFrame()
            snap_set = path_for(resolve(cfg["backtest"]["snapshot_dir"]), "^SET.BK")
            if not len(cur) and snap_set.exists():
                shutil.copy(snap_set, set_path)
                _RAW_CACHE.clear()
                print(f"  restored ^SET.BK from snapshot ({len(read_ohlc(set_path))} rows)", flush=True)
            d, src = fetch_set_index()
            d = _closed_equity_rows(d, "Asia/Bangkok", 17)
            if d.empty:
                raise ValueError("SET source returned no completed daily bars")
            # union merge: new source wins on overlap, older cached/seed dates are kept
            # (a 60-day cutoff previously shrank a 1-bar Yahoo cache + CNBC down to 39 rows)
            rep = _merge_write(set_path, d, keep_old_on_overlap=True, replace_recent_days=20_000, preserve_uncovered=True)
            rep["source"] = src
            report["^SET.BK"] = rep
            print(f"OK   ^SET.BK    last {rep['last']}  via {src}  rows {rep['rows_final']}", flush=True)
        except Exception as e:  # noqa
            report["^SET.BK"] = {"error": str(e)}
            print(f"FAIL ^SET.BK    {type(e).__name__}: {e}", flush=True)

    # ── THGOLD (association), independent of Yahoo ──
    if not only or "THGOLD" in only:
        print("fetching THGOLD from Gold Traders Association ...", flush=True)
        try:
            cur = read_ohlc(path_for(cache_dir, "THGOLD"))
            start_year = max(2006, int(cur["date"].max().year)) if len(cur) else 2006
            g = fetch_gta_gold(start_year)
            # GTA is the source of truth: rewrite the most recent 60 days (older rows may be GC=F×USDTHB stand-ins)
            rep = _merge_write(path_for(cache_dir, "THGOLD"), g, keep_old_on_overlap=True, replace_recent_days=60,
                               preserve_uncovered=True)
            rep["source"] = "GTA"
            report["THGOLD"] = rep
            print(f"OK   THGOLD     last {rep['last']}  via Gold Traders Association  rows {rep['rows_final']}", flush=True)
        except Exception as e:  # noqa
            report["THGOLD"] = {"error": str(e)}
            print(f"FAIL THGOLD     {type(e).__name__}: {e}  (live_signal will flag a stale gold series)", flush=True)

    optional_syms = {x for x in (cfg["us"].get("gold_trade_symbol"),) if x}      # GLDM: failure = warning only
    yahoo_syms = list(dict.fromkeys(load_universe(cfg) + [cfg["us"]["fx_symbol"], cfg["us"]["risk_symbol_backtest"],
                                                          cfg["us"]["risk_symbol_live"], cfg["us"]["gold_symbol"],
                                                          cfg["us"].get("gold_trade_symbol") or cfg["us"]["gold_symbol"],
                                                          cfg["us"]["park_symbol"], cfg["us"]["tbill_symbol"]]))
    if only:
        yahoo_syms = [s for s in yahoo_syms if s in only]

    # Bug-fix 2 (Dec-2026 review): ALWAYS pull the FULL history per ticker and replace the file after validation.
    # The old incremental splice (keep cached rows, append last 14 days) mixed two adjustment bases whenever a
    # dividend or split happened between refreshes -> corrupt 12-month momentum.  No batch path any more.
    print(f"refresh: {len(yahoo_syms)} Yahoo symbols  (full history each, validated)", flush=True)
    for i, sym in enumerate(yahoo_syms):
        print(f"  [{i+1}/{len(yahoo_syms)}] {sym} ...", flush=True)
        try:
            d = _yf_download(sym, start=None, tries=4)
            if not sym.endswith("=X"):
                d = _closed_equity_rows(d, "Asia/Bangkok", 17) if sym.endswith(".BK") else _closed_equity_rows(d, "America/New_York", 16)
            rep = _replace_full(path_for(cache_dir, sym), d, adjusting=not (sym.startswith("^") or sym.endswith("=X")))
            rep["source"] = "Yahoo full"
            report[sym] = rep
            if "error" in rep:
                if sym in optional_syms:
                    rep["optional"] = True
                print(f"FAIL {sym:10s} {rep['error']}" + ("  (optional - live_signal falls back with a warning)" if sym in optional_syms else ""), flush=True)
            else:
                print(f"OK   {sym:10s} last {rep['last']} rows {rep['rows_final']}{_basis_note(rep)}", flush=True)
        except Exception as e:  # noqa
            report[sym] = {"error": str(e)}
            if sym in optional_syms:
                report[sym]["optional"] = True
            print(f"FAIL {sym:10s} {type(e).__name__}: {e}", flush=True)
        if (i + 1) % 10 == 0:
            time.sleep(1.0)
        else:
            time.sleep(0.25)
    return report


def _print_refresh_summary(report: dict) -> int:
    """Print a clear end-of-run summary. Return process exit code (1 if anything failed)."""
    ok = [(k, v) for k, v in report.items() if "error" not in v]
    fails = [(k, v) for k, v in report.items() if "error" in v and not v.get("optional")]
    opt_fails = [(k, v) for k, v in report.items() if "error" in v and v.get("optional")]
    print()
    print("=" * 64)
    print(f"refresh done: {len(ok)} ok, {len(fails)} failed  (of {len(report)} series)")
    if ok:
        # highlight the series the live signal actually needs
        core = ("^SET.BK", "THGOLD", "QQQ", "GLD", "GLDM", "SGOV", "THB=X", "^IRX")
        bits = []
        for s in core:
            if s in report and "error" not in report[s]:
                bits.append(f"{s} {report[s].get('last', '?')}")
        if bits:
            print("  core last bars: " + " · ".join(bits))
    for k, v in opt_fails:
        print(f"  WARNING (optional, not fatal): {k} not refreshed: {v.get('error')} -> live_signal will size the gold order from a USD amount")
    if fails:
        print("  FAILED:")
        for k, v in fails:
            print(f"    - {k}: {v.get('error')}")
        print("  hint: re-run  python data.py refresh   (retries; REJECTED files keep the previous cache, see *.csv.rejected).")
        print("        For SET, Yahoo only ever returns ~1 bar; the WSJ/CNBC fallback should fill history.")
    print("=" * 64)
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["validate", "refresh", "hash"])
    ap.add_argument("--dir", default=None, help="data dir (default: live cache for refresh/validate)")
    ap.add_argument("--snapshot", action="store_true", help="use the frozen snapshot dir")
    ap.add_argument("--asof", default=None)
    ap.add_argument("--config", default=None)
    ap.add_argument("--full", action="store_true", help="re-pull full Yahoo history instead of incremental")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    d = resolve(cfg["backtest"]["snapshot_dir"]) if a.snapshot else (Path(a.dir) if a.dir else resolve(cfg["live"]["cache_dir"]))
    if a.cmd == "refresh":
        if a.snapshot or d.resolve() == resolve(cfg["backtest"]["snapshot_dir"]).resolve():
            ap.error("refresh requires the live cache, not the frozen snapshot")
        full = "--full" in (argv or [])
        # argparse below may not have --full if we only patched the body; honour it from the parser when present
        full = bool(getattr(a, "full", full))
        rep = refresh(cfg, d, full=full)
        return _print_refresh_summary(rep)
    if a.cmd == "hash":
        print(json.dumps(hash_dir(d), indent=1))
        return 0
    asof = a.asof
    if asof is None and d.resolve() != resolve(cfg["backtest"]["snapshot_dir"]).resolve():
        asof = pd.Timestamp.now(tz="Asia/Bangkok").tz_localize(None).normalize()
    issues = validate_dir(cfg, d, asof, cfg["live"]["max_stale_days"])
    errs = [i for i in issues if i["level"] == "error"]
    for i in issues:
        print(f"[{i['level'].upper():5s}] {i['symbol']:10s} {i['kind']:18s} {i['detail']}")
    print(f"\n{len(errs)} errors, {len(issues) - len(errs)} warnings  ({d})")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())

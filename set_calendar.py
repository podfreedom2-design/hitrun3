"""SET (Stock Exchange of Thailand) trading calendar from the maintained holiday list in set_holidays.yaml.

Used by live_signal.py to decide whether the latest SET bar is the OFFICIAL last trading day of the month
(replaces the old pd.offsets.BDay check, which ignored SET holidays: e.g. 30-Dec-2025 and 30-Dec-2026 are the
last trading days because 31-Dec is closed)."""
from __future__ import annotations

import datetime as _dt
import warnings
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yaml

HOLIDAY_FILE = Path(__file__).resolve().parent / "set_holidays.yaml"


@lru_cache(maxsize=4)
def load_holidays(path: str | None = None) -> dict[int, frozenset]:
    raw = yaml.safe_load(Path(path or HOLIDAY_FILE).read_text(encoding="utf-8")) or {}
    out = {}
    for y, days in raw.items():
        out[int(y)] = frozenset(pd.Timestamp(d).normalize() for d in (days or []))
    return out


def covered_years(path: str | None = None) -> set[int]:
    return set(load_holidays(path))


def is_trading_day(dt, path: str | None = None) -> bool:
    dt = pd.Timestamp(dt).normalize()
    if dt.weekday() >= 5:
        return False
    hol = load_holidays(path)
    if dt.year not in hol:
        warnings.warn(f"SET holiday list has no year {dt.year} (set_holidays.yaml) – weekdays-only fallback")
        return True
    return dt not in hol[dt.year]


def next_trading_day(dt, path: str | None = None) -> pd.Timestamp:
    d = pd.Timestamp(dt).normalize() + pd.Timedelta(days=1)
    for _ in range(40):
        if is_trading_day(d, path):
            return d
        d += pd.Timedelta(days=1)
    raise RuntimeError("no SET trading day within 40 days")


def last_trading_day_of_month(year: int, month: int, path: str | None = None) -> pd.Timestamp:
    d = pd.Timestamp(year=year, month=month, day=1) + pd.offsets.MonthEnd(0)
    for _ in range(31):
        if is_trading_day(d, path):
            return d
        d -= pd.Timedelta(days=1)
    raise RuntimeError("no trading day in month")


def is_month_end_trading_day(dt, path: str | None = None) -> bool:
    """True if dt is a SET trading day and the next SET trading day is in another month."""
    dt = pd.Timestamp(dt).normalize()
    return is_trading_day(dt, path) and next_trading_day(dt, path).month != dt.month


def coverage_warning(asof, path: str | None = None) -> str | None:
    asof = pd.Timestamp(asof)
    years = covered_years(path)
    need = {asof.year} | ({asof.year + 1} if asof.month == 12 else set())
    miss = sorted(need - years)
    return (f"SET holiday list missing year(s) {miss} – update set_holidays.yaml "
            f"(month-end detection falls back to weekdays only)") if miss else None

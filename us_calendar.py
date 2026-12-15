"""US equity session dates (New York date labels; early closes are trading days)."""
import pandas as pd
from pandas.tseries.holiday import (
    AbstractHolidayCalendar, GoodFriday, Holiday, USLaborDay, USMartinLutherKingJr,
    USMemorialDay, USPresidentsDay, USThanksgivingDay, nearest_workday, sunday_to_monday,
)


class _NYSE(AbstractHolidayCalendar):
    rules = [
        Holiday("New Year's Day", month=1, day=1, observance=sunday_to_monday),
        USMartinLutherKingJr, USPresidentsDay, GoodFriday, USMemorialDay,
        Holiday("Juneteenth", month=6, day=19, start_date="2022-01-01", observance=nearest_workday),
        Holiday("Independence Day", month=7, day=4, observance=nearest_workday),
        USLaborDay, USThanksgivingDay,
        Holiday("Christmas Day", month=12, day=25, observance=nearest_workday),
        Holiday("Hurricane Sandy (1)", year=2012, month=10, day=29),
        Holiday("Hurricane Sandy (2)", year=2012, month=10, day=30),
        Holiday("George H. W. Bush mourning", year=2018, month=12, day=5),
        Holiday("Jimmy Carter mourning", year=2025, month=1, day=9),
    ]


_HOLIDAYS = _NYSE()


def is_session(day) -> bool:
    day = pd.Timestamp(day).normalize()
    return day.weekday() < 5 and day not in _HOLIDAYS.holidays(day, day)


def prior_session(day) -> pd.Timestamp:
    """Last scheduled US close strictly before the Thai decision's date label."""
    day = pd.Timestamp(day).normalize() - pd.Timedelta(days=1)
    while not is_session(day):
        day -= pd.Timedelta(days=1)
    return day


def is_early_close(day) -> bool:
    """13:00 ET early closes: day after Thanksgiving, Dec 24 and Jul 3 (when each is a session; Jul 3 only if Jul 4 is a weekday)."""
    day = pd.Timestamp(day).normalize()
    if not is_session(day):
        return False
    if day.month == 12 and day.day == 24:
        return True
    if day.month == 7 and day.day == 3 and pd.Timestamp(day.year, 7, 4).weekday() < 5:
        return True
    prev = day - pd.Timedelta(days=1)
    return day.weekday() == 4 and prev.month == 11 and prev.weekday() == 3 and 22 <= prev.day <= 28  # day after Thanksgiving


def session_bounds_bangkok(day, early_close: bool | None = None) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(open, close) of the regular session labelled `day` (New York date) as naive Bangkok clock times; DST-aware.

    EST: 21:30 -> 04:00 next day;  EDT: 20:30 -> 03:00 next day;  early close ends 3 h sooner."""
    day = pd.Timestamp(day).normalize()
    early = is_early_close(day) if early_close is None else early_close
    ny = "America/New_York"
    o = pd.Timestamp(day.year, day.month, day.day, 9, 30, tz=ny)
    c = pd.Timestamp(day.year, day.month, day.day, 13 if early else 16, 0, tz=ny)
    bkk = lambda t: t.tz_convert("Asia/Bangkok").tz_localize(None)
    return bkk(o), bkk(c)

"""NYSE trading calendar helpers: holidays, early-close half-days, and trading-day navigation."""

from __future__ import annotations

from datetime import date, timedelta


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th occurrence (1-indexed) of weekday (0=Mon..6=Sun) in month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of weekday (0=Mon..6=Sun) in month."""
    if month == 12:
        last = date(year, 12, 31)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _observed_holiday(d: date) -> date:
    """Apply standard NYSE observed-holiday shift (Sat->Fri, Sun->Mon)."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def nyse_holidays(year: int) -> set[date]:
    """Return standard NYSE full-day market holidays for a given year."""
    holidays = {
        _observed_holiday(date(year, 1, 1)),              # New Year's Day
        _nth_weekday_of_month(year, 1, 0, 3),             # MLK Jr. Day
        _nth_weekday_of_month(year, 2, 0, 3),             # Washington's Birthday / Presidents' Day
        _easter_sunday(year) - timedelta(days=2),         # Good Friday
        _last_weekday_of_month(year, 5, 0),               # Memorial Day
        _observed_holiday(date(year, 6, 19)),             # Juneteenth
        _observed_holiday(date(year, 7, 4)),              # Independence Day
        _nth_weekday_of_month(year, 9, 0, 1),             # Labor Day
        _nth_weekday_of_month(year, 11, 3, 4),            # Thanksgiving
        _observed_holiday(date(year, 12, 25)),            # Christmas Day
    }
    next_ny = date(year + 1, 1, 1)
    if next_ny.weekday() == 5:
        holidays.add(date(year, 12, 31))
    return holidays


def nyse_half_days(year: int) -> set[date]:
    """Return standard NYSE 1:00 PM ET early-close half-days for a given year."""
    holidays = nyse_holidays(year)
    half_days: set[date] = set()

    # Day before Independence Day (July 3), if weekday and not already observed July 4 holiday
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 5 and jul3 not in holidays:
        half_days.add(jul3)

    # Day after Thanksgiving (Black Friday)
    thanksgiving = _nth_weekday_of_month(year, 11, 3, 4)
    black_friday = thanksgiving + timedelta(days=1)
    if black_friday.weekday() < 5 and black_friday not in holidays:
        half_days.add(black_friday)

    # Christmas Eve (December 24), if weekday and not already observed Dec 25 holiday
    dec24 = date(year, 12, 24)
    if dec24.weekday() < 5 and dec24 not in holidays:
        half_days.add(dec24)

    return half_days


def is_holiday(d: date) -> bool:
    """Return True if `d` is a standard NYSE full-day market holiday."""
    return d in nyse_holidays(d.year)


def is_half_day(d: date) -> bool:
    """Return True if `d` is a standard NYSE 1:00 PM ET early-close half-day."""
    return d in nyse_half_days(d.year)


def market_session_type(d: date) -> str:
    """Classify a calendar date as regular, half-day, holiday, or weekend."""
    if d.weekday() >= 5:
        return "closed_weekend"
    if is_holiday(d):
        return "closed_holiday"
    if is_half_day(d):
        return "half_day_1300_et"
    return "regular_1600_et"


def is_trading_day(d: date) -> bool:
    """Return True if `d` is a weekday and not a standard NYSE holiday."""
    if d.weekday() >= 5:
        return False
    return not is_holiday(d)


def next_trading_day(d: date) -> date:
    """Return the first NYSE trading day strictly after `d`."""
    cur = d + timedelta(days=1)
    while not is_trading_day(cur):
        cur += timedelta(days=1)
    return cur


def previous_trading_day(d: date) -> date:
    """Return the latest NYSE trading day strictly before `d`."""
    cur = d - timedelta(days=1)
    while not is_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


def latest_trading_day_on_or_before(d: date) -> date:
    """Return `d` if it is a trading day, else the most recent prior trading day."""
    cur = d
    while not is_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


def recent_trading_days(as_of: date, count: int) -> list[date]:
    """Return `count` consecutive NYSE trading days ending on or before `as_of` (ascending)."""
    if count <= 0:
        return []
    cur = latest_trading_day_on_or_before(as_of)
    days = [cur]
    while len(days) < count:
        cur = previous_trading_day(cur)
        days.append(cur)
    days.reverse()
    return days

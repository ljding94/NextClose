"""NYSE trading calendar helpers for computing trading dates without external deps."""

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
        _nth_weekday_of_month(year, 2, 0, 3),             # Washington's Birthday
        _easter_sunday(year) - timedelta(days=2),         # Good Friday
        _last_weekday_of_month(year, 5, 0),               # Memorial Day
        _observed_holiday(date(year, 6, 19)),             # Juneteenth
        _observed_holiday(date(year, 7, 4)),              # Independence Day
        _nth_weekday_of_month(year, 9, 0, 1),             # Labor Day
        _nth_weekday_of_month(year, 11, 3, 4),            # Thanksgiving
        _observed_holiday(date(year, 12, 25)),            # Christmas Day
    }
    # If Jan 1 of next year is Saturday, observed holiday falls on Dec 31 of `year`.
    next_ny = date(year + 1, 1, 1)
    if next_ny.weekday() == 5:
        holidays.add(date(year, 12, 31))
    return holidays


def is_trading_day(d: date) -> bool:
    """Return True if `d` is a weekday and not a standard NYSE holiday."""
    if d.weekday() >= 5:
        return False
    return d not in nyse_holidays(d.year)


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

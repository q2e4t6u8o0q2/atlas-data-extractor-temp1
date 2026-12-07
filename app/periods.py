"""Calendar ranges and explicit market-session conventions. Never equate a month to 30 days.

Returns use the last available observation on/before the boundary. Technical indicators
and annualized volatility use observed trading sessions (252/year is a convention).
"""
import calendar
import re
from datetime import date, timedelta

SESSIONS = {"1W": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252}
RANGES = ("1D", "1W", "1M", "3M", "6M", "YTD", "1Y", "2Y", "5Y", "10Y", "All")


def shift_months(value, months):
    d = date.fromisoformat(str(value)[:10])
    year, month = divmod(d.year * 12 + d.month - 1 + months, 12)
    month += 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1])).isoformat()


def range_start(last, period):
    d = date.fromisoformat(str(last)[:10])
    p = str(period or "All").upper()
    p = {"5D": "1W", "QUARTERLY": "3M", "ANNUAL": "1Y", "ANNUALLY": "1Y"}.get(p, p)
    if p == "ALL":
        return None
    if p == "YTD":
        return f"{d.year}-01-01"
    m = re.fullmatch(r"([1-9]\d*)([DWMY])", p)
    if not m:
        raise ValueError(f"Unsupported period: {period}")
    n, unit = int(m[1]), m[2]
    if unit in ("M", "Y"):
        return shift_months(d, -n * (12 if unit == "Y" else 1))
    return (d - timedelta(days=n * (7 if unit == "W" else 1))).isoformat()


def period_return(rows, period):
    if not rows:
        return None
    end, last = rows[-1]
    # YTD measures from the prior year's final close, rather than skipping its first day.
    boundary = range_start(end, period)
    if str(period).upper() == "YTD":
        boundary = (date.fromisoformat(boundary) - timedelta(days=1)).isoformat()
    base = next((v for d, v in reversed(rows) if d <= boundary), None) if boundary else rows[0][1]
    return (last / base - 1) * 100 if base else None


def period_bucket(value, interval):
    d = date.fromisoformat(str(value)[:10])
    if interval == "1W":
        return (d - timedelta(days=d.weekday())).isoformat()
    if interval == "1M":
        return f"{d.year}-{d.month:02d}"
    if interval == "3M":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    if interval == "1Y":
        return str(d.year)
    return d.isoformat()

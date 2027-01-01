"""Expiry week for monthly stock options: the date, and the words about it.

Pure: no network, no files, no logging. The only inputs are a date and the
NSE holiday table in ``utils/market_hours.py``.

- **The expiry.** Monthly stock options expire on the last Tuesday of the
  month (the rule since September 2025). When that Tuesday is a holiday the
  expiry is the previous trading day: January 2027's last Tuesday is 26 Jan,
  Republic Day, so that month expires on Mon 25 Jan. Checked against NSE's
  live option chain on 2027-01-01 (25 Jan, 23 Feb and 30 Mar 2027).
- **"Expected".** A year the holiday table does not cover cannot be adjusted
  for holidays, so its date is only the last Tuesday and is called
  "expected", never stated as fact.
- **Expiry week** is ``PHYSICAL_SETTLEMENT_DAYS`` calendar days or fewer to
  that expiry (7), counting the expiry day itself. Stock options are settled
  by delivery of shares, which is why the last week gets a reminder.

This is a calendar rule, not the option chain. The Trade Plan tab reads the
real expiries from NSE; the scan results and the Telegram alert have no chain
and use this.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from analysis.position_size import PHYSICAL_SETTLEMENT_DAYS
from utils.market_hours import (
    has_holidays_for_year,
    is_trading_day,
    last_tuesday_of_month,
)

# The reminder that goes with the expiry date, the same wording as the note
# under the options size.
PHYSICAL_SETTLEMENT_REMINDER = (
    "Stock options are physically settled: an in-the-money option held to "
    "expiry means taking or giving delivery of the whole lot.")


def monthly_expiry(year: int, month: int) -> tuple[dt.date, bool]:
    """The monthly stock-option expiry of a month, and whether it is only expected.

    Returns ``(date, expected)``. The date is the last Tuesday, moved back to
    the previous trading day when the Tuesday is an NSE holiday. *expected*
    is True when the holiday table has nothing for that year, so a holiday
    on the Tuesday could not have been seen.
    """
    day = last_tuesday_of_month(year, month)
    if not has_holidays_for_year(year):
        return day, True
    # Bounded: a run of holidays before an expiry is never a week long.
    for _ in range(7):
        if is_trading_day(day):
            break
        day -= dt.timedelta(days=1)
    return day, False


def next_monthly_expiry(today: dt.date) -> tuple[dt.date, bool]:
    """The first monthly expiry on or after *today*: ``(date, expected)``."""
    expiry, expected = monthly_expiry(today.year, today.month)
    if expiry < today:
        following = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        expiry, expected = monthly_expiry(following.year, following.month)
    return expiry, expected


def expiry_week(today: dt.date) -> dict[str, Any]:
    """Where *today* stands against the next monthly expiry.

    ``in_expiry_week`` is True from seven calendar days before the expiry up
    to and including the expiry day: 7 days away is inside, 8 is not.
    """
    expiry, expected = next_monthly_expiry(today)
    days = (expiry - today).days
    return {
        "expiry": expiry,
        "days": days,
        "expected": expected,
        "in_expiry_week": 0 <= days <= PHYSICAL_SETTLEMENT_DAYS,
    }


def _days_text(days: int) -> str:
    if days == 0:
        return "today"
    return f"{days} day{'' if days == 1 else 's'} away"


def expiry_week_text(info: dict[str, Any] | None) -> str:
    """One sentence with the expiry date, or "" outside expiry week.

    "Expiry week: monthly stock options expire on Mon 25 Jan 2027 (3 days
    away)." With no holiday list for the year the date is "expected" and
    the sentence says why.
    """
    if not info or not info.get("in_expiry_week"):
        return ""
    expiry = info["expiry"]
    day = expiry.strftime("%a %d %b %Y")
    when = _days_text(info["days"])
    if info.get("expected"):
        return (f"Expiry week: monthly stock options are expected to expire "
                f"on {day} ({when}). The date is not confirmed: there is no "
                f"NSE holiday list for {expiry.year} yet.")
    return f"Expiry week: monthly stock options expire on {day} ({when})."


def expiry_week_notice(info: dict[str, Any] | None) -> str:
    """The expiry sentence plus the physical settlement reminder, or ""."""
    text = expiry_week_text(info)
    return f"{text} {PHYSICAL_SETTLEMENT_REMINDER}" if text else ""

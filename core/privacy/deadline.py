"""The legal deadline of a personal data request (GDPR, article 12(3))."""

from __future__ import annotations

import calendar
from datetime import datetime


def one_month_after(moment: datetime) -> datetime:
    """Same day of the next month, or its last day (31 January -> 28 February)."""
    year, month = (moment.year + 1, 1) if moment.month == 12 else (moment.year, moment.month + 1)
    return moment.replace(year=year, month=month,
                          day=min(moment.day, calendar.monthrange(year, month)[1]))

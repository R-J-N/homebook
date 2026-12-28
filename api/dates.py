"""Date and time helpers. Everything is Asia/Kolkata."""
from datetime import date, datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

KOLKATA = ZoneInfo("Asia/Kolkata")

TIME_PERIODS = {
    "morning": time(8, 0),
    "afternoon": time(14, 0),
    "evening": time(18, 0),
}


def today_kolkata() -> date:
    return datetime.now(KOLKATA).date()


def now_kolkata() -> datetime:
    return datetime.now(KOLKATA)


def parse_iso_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def period_to_time(period: Optional[str]) -> time:
    """No time given means morning, 08:00."""
    if not period:
        return TIME_PERIODS["morning"]
    return TIME_PERIODS.get(period, TIME_PERIODS["morning"])


def combine_kolkata(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=KOLKATA)


def format_full_date(d: date) -> str:
    """'Thursday, 7 January' -- always read the full date back."""
    return f"{d.strftime('%A')}, {d.day} {d.strftime('%B')}"


def format_spoken_time(t: time) -> str:
    hour = t.hour % 12 or 12
    suffix = "am" if t.hour < 12 else "pm"
    if t.minute:
        return f"{hour}:{t.minute:02d}{suffix}"
    return f"{hour}{suffix}"

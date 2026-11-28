from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

import pandas as pd

STEP = timedelta(minutes=15)
STEP_HOURS = STEP.total_seconds() / 3600
LOCAL_TZ = ZoneInfo("Europe/Berlin")


def kw_to_kwh(power_kw: float) -> float:
    return power_kw * STEP_HOURS


def require_utc(ts: datetime) -> datetime:
    # A zero offset alone isn't enough: Europe/London has one all winter.
    if ts.tzinfo is None or ts.utcoffset() != timedelta(0) or ts.tzname() != "UTC":
        raise ValueError(f"expected a tz-aware UTC datetime, got {ts!r}")
    return ts.astimezone(UTC)


def is_aligned(ts: datetime) -> bool:
    return ts.second == 0 and ts.microsecond == 0 and ts.minute % 15 == 0


@dataclass(frozen=True, slots=True)
class TimeGrid:
    """Half-open [start_utc, end_utc) on the 15-min grid.

    Each timestamp labels the interval it starts.
    """

    start_utc: datetime
    end_utc: datetime

    def __post_init__(self) -> None:
        require_utc(self.start_utc)
        require_utc(self.end_utc)
        if not (is_aligned(self.start_utc) and is_aligned(self.end_utc)):
            raise ValueError("TimeGrid bounds must sit on the 15-min grid")
        if self.end_utc <= self.start_utc:
            raise ValueError("TimeGrid must be non-empty")

    @classmethod
    def for_local_day(cls, day: date, tz: tzinfo = LOCAL_TZ) -> "TimeGrid":
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        nxt = day + timedelta(days=1)
        end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
        return cls(start.astimezone(UTC), end.astimezone(UTC))

    @property
    def n_steps(self) -> int:
        return int((self.end_utc - self.start_utc) / STEP)

    def index(self) -> pd.DatetimeIndex:
        return pd.date_range(self.start_utc, self.end_utc, freq=STEP, inclusive="left")

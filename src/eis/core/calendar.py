"""Calendar features for 15-min or hourly intervals, in the local time of where the load was.

Lives in core because the forecasters (trained on Spanish and German homes) and the simulator
(conditioning occupant load on day type) both need them, and neither may import the other.
Every feature belongs to the interval's local start time: on DST days ``minute_of_day`` jumps
or repeats, and a local day has 92 or 100 quarter-hours.
"""

from dataclasses import dataclass
from datetime import date
from enum import IntEnum
from zoneinfo import ZoneInfo

import holidays
import numpy as np
import pandas as pd

from eis.core.config import SiteConfig
from eis.core.time import LOCAL_TZ

MINUTE_OF_DAY = "minute_of_day"
DAY_OF_WEEK = "day_of_week"
DAY_OF_YEAR = "day_of_year"
MONTH = "month"
IS_HOLIDAY = "is_holiday"
DAY_TYPE = "day_type"
CALENDAR_COLUMNS = (MINUTE_OF_DAY, DAY_OF_WEEK, DAY_OF_YEAR, MONTH, IS_HOLIDAY, DAY_TYPE)

SATURDAY, SUNDAY = 5, 6
# Christmas Eve and New Year's Eve aren't public holidays, but load looks like a Saturday's.
# This follows the German standard load profiles (BDEW SLP), which treat them as Saturdays.
EVE_DAYS = ((12, 24), (12, 31))


class DayType(IntEnum):
    WORKDAY = 0
    SATURDAY = 1
    SUNDAY_OR_HOLIDAY = 2


@dataclass(frozen=True, slots=True)
class CalendarRegion:
    """Where a load series was metered: its time zone and public-holiday rules."""

    tz: ZoneInfo
    country: str
    subdivision: str

    def __post_init__(self) -> None:
        known = holidays.country_holidays(self.country).subdivisions
        if self.subdivision not in known:
            raise ValueError(f"{self.subdivision!r} is not a subdivision of {self.country}")

    @classmethod
    def for_site(cls, site: SiteConfig) -> "CalendarRegion":
        return cls(LOCAL_TZ, "DE", site.bundesland)


# WPuQ homes are near Hamelin, Lower Saxony (D-018).
WPUQ_REGION = CalendarRegion(ZoneInfo("Europe/Berlin"), "DE", "NI")


def public_holidays(region: CalendarRegion, first: date, last: date) -> set[date]:
    """Public holidays in [first, last], both inclusive."""
    rules = holidays.country_holidays(
        region.country, subdiv=region.subdivision, years=range(first.year, last.year + 1)
    )
    return {d for d in rules if first <= d <= last}


def calendar_features(ts_utc: pd.DatetimeIndex, region: CalendarRegion) -> pd.DataFrame:
    """One row per interval start in ``ts_utc``, indexed by it."""
    if ts_utc.tz is None or str(ts_utc.tz) != "UTC":
        raise ValueError(f"timestamps must be tz-aware UTC, got {ts_utc.tz}")
    local = ts_utc.tz_convert(region.tz)
    days = local.normalize().tz_localize(None)
    if len(ts_utc):
        off = public_holidays(region, days.min().date(), days.max().date())
        is_holiday = days.isin(pd.DatetimeIndex(sorted(off)))
    else:
        is_holiday = np.zeros(0, dtype=bool)
    day_of_week = local.day_of_week.to_numpy()
    is_eve = np.zeros(len(local), dtype=bool)
    for month, day in EVE_DAYS:
        is_eve |= (local.month == month) & (local.day == day)
    day_type = np.full(len(local), DayType.WORKDAY, dtype=np.int64)
    day_type[(day_of_week == SATURDAY) | is_eve] = DayType.SATURDAY
    day_type[(day_of_week == SUNDAY) | is_holiday] = DayType.SUNDAY_OR_HOLIDAY
    return pd.DataFrame(
        {
            MINUTE_OF_DAY: (local.hour * 60 + local.minute).to_numpy(),
            DAY_OF_WEEK: day_of_week,
            DAY_OF_YEAR: local.day_of_year.to_numpy(),
            MONTH: local.month.to_numpy(),
            IS_HOLIDAY: is_holiday,
            DAY_TYPE: day_type,
        },
        index=ts_utc,
    )

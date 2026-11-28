"""Incremental fetching: ask each source only for rows that could exist and aren't stored yet.

A blind re-fetch stores every row again as a new version, because fetched_at differs. Each
source has a policy that reads what is stored and returns the ranges worth requesting:

- a backfill range when the requested start is before the oldest stored row;
- a forward range from the newest stored row, only once the next row could have been
  published (prices: 13:00 local on the day before; forecasts: their issued_at; actuals: once
  the hour is over).

Actual weather rows fetched while the archive could still revise them (within 2 days of the
hour) are requested once more, just those hours, after that window.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import pandas as pd

from eis.core.time import require_utc
from eis.data.open_meteo import FORECAST_AVAILABILITY_MARGIN, FORECAST_LEADS_DAYS
from eis.data.prices import BIDDING_ZONE, publication_time_utc
from eis.data.store import FETCHED, TS, RawStore, SourceSpec

# Start of the training history for every time series: the ICON archive starts in late Jan 2024.
HISTORY_START = pd.Timestamp("2024-01-01", tz="UTC")
FORECAST_HISTORY_START = pd.Timestamp("2024-02-01", tz="UTC")
QUARTER = pd.Timedelta(minutes=15)
HOUR = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)
# Day-ahead prices for tomorrow are the furthest-ahead rows; lead-2 forecasts reach t + 43 h.
PRICE_HORIZON = 2 * DAY
FORECAST_HORIZON = 2 * DAY
ACTUALS_REVISION_WINDOW = 2 * DAY
NO_HORIZON = pd.Timedelta(0)

Range = tuple[pd.Timestamp, pd.Timestamp]


class Fetcher(Protocol):
    @property
    def spec(self) -> SourceSpec: ...

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame: ...


class FetchPolicy(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def earliest(self) -> pd.Timestamp:
        """No row of this source exists before this."""
        ...

    @property
    def horizon(self) -> pd.Timedelta:
        """How far past now this source can have rows."""
        ...

    def owns(self, stored: pd.DataFrame) -> pd.Series:
        """Which stored rows came from this source configuration (site, zone, model)."""
        ...

    def ranges(
        self, stored: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, now: pd.Timestamp
    ) -> list[Range]: ...


def _match(stored: pd.DataFrame, keys: Mapping[str, object]) -> pd.Series:
    mask = pd.Series(True, index=stored.index)
    for column, value in keys.items():
        mask &= stored[column] == value
    return mask


def _backfill(stored: pd.DataFrame, start: pd.Timestamp) -> list[Range]:
    oldest = stored[TS].min()
    return [(start, oldest)] if start < oldest else []


@dataclass(frozen=True, slots=True)
class PricePolicy:
    name: str = "prices"
    earliest: pd.Timestamp = HISTORY_START
    horizon: pd.Timedelta = PRICE_HORIZON

    def owns(self, stored: pd.DataFrame) -> pd.Series:
        return _match(stored, {"bidding_zone": BIDDING_ZONE})

    def ranges(
        self, stored: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, now: pd.Timestamp
    ) -> list[Range]:
        if stored.empty:
            return [(start, end)]
        nxt = stored[TS].max() + QUARTER
        published = publication_time_utc(pd.Series([nxt])).iloc[0]
        forward = [(nxt, end)] if nxt < end and published <= now else []
        return _backfill(stored, start) + forward


@dataclass(frozen=True, slots=True)
class ForecastPolicy:
    latitude_deg: float
    longitude_deg: float
    model: str
    name: str = "weather-forecasts"
    earliest: pd.Timestamp = FORECAST_HISTORY_START
    horizon: pd.Timedelta = FORECAST_HORIZON

    def owns(self, stored: pd.DataFrame) -> pd.Series:
        keys = {"model": self.model, "latitude_deg": self.latitude_deg}
        return _match(stored, {**keys, "longitude_deg": self.longitude_deg})

    def ranges(
        self, stored: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, now: pd.Timestamp
    ) -> list[Range]:
        if stored.empty:
            return [(start, end)]
        # Each lead is its own stream; resume from the one that is furthest behind.
        resume: list[pd.Timestamp] = []
        for lead in FORECAST_LEADS_DAYS:
            rows = stored.loc[stored["lead_days"] == lead, TS]
            nxt = rows.max() + HOUR if len(rows) else stored[TS].min()
            if nxt + HOUR - lead * DAY + FORECAST_AVAILABILITY_MARGIN <= now:
                resume.append(nxt)
        forward = [(min(resume), end)] if resume and min(resume) < end else []
        return _backfill(stored, start) + forward


@dataclass(frozen=True, slots=True)
class ActualsPolicy:
    latitude_deg: float
    longitude_deg: float
    model: str
    name: str = "weather-actuals"
    earliest: pd.Timestamp = HISTORY_START
    horizon: pd.Timedelta = NO_HORIZON

    def owns(self, stored: pd.DataFrame) -> pd.Series:
        keys = {"model": self.model, "latitude_deg": self.latitude_deg}
        return _match(stored, {**keys, "longitude_deg": self.longitude_deg})

    def ranges(
        self, stored: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, now: pd.Timestamp
    ) -> list[Range]:
        if stored.empty:
            return [(start, end)]
        latest = stored.sort_values(FETCHED).drop_duplicates(TS, keep="last")
        # Ask once more, just for those hours, when a row was fetched while still revisable.
        provisional = latest.loc[latest[FETCHED] - latest[TS] < ACTUALS_REVISION_WINDOW, TS]
        settled = provisional[provisional + ACTUALS_REVISION_WINDOW <= now]
        revisit = [(settled.min(), settled.max() + HOUR)] if len(settled) else []
        nxt = latest[TS].max() + HOUR
        forward = [(nxt, end)] if nxt < end and nxt + HOUR <= now else []
        return _backfill(stored, start) + revisit + forward


@dataclass(frozen=True, slots=True)
class FetchResult:
    name: str
    requested: list[Range]
    rows_written: int
    oldest: pd.Timestamp | None
    newest: pd.Timestamp | None


def fetch_incremental(
    store: RawStore,
    fetcher: Fetcher,
    policy: FetchPolicy,
    clock: Callable[[], datetime],
    start: datetime | None = None,
    end: datetime | None = None,
) -> FetchResult:
    """Fetch and store what is missing for [start, end); defaults to all history up to now."""
    now = pd.Timestamp(require_utc(clock()))
    lo = max(pd.Timestamp(require_utc(start)), policy.earliest) if start else policy.earliest
    hi_default = (now + policy.horizon).floor(QUARTER)
    hi = min(pd.Timestamp(require_utc(end)), hi_default) if end else hi_default
    window = (min(lo, policy.earliest).to_pydatetime(), (hi_default + DAY).to_pydatetime())
    stored = _owned(store, fetcher.spec, policy, window)
    requested = [(a, b) for a, b in policy.ranges(stored, lo, hi, now) if a < b] if lo < hi else []
    written = 0
    for a, b in requested:
        frame = fetcher.fetch(a.to_pydatetime(), b.to_pydatetime())
        written += store.write_new(fetcher.spec, frame)
    after = _owned(store, fetcher.spec, policy, window)
    return FetchResult(
        name=policy.name,
        requested=requested,
        rows_written=written,
        oldest=pd.Timestamp(after[TS].min()) if len(after) else None,
        newest=pd.Timestamp(after[TS].max()) if len(after) else None,
    )


def _owned(
    store: RawStore, spec: SourceSpec, policy: FetchPolicy, window: tuple[datetime, datetime]
) -> pd.DataFrame:
    stored = store.versions(spec, *window)
    return stored.loc[policy.owns(stored)].reset_index(drop=True)

"""Day-ahead (SDAC) spot prices for the DE-LU bidding zone, whatever the provider."""

from datetime import date, datetime, time
from typing import Protocol

import numpy as np
import pandas as pd

from eis.core.time import LOCAL_TZ, STEP
from eis.data.store import FETCHED, ISSUED, TS, RawStore, SourceSpec

BIDDING_ZONE = "DE-LU"
# First local delivery day on the 15-min market time unit; hourly before.
MTU_15_FIRST_DAY = date(2025, 10, 1)
# Results are final from ~12:57 CET; 13:00 local is the conservative "known from" time.
PUBLICATION_LOCAL_TIME = time(13, 0)
EUR_PER_MWH_TO_EUR_PER_KWH = 1e-3

PRICE_COLUMNS = ("spot_eur_per_kwh", "resolution_minutes", "license_info")


def price_spec(provider: str) -> SourceSpec:
    return SourceSpec(
        f"day_ahead_{provider}", value_columns=PRICE_COLUMNS, key_columns=("bidding_zone",)
    )


class DayAheadPriceSource(Protocol):
    spec: SourceSpec

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        """Store-ready rows for delivery intervals starting in [start_utc, end_utc)."""
        ...


class PriceDataError(ValueError):
    pass


def resolution_minutes(ts_utc: pd.Series) -> pd.Series:
    switch = pd.Timestamp(MTU_15_FIRST_DAY.isoformat(), tz=LOCAL_TZ)
    return pd.Series(np.where(ts_utc >= switch, 15, 60), index=ts_utc.index, dtype="int64")


def publication_time_utc(ts_utc: pd.Series) -> pd.Series:
    """When the price for each delivery interval became known: 13:00 local on the day before.

    Built from naive local wall-clock time so DST days get 13:00 local, not midnight + 13h.
    Auctions that publish late (e.g. after a decoupling event) are not modelled.
    """
    local_midnight = ts_utc.dt.tz_convert(LOCAL_TZ).dt.tz_localize(None).dt.normalize()
    published = local_midnight - pd.Timedelta(days=1) + pd.Timedelta(hours=13)
    return published.dt.tz_localize(LOCAL_TZ).dt.tz_convert("UTC")


def check_spacing(ts_utc: pd.Series, resolution: pd.Series) -> None:
    """Each interval must be followed by the next one: no gaps, overlaps or wrong MTU."""
    gaps = ts_utc.diff().shift(-1).iloc[:-1]
    expected = pd.to_timedelta(resolution.iloc[:-1], unit="min")
    bad = gaps != expected
    if bad.any():
        first = ts_utc.iloc[:-1][bad].iloc[0]
        raise PriceDataError(
            f"price series not contiguous after {first.isoformat()}: "
            f"got {gaps[bad].iloc[0]}, expected {expected[bad].iloc[0]}"
        )


def to_quarter_hours(frame: pd.DataFrame) -> pd.DataFrame:
    """One row per 15-min interval. Hourly prices apply to each of their four quarters."""
    repeats = (frame["resolution_minutes"] // 15).astype("int64")
    expanded = frame.loc[frame.index.repeat(repeats)].copy()
    offset = expanded.groupby(level=0).cumcount() * STEP
    expanded[TS] = expanded[TS] + pd.to_timedelta(offset)
    return expanded.reset_index(drop=True)


def day_ahead(
    store: RawStore, spec: SourceSpec, start_utc: datetime, end_utc: datetime, *, as_of: datetime
) -> pd.DataFrame:
    """15-min prices for [start_utc, end_utc) as known at as_of.

    Intervals whose prices weren't published by as_of are absent, not filled.
    """
    # An hourly interval that starts before start_utc can still cover it.
    lookback = pd.Timedelta(minutes=45)
    known = store.as_of(spec, start_utc - lookback, end_utc, as_of=as_of)
    known = known.loc[known["bidding_zone"] == BIDDING_ZONE]
    quarters = to_quarter_hours(known)
    in_range = (quarters[TS] >= pd.Timestamp(start_utc)) & (quarters[TS] < pd.Timestamp(end_utc))
    return quarters.loc[in_range, [TS, ISSUED, FETCHED, *PRICE_COLUMNS]].reset_index(drop=True)

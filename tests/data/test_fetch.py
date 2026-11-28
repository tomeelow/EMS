"""P1.9: an up-to-date store makes no requests, and a later run asks only for what is new."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

from eis.data.fetch import (
    ACTUALS_REVISION_WINDOW,
    ActualsPolicy,
    FetchResult,
    ForecastPolicy,
    PricePolicy,
    fetch_incremental,
)
from eis.data.open_meteo import (
    ACTUALS_SPEC,
    FORECAST_AVAILABILITY_MARGIN,
    FORECAST_LEADS_DAYS,
    FORECAST_SPEC,
    WEATHER_COLUMNS,
)
from eis.data.prices import BIDDING_ZONE, price_spec, publication_time_utc
from eis.data.store import FETCHED, ISSUED, TS, RawStore, SourceSpec

HOUR = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)
LAT, LON = 52.52, 13.41
NOW = pd.Timestamp("2026-06-10 10:00", tz="UTC")  # 12:00 in Berlin: tomorrow not yet published
START = (NOW - 3 * DAY).to_pydatetime()


@dataclass
class Clock:
    now: pd.Timestamp = NOW

    def __call__(self) -> datetime:
        return self.now.to_pydatetime()


@dataclass
class FakeSource:
    """Serves every row that would exist at the clock's time, like the real APIs."""

    kind: str
    clock: Clock
    calls: list[tuple[pd.Timestamp, pd.Timestamp]] = field(
        default_factory=list[tuple[pd.Timestamp, pd.Timestamp]]
    )
    latitude_deg: float = LAT

    @property
    def spec(self) -> SourceSpec:
        specs = {"prices": price_spec("fake"), "actuals": ACTUALS_SPEC, "forecasts": FORECAST_SPEC}
        return specs[self.kind]

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        start, end, now = pd.Timestamp(start_utc), pd.Timestamp(end_utc), self.clock.now
        self.calls.append((start, end))
        if self.kind == "prices":
            ts = pd.Series(pd.date_range(start, end, freq="15min", inclusive="left"))
            frame = pd.DataFrame({TS: ts, ISSUED: publication_time_utc(ts)})
            frame = frame.assign(
                bidding_zone=BIDDING_ZONE, spot_eur_per_kwh=0.1, resolution_minutes=15
            ).assign(license_info="test")
        else:
            ts = pd.Series(pd.date_range(start, end, freq="h", inclusive="left"))
            if self.kind == "actuals":
                frame = pd.DataFrame({TS: ts[ts + HOUR <= now], ISSUED: now})
            else:
                frames = [
                    pd.DataFrame(
                        {
                            TS: ts,
                            ISSUED: ts + HOUR - lead * DAY + FORECAST_AVAILABILITY_MARGIN,
                            "lead_days": lead,
                        }
                    )
                    for lead in FORECAST_LEADS_DAYS
                ]
                frame = pd.concat(frames, ignore_index=True)
            frame = frame.assign(model="m", latitude_deg=self.latitude_deg, longitude_deg=LON)
            frame = frame.assign(**dict.fromkeys(WEATHER_COLUMNS, 1.0))
        frame = frame.loc[frame[ISSUED] <= now].assign(**{FETCHED: now})
        return frame.loc[:, self.spec.columns].reset_index(drop=True)


Policy = PricePolicy | ActualsPolicy | ForecastPolicy


def _policy(kind: str, latitude_deg: float = LAT) -> Policy:
    if kind == "prices":
        return PricePolicy()
    if kind == "actuals":
        return ActualsPolicy(latitude_deg=latitude_deg, longitude_deg=LON, model="m")
    return ForecastPolicy(latitude_deg=latitude_deg, longitude_deg=LON, model="m")


def _run(store: RawStore, source: FakeSource, latitude_deg: float = LAT) -> FetchResult:
    policy = _policy(source.kind, latitude_deg)
    return fetch_incremental(store, source, policy, source.clock, start=START)


@pytest.mark.parametrize("kind", ["prices", "actuals", "forecasts"])
def test_a_second_run_requests_nothing(tmp_path: Path, kind: str) -> None:
    store, source = RawStore(tmp_path), FakeSource(kind, Clock())
    first = _run(store, source)
    assert first.rows_written > 0
    assert len(source.calls) == 1
    second = _run(store, source)
    assert (second.requested, second.rows_written, len(source.calls)) == ([], 0, 1)


def test_prices_wait_for_the_1300_publication(tmp_path: Path) -> None:
    clock = Clock()
    store, source = RawStore(tmp_path), FakeSource("prices", clock)
    first = _run(store, source)
    assert first.newest == pd.Timestamp("2026-06-10 21:45", tz="UTC")  # end of today, local
    clock.now = pd.Timestamp("2026-06-10 10:59", tz="UTC")
    assert _run(store, source).requested == []
    clock.now = pd.Timestamp("2026-06-10 11:00", tz="UTC")  # 13:00 local
    later = _run(store, source)
    assert later.requested[0][0] == pd.Timestamp("2026-06-10 22:00", tz="UTC")
    assert later.rows_written == 96
    assert _run(store, source).requested == []


def test_forecasts_resume_from_the_lead_furthest_behind(tmp_path: Path) -> None:
    clock = Clock()
    store, source = RawStore(tmp_path), FakeSource("forecasts", clock)
    first = _run(store, source)
    clock.now = NOW + HOUR
    later = _run(store, source)
    # One new hour becomes available per lead; the overlap with lead 2 is not stored twice.
    assert later.rows_written == len(FORECAST_LEADS_DAYS)
    assert later.requested[0][0] == pd.Timestamp("2026-06-11 06:00", tz="UTC")
    versions = store.versions(FORECAST_SPEC, START, (NOW + 3 * DAY).to_pydatetime())
    assert len(versions) == first.rows_written + later.rows_written
    assert not versions.duplicated([TS, "lead_days"]).any()


def test_actuals_fetched_while_revisable_are_asked_for_once_more(tmp_path: Path) -> None:
    clock = Clock()
    store, source = RawStore(tmp_path), FakeSource("actuals", clock)
    _run(store, source)
    window = ACTUALS_REVISION_WINDOW
    # Fetched at NOW, hours after NOW - 2 d were still revisable; one of them has settled since.
    clock.now = NOW + HOUR
    assert _run(store, source).requested == [
        (NOW - window + HOUR, NOW - window + 2 * HOUR),
        (NOW, NOW + HOUR),
    ]
    clock.now = NOW + 6 * HOUR
    assert _run(store, source).requested == [
        (NOW - window + 2 * HOUR, NOW - window + 7 * HOUR),
        (NOW + HOUR, NOW + 6 * HOUR),
    ]
    assert _run(store, source).requested == []


def test_an_earlier_start_backfills_only_the_missing_head(tmp_path: Path) -> None:
    clock = Clock()
    store, source = RawStore(tmp_path), FakeSource("actuals", clock)
    _run(store, source)
    policy = ActualsPolicy(latitude_deg=LAT, longitude_deg=LON, model="m")
    back = fetch_incremental(store, source, policy, clock, start=(NOW - 4 * DAY).to_pydatetime())
    assert back.requested == [(NOW - 4 * DAY, NOW - 3 * DAY)]
    assert back.rows_written == 24


def test_rows_of_another_site_do_not_count_as_stored(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    _run(store, FakeSource("actuals", Clock(), latitude_deg=48.14))
    moved = FakeSource("actuals", Clock())
    result = _run(store, moved)
    assert result.requested == [(pd.Timestamp(START), NOW)]
    assert result.rows_written == 3 * 24

"""Archived forecasts must only become visible once they could have existed (invariant 1)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest

from eis.data.open_meteo import (
    FORECAST_AVAILABILITY_MARGIN,
    FORECAST_MODEL,
    VARIABLES,
    OpenMeteoForecasts,
    WeatherDataError,
)
from eis.data.store import FETCHED, ISSUED, TS, RawStore

FIXTURE = Path(__file__).parent / "fixtures" / "open_meteo_previous_runs_berlin_2026-06-20.json"
LATE = datetime(2026, 11, 28, 18, 0, tzinfo=UTC)
# The fixture's 48 labels from 2026-06-20 00:00 give 47 complete hourly intervals.
WINDOW = (datetime(2026, 6, 20, tzinfo=UTC), datetime(2026, 6, 21, 23, 0, tzinfo=UTC))
HOUR = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)


def _body() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def _adapter(
    body: dict[str, Any] | None = None,
    clock: datetime = LATE,
    seen: list[httpx.Request] | None = None,
) -> OpenMeteoForecasts:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body if body is not None else _body())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenMeteoForecasts(client, lambda: clock, latitude_deg=52.52, longitude_deg=13.41)


def _at(frame: pd.DataFrame, ts: str, lead: int) -> pd.Series:
    row = frame[(frame[TS] == pd.Timestamp(ts, tz="UTC")) & (frame["lead_days"] == lead)]
    assert len(row) == 1
    return row.iloc[0]


def test_each_lead_is_a_separate_version_of_every_hour() -> None:
    frame = _adapter().fetch(*WINDOW)
    assert frame.groupby("lead_days").size().to_dict() == {1: 47, 2: 47}
    assert set(frame["model"]) == {FORECAST_MODEL}
    assert (frame[FETCHED] == pd.Timestamp(LATE)).all()


@pytest.mark.parametrize("lead", [1, 2])
def test_values_are_relabelled_like_actuals(lead: int) -> None:
    raw = _body()["hourly"]
    ten = _at(_adapter().fetch(*WINDOW), "2026-06-20 10:00", lead)
    suffix = f"_previous_day{lead}"
    assert float(ten["ghi_w_per_m2"]) == raw[f"shortwave_radiation{suffix}"][11]
    assert ten["temp_air_c"] == pytest.approx(
        (raw[f"temperature_2m{suffix}"][10] + raw[f"temperature_2m{suffix}"][11]) / 2
    )


@pytest.mark.parametrize("lead", [1, 2])
def test_issued_at_is_interval_end_minus_lead_plus_margin(lead: int) -> None:
    frame = _adapter().fetch(*WINDOW)
    rows = frame[frame["lead_days"] == lead]
    expected = rows[TS] + HOUR - lead * DAY + FORECAST_AVAILABILITY_MARGIN
    assert (rows[ISSUED] == expected).all()


def test_as_of_picks_the_shortest_lead_already_issued(tmp_path: Path) -> None:
    adapter = _adapter()
    store = RawStore(tmp_path)
    store.write(adapter.spec, adapter.fetch(*WINDOW))
    as_of = datetime(2026, 6, 20, 6, 0, tzinfo=UTC)
    got = store.as_of(adapter.spec, *WINDOW, as_of=as_of)
    assert len(got) == 47
    assert (got[ISSUED] <= as_of).all()
    # Lead 1 for hour T is issued at T - 19 h, so it covers hours up to as_of + 19 h.
    lead_1_until = pd.Timestamp(as_of) + DAY - HOUR - FORECAST_AVAILABILITY_MARGIN
    assert (got.loc[got[TS] <= lead_1_until, "lead_days"] == 1).all()
    assert (got.loc[got[TS] > lead_1_until, "lead_days"] == 2).all()


def test_nothing_is_visible_before_any_lead_was_issued(tmp_path: Path) -> None:
    adapter = _adapter()
    store = RawStore(tmp_path)
    store.write(adapter.spec, adapter.fetch(*WINDOW))
    first_issue = pd.Timestamp(WINDOW[0]) + HOUR - 2 * DAY + FORECAST_AVAILABILITY_MARGIN
    before = (first_issue - pd.Timedelta(seconds=1)).to_pydatetime()
    assert store.as_of(adapter.spec, *WINDOW, as_of=before).empty


def test_forecasts_not_yet_issued_at_fetch_time_are_dropped() -> None:
    clock = datetime(2026, 6, 20, 12, 0, tzinfo=UTC)
    frame = _adapter(clock=clock).fetch(*WINDOW)
    assert (frame[ISSUED] <= pd.Timestamp(clock)).all()
    lead_1 = frame[frame["lead_days"] == 1]
    assert lead_1[TS].max() == pd.Timestamp("2026-06-21 07:00", tz="UTC")
    assert (frame["lead_days"] == 2).sum() == 47


def test_request_asks_only_for_lagged_series() -> None:
    seen: list[httpx.Request] = []
    _adapter(seen=seen).fetch(*WINDOW)
    (request,) = seen
    assert request.url.host == "previous-runs-api.open-meteo.com"
    assert request.url.params["models"] == FORECAST_MODEL
    requested = set(request.url.params["hourly"].split(","))
    # The lead-0 (unsuffixed) series is close to an analysis: fetching it would leak actuals.
    assert requested == {f"{v}_previous_day{lead}" for lead in (1, 2) for v in VARIABLES}


def test_a_lead_with_wrong_units_is_rejected() -> None:
    body = _body()
    body["hourly_units"]["cloud_cover_previous_day2"] = "fraction"
    with pytest.raises(WeatherDataError, match="cloud_cover_previous_day2"):
        _adapter(body).fetch(*WINDOW)


def test_a_missing_lead_series_is_rejected() -> None:
    body = _body()
    del body["hourly"]["temperature_2m_previous_day1"]
    del body["hourly_units"]["temperature_2m_previous_day1"]
    with pytest.raises(WeatherDataError, match="temperature_2m_previous_day1"):
        _adapter(body).fetch(*WINDOW)


def test_forecasts_ahead_of_today_are_requested() -> None:
    # Unlike the archive, Previous Runs serves future valid times; the issued_at filter keeps
    # only those whose lead-N run already existed.
    seen: list[httpx.Request] = []
    _adapter(clock=datetime(2026, 6, 20, 12, 0, tzinfo=UTC), seen=seen).fetch(*WINDOW)
    (request,) = seen
    assert request.url.params["end_date"] == "2026-06-21"

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest

from eis.data.open_meteo import (
    ACTUALS_MODEL,
    WEATHER_COLUMNS,
    OpenMeteoActuals,
    WeatherDataError,
    missing_hours,
    to_quarter_hours,
)
from eis.data.store import FETCHED, ISSUED, TS, RawStore

FIXTURE = Path(__file__).parent / "fixtures" / "open_meteo_archive_berlin_2026-11-15.json"
LATE = datetime(2026, 11, 28, 18, 0, tzinfo=UTC)
DAY = (datetime(2026, 11, 15, tzinfo=UTC), datetime(2026, 11, 16, tzinfo=UTC))


def _body() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def _adapter(
    body: dict[str, Any] | None = None,
    clock: datetime = LATE,
    seen: list[httpx.Request] | None = None,
) -> OpenMeteoActuals:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body if body is not None else _body())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenMeteoActuals(client, lambda: clock, latitude_deg=52.52, longitude_deg=13.41)


def test_values_become_means_over_the_interval_they_start() -> None:
    raw = _body()["hourly"]
    frame = _adapter().fetch(*DAY)
    assert len(frame) == 24
    assert frame[TS].iloc[0] == pd.Timestamp("2026-11-15 00:00", tz="UTC")
    ten = frame[frame[TS] == pd.Timestamp("2026-11-15 10:00", tz="UTC")].iloc[0]
    # Radiation labelled 11:00 averages 10:00-11:00 and moves to 10:00.
    assert float(ten["ghi_w_per_m2"]) == raw["shortwave_radiation"][11]
    assert float(ten["dni_w_per_m2"]) == raw["direct_normal_irradiance"][11]
    # Instants at 10:00 and 11:00 average into the 10:00 interval.
    assert ten["temp_air_c"] == pytest.approx(
        (raw["temperature_2m"][10] + raw["temperature_2m"][11]) / 2
    )
    assert ten["cloud_cover_frac"] == pytest.approx(
        (raw["cloud_cover"][10] + raw["cloud_cover"][11]) / 200
    )


def test_rows_carry_model_location_and_provenance() -> None:
    frame = _adapter().fetch(*DAY)
    assert set(frame["model"]) == {ACTUALS_MODEL}
    assert set(frame["latitude_deg"]) == {52.52}
    assert (frame[ISSUED] == pd.Timestamp(LATE)).all()
    assert (frame[FETCHED] == pd.Timestamp(LATE)).all()


def test_hours_that_have_not_finished_are_dropped() -> None:
    frame = _adapter(clock=datetime(2026, 11, 15, 12, 30, tzinfo=UTC)).fetch(*DAY)
    assert frame[TS].max() == pd.Timestamp("2026-11-15 11:00", tz="UTC")  # 11-12 is over
    assert len(frame) == 12


def test_missing_values_drop_the_hour_and_are_reported() -> None:
    body = _body()
    body["hourly"]["temperature_2m"][5] = None  # breaks intervals 04:00 and 05:00
    frame = _adapter(body).fetch(*DAY)
    gaps = missing_hours(frame, *DAY)
    assert list(gaps.strftime("%H:%M")) == ["04:00", "05:00"]
    assert frame[list(WEATHER_COLUMNS)].notna().all().all()


def test_wrong_units_are_rejected() -> None:
    body = _body()
    body["hourly_units"]["wind_speed_10m"] = "km/h"
    with pytest.raises(WeatherDataError, match="wind_speed_10m"):
        _adapter(body).fetch(*DAY)


def test_non_contiguous_times_are_rejected() -> None:
    body = _body()
    for values in body["hourly"].values():
        del values[7]
    with pytest.raises(WeatherDataError, match="contiguous"):
        _adapter(body).fetch(*DAY)


def test_request_names_site_model_units_and_inclusive_days() -> None:
    seen: list[httpx.Request] = []
    _adapter(seen=seen).fetch(datetime(2025, 12, 30, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))
    params = [dict(r.url.params) for r in seen]
    assert [(p["start_date"], p["end_date"]) for p in params] == [
        ("2025-12-30", "2026-01-01"),
        ("2026-01-01", "2026-01-02"),
    ]
    assert {(p["latitude"], p["longitude"], p["models"]) for p in params} == {
        ("52.52", "13.41", ACTUALS_MODEL)
    }
    assert {(p["timezone"], p["wind_speed_unit"]) for p in params} == {("UTC", "ms")}


def test_quarter_hours_preserve_every_hourly_mean() -> None:
    hourly = _adapter().fetch(*DAY)
    quarters = to_quarter_hours(hourly)
    assert len(quarters) == 4 * len(hourly)
    assert (quarters[TS].diff().dropna() == pd.Timedelta(minutes=15)).all()
    ghi = quarters["ghi_w_per_m2"].to_numpy().reshape(-1, 4).mean(axis=1)
    assert ghi == pytest.approx(hourly["ghi_w_per_m2"].to_numpy())


def test_actuals_round_trip_through_the_store(tmp_path: Path) -> None:
    adapter = _adapter()
    store = RawStore(tmp_path)
    store.write(adapter.spec, adapter.fetch(*DAY))
    got = store.latest(adapter.spec, *DAY)
    assert len(got) == 24
    assert got["ghi_w_per_m2"].sum() == pytest.approx(adapter.fetch(*DAY)["ghi_w_per_m2"].sum())


def test_end_date_is_clamped_to_today() -> None:
    seen: list[httpx.Request] = []
    today = datetime(2026, 11, 16, 9, 0, tzinfo=UTC)
    _adapter(clock=today, seen=seen).fetch(DAY[0], datetime(2026, 11, 20, tzinfo=UTC))
    assert seen[0].url.params["end_date"] == "2026-11-16"


def test_api_refusals_surface_the_reason() -> None:
    reason = {"error": True, "reason": "Parameter 'end_date' is out of allowed range"}
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(400, json=reason)))
    adapter = OpenMeteoActuals(client, lambda: LATE, latitude_deg=52.52, longitude_deg=13.41)
    with pytest.raises(WeatherDataError, match="out of allowed range"):
        adapter.fetch(*DAY)

"""Open-Meteo weather (CC BY 4.0; the free API is for non-commercial use only).

Open-Meteo labels radiation with the END of the hour it averages and gives temperature, wind and
cloud cover as instants. At ingest every variable is turned into a mean over [t, t+1h) labelled
with its START t, the project-wide convention. Instants are averaged pairwise (t and t+1h), so
a row is only kept when both of its instants exist.
"""

import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import httpx
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, TypeAdapter

from eis.core.time import require_utc
from eis.data.store import FETCHED, ISSUED, TS, SourceSpec

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
# ECMWF IFS at ~9 km, from 2017. Named explicitly so "best_match" can't change underneath us.
ACTUALS_MODEL = "ecmwf_ifs"
# DWD ICON: ICON-D2 (~2 km) as far as its 48 h horizon reaches, ICON-EU beyond. From late Jan 2024.
FORECAST_MODEL = "icon_seamless"
FORECAST_LEADS_DAYS = (1, 2)
# Previous-runs values are "predicted lead x 24 h before valid time", stitched from runs every
# 1-3 h that become downloadable some time after initialisation. Claiming availability this long
# after (interval end - lead) can only make a backtest pessimistic, never let it peek.
FORECAST_AVAILABILITY_MARGIN = pd.Timedelta(hours=4)
MAX_ATTEMPTS = 4
BACKOFF_S = 5.0
HTTP_TOO_MANY_REQUESTS = 429
HTTP_BAD_REQUEST = 400
HOUR = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)

# Open-Meteo variable -> (our column, expected unit, "mean" over the preceding hour or "instant")
VARIABLES: dict[str, tuple[str, str, str]] = {
    "shortwave_radiation": ("ghi_w_per_m2", "W/m²", "mean"),
    "direct_normal_irradiance": ("dni_w_per_m2", "W/m²", "mean"),
    "diffuse_radiation": ("dhi_w_per_m2", "W/m²", "mean"),
    "temperature_2m": ("temp_air_c", "°C", "instant"),
    "wind_speed_10m": ("wind_speed_m_per_s", "m/s", "instant"),
    "cloud_cover": ("cloud_cover_frac", "%", "instant"),
}
WEATHER_COLUMNS = tuple(column for column, _, _ in VARIABLES.values())
_SITE_KEYS = ("model", "latitude_deg", "longitude_deg")

ACTUALS_SPEC = SourceSpec(
    "weather_actual_open_meteo", value_columns=WEATHER_COLUMNS, key_columns=_SITE_KEYS
)
FORECAST_SPEC = SourceSpec(
    "weather_forecast_open_meteo",
    value_columns=(*WEATHER_COLUMNS, "lead_days"),
    key_columns=_SITE_KEYS,
)

_SERIES = TypeAdapter(list[float | None])
_TIMES = TypeAdapter(list[str])


class WeatherDataError(ValueError):
    pass


class _HourlyResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    hourly_units: dict[str, str]
    hourly: dict[str, list[Any]]

    def times(self) -> list[str]:
        return _TIMES.validate_python(self.hourly.get("time", []))

    def series(self, name: str) -> list[float | None]:
        if name not in self.hourly:
            raise WeatherDataError(f"response lacks {name}")
        return _SERIES.validate_python(self.hourly[name])


class _Site:
    """Request plumbing shared by actuals and forecasts: one site, a clock, retry on 429."""

    def __init__(
        self,
        client: httpx.Client,
        clock: Callable[[], datetime],
        latitude_deg: float,
        longitude_deg: float,
        sleep: Callable[[float], None],
    ) -> None:
        self.clock = clock
        self.latitude_deg = latitude_deg
        self.longitude_deg = longitude_deg
        self._client = client
        self._sleep = sleep

    def get(
        self, url: str, start_utc: datetime, end_utc: datetime, hourly: list[str], model: str
    ) -> tuple[pd.Timestamp, _HourlyResponse]:
        # end_date is inclusive, so its day carries the label at end_utc that the last interval
        # needs (the radiation mean ending there and the closing instant).
        # The archive refuses end dates after today. Previous Runs serves future valid times, but
        # beyond ~lead x 24 h ahead it repeats the latest run, so the issued_at filter must stay.
        today = pd.Timestamp(require_utc(self.clock())).date()
        last_day = pd.Timestamp(end_utc).date()
        params = {
            "latitude": str(self.latitude_deg),
            "longitude": str(self.longitude_deg),
            "start_date": pd.Timestamp(start_utc).date().isoformat(),
            "end_date": (min(last_day, today) if url == ARCHIVE_URL else last_day).isoformat(),
            "hourly": ",".join(hourly),
            "models": model,
            "timezone": "UTC",
            "wind_speed_unit": "ms",
        }
        attempt = 0
        while True:
            fetched_at = pd.Timestamp(require_utc(self.clock()))
            response = self._client.get(url, params=params)
            attempt += 1
            if response.status_code != HTTP_TOO_MANY_REQUESTS or attempt >= MAX_ATTEMPTS:
                break
            header = response.headers.get("Retry-After", "")
            self._sleep(float(header) if header.isdigit() else BACKOFF_S * 2 ** (attempt - 1))
        if response.status_code == HTTP_BAD_REQUEST:
            raise WeatherDataError(f"Open-Meteo refused the request: {response.text}")
        response.raise_for_status()
        return fetched_at, _HourlyResponse.model_validate_json(response.content)

    def stamp(self, frame: pd.DataFrame, model: str) -> pd.DataFrame:
        frame["model"] = model
        frame["latitude_deg"] = self.latitude_deg
        frame["longitude_deg"] = self.longitude_deg
        return frame


class OpenMeteoActuals:
    """Reanalysis-style "what actually happened" weather at one site: ground truth for the sim.

    Rows are stamped issued_at = fetched_at: we claim to have known them only once we had them.
    The last ~2 days come from the latest analysis and may be revised by a later fetch.
    """

    spec = ACTUALS_SPEC

    def __init__(
        self,
        client: httpx.Client,
        clock: Callable[[], datetime],
        latitude_deg: float,
        longitude_deg: float,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._site = _Site(client, clock, latitude_deg, longitude_deg, sleep)

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        return _fetch_by_year(self.spec, self._fetch_chunk, start_utc, end_utc)

    def _fetch_chunk(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        fetched_at, body = self._site.get(
            ARCHIVE_URL, start_utc, end_utc, list(VARIABLES), ACTUALS_MODEL
        )
        frame = interval_means(body)
        ts = frame[TS]
        # Only hours that are over: the archive also carries today's not-yet-happened hours.
        keep = (ts >= pd.Timestamp(start_utc)) & (ts < pd.Timestamp(end_utc))
        keep &= ts <= fetched_at - HOUR
        frame = frame.loc[keep.to_numpy()].reset_index(drop=True)
        frame[ISSUED] = fetched_at
        frame[FETCHED] = fetched_at
        return self._site.stamp(frame, ACTUALS_MODEL).loc[:, self.spec.columns]


class OpenMeteoForecasts:
    """Archived DWD ICON forecasts at fixed leads of 1 and 2 days: what a controller could know.

    Each lead is its own version of an hour, stamped
    issued_at = interval end - lead + FORECAST_AVAILABILITY_MARGIN, so an as-of query returns the
    shortest lead already available. Rows whose issued_at is after the fetch are dropped rather
    than clipped: that forecast may not have existed yet. The lead-0 series is never fetched; it
    is close to an analysis and would leak the actuals.
    """

    spec = FORECAST_SPEC

    def __init__(
        self,
        client: httpx.Client,
        clock: Callable[[], datetime],
        latitude_deg: float,
        longitude_deg: float,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._site = _Site(client, clock, latitude_deg, longitude_deg, sleep)

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        return _fetch_by_year(self.spec, self._fetch_chunk, start_utc, end_utc)

    def _fetch_chunk(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        names = [f"{v}{_lead_suffix(lead)}" for lead in FORECAST_LEADS_DAYS for v in VARIABLES]
        fetched_at, body = self._site.get(
            PREVIOUS_RUNS_URL, start_utc, end_utc, names, FORECAST_MODEL
        )
        frames: list[pd.DataFrame] = []
        for lead in FORECAST_LEADS_DAYS:
            frame = interval_means(body, suffix=_lead_suffix(lead))
            frame[ISSUED] = frame[TS] + HOUR - lead * DAY + FORECAST_AVAILABILITY_MARGIN
            ts = frame[TS]
            keep = (ts >= pd.Timestamp(start_utc)) & (ts < pd.Timestamp(end_utc))
            keep &= frame[ISSUED] <= fetched_at
            frame = frame.loc[keep.to_numpy()].reset_index(drop=True)
            frame[FETCHED] = fetched_at
            frame["lead_days"] = lead
            frames.append(frame)
        frame = pd.concat(frames, ignore_index=True)
        return self._site.stamp(frame, FORECAST_MODEL).loc[:, self.spec.columns]


def _lead_suffix(lead_days: int) -> str:
    return f"_previous_day{lead_days}"


def interval_means(body: _HourlyResponse, suffix: str = "") -> pd.DataFrame:
    """Hourly means over [t, t+1h), labelled t, from Open-Meteo's end-labelled/instant values.

    ``suffix`` selects a variant of every variable, e.g. "_previous_day1".
    Hours where any variable is missing are dropped; missing_hours() reports them.
    """
    for name, (_, unit, _) in VARIABLES.items():
        got = body.hourly_units.get(name + suffix)
        if got != unit:
            raise WeatherDataError(f"{name}{suffix}: expected unit {unit}, got {got}")
    labels = pd.DatetimeIndex(pd.to_datetime(body.times(), utc=True))
    if len(labels) > 1 and not (labels[1:] - labels[:-1] == HOUR).all():
        raise WeatherDataError("Open-Meteo hourly times are not contiguous")
    columns: dict[str, np.ndarray] = {}
    for name, (column, _, kind) in VARIABLES.items():
        values = body.series(name + suffix)
        if len(values) != len(labels):
            raise WeatherDataError(f"{name}{suffix} has {len(values)} values for {len(labels)}")
        raw = np.array([np.nan if v is None else v for v in values], dtype="float64")
        # A mean labelled T covers [T-1h, T), so it belongs to the interval starting T-1h.
        means = raw[1:] if kind == "mean" else (raw[:-1] + raw[1:]) / 2
        columns[column] = means / 100 if column == "cloud_cover_frac" else means
    frame = pd.DataFrame({TS: labels[:-1], **columns})
    return frame.dropna(subset=list(WEATHER_COLUMNS)).reset_index(drop=True)


def missing_hours(frame: pd.DataFrame, start_utc: datetime, end_utc: datetime) -> pd.DatetimeIndex:
    expected = pd.date_range(start_utc, end_utc, freq=HOUR, inclusive="left")
    return expected.difference(pd.DatetimeIndex(frame[TS]))


def to_quarter_hours(frame: pd.DataFrame) -> pd.DataFrame:
    """Each hourly mean applies to its four quarters, so energy over every hour is preserved.

    Smoother shapes (clear-sky-index interpolation for radiation) are a later refinement.
    """
    expanded = frame.loc[frame.index.repeat(4)].copy()
    offset = expanded.groupby(level=0).cumcount() * pd.Timedelta(minutes=15)
    expanded[TS] = expanded[TS] + pd.to_timedelta(offset)
    return expanded.reset_index(drop=True)


def _fetch_by_year(
    spec: SourceSpec,
    fetch_chunk: Callable[[datetime, datetime], pd.DataFrame],
    start_utc: datetime,
    end_utc: datetime,
) -> pd.DataFrame:
    start_utc, end_utc = require_utc(start_utc), require_utc(end_utc)
    frames = [fetch_chunk(a, b) for a, b in _year_chunks(start_utc, end_utc)]
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame(columns=spec.columns)
    return pd.concat(frames, ignore_index=True)


def _year_chunks(start_utc: datetime, end_utc: datetime) -> Iterator[tuple[datetime, datetime]]:
    cursor = pd.Timestamp(start_utc)
    end = pd.Timestamp(end_utc)
    while cursor < end:
        next_year = pd.Timestamp(year=cursor.year + 1, month=1, day=1, tz="UTC")
        chunk_end = min(next_year, end)
        yield cursor.to_pydatetime(), chunk_end.to_pydatetime()
        cursor = chunk_end

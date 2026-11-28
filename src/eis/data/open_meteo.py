"""Open-Meteo weather (CC BY 4.0; the free API is for non-commercial use only).

Open-Meteo labels radiation with the END of the hour it averages and gives temperature, wind and
cloud cover as instants. At ingest every variable is turned into a mean over [t, t+1h) labelled
with its START t, the project-wide convention. Instants are averaged pairwise (t and t+1h), so
a row is only kept when both of its instants exist.
"""

import time
from collections.abc import Callable, Iterator
from datetime import datetime

import httpx
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict

from eis.core.time import require_utc
from eis.data.store import FETCHED, ISSUED, TS, SourceSpec

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
# ECMWF IFS at ~9 km, from 2017. Named explicitly so "best_match" can't change underneath us.
ACTUALS_MODEL = "ecmwf_ifs"
MAX_ATTEMPTS = 4
BACKOFF_S = 5.0
HTTP_TOO_MANY_REQUESTS = 429
HTTP_BAD_REQUEST = 400
HOUR = pd.Timedelta(hours=1)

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

ACTUALS_SPEC = SourceSpec(
    "weather_actual_open_meteo",
    value_columns=WEATHER_COLUMNS,
    key_columns=("model", "latitude_deg", "longitude_deg"),
)


class WeatherDataError(ValueError):
    pass


class _Hourly(BaseModel):
    model_config = ConfigDict(extra="ignore")
    time: list[str]
    shortwave_radiation: list[float | None]
    direct_normal_irradiance: list[float | None]
    diffuse_radiation: list[float | None]
    temperature_2m: list[float | None]
    wind_speed_10m: list[float | None]
    cloud_cover: list[float | None]


class _HourlyResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    hourly_units: dict[str, str]
    hourly: _Hourly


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
        self._client = client
        self._clock = clock
        self._latitude_deg = latitude_deg
        self._longitude_deg = longitude_deg
        self._sleep = sleep

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        start_utc, end_utc = require_utc(start_utc), require_utc(end_utc)
        frames = [self._fetch_chunk(a, b) for a, b in _year_chunks(start_utc, end_utc)]
        frames = [f for f in frames if not f.empty]
        if not frames:
            return pd.DataFrame(columns=self.spec.columns)
        return pd.concat(frames, ignore_index=True)

    def _fetch_chunk(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        # end_date is inclusive, so its day carries the label at end_utc that the last interval
        # needs (the radiation mean ending there and the closing instant).
        # The archive refuses end dates after today.
        last_day = min(
            pd.Timestamp(end_utc).date(), pd.Timestamp(require_utc(self._clock())).date()
        )
        params = {
            "latitude": str(self._latitude_deg),
            "longitude": str(self._longitude_deg),
            "start_date": pd.Timestamp(start_utc).date().isoformat(),
            "end_date": last_day.isoformat(),
            "hourly": ",".join(VARIABLES),
            "models": ACTUALS_MODEL,
            "timezone": "UTC",
            "wind_speed_unit": "ms",
        }
        fetched_at, response = self._get_with_retry(params)
        if response.status_code == HTTP_BAD_REQUEST:
            raise WeatherDataError(f"Open-Meteo refused the request: {response.text}")
        response.raise_for_status()
        body = _HourlyResponse.model_validate_json(response.content)
        frame: pd.DataFrame = interval_means(body)
        ts = frame[TS]
        # Only hours that are over: the archive also carries today's not-yet-happened hours.
        keep = (ts >= pd.Timestamp(start_utc)) & (ts < pd.Timestamp(end_utc))
        keep &= ts <= fetched_at - HOUR
        frame = frame.loc[keep.to_numpy()].reset_index(drop=True)
        frame[ISSUED] = fetched_at
        frame[FETCHED] = fetched_at
        frame["model"] = ACTUALS_MODEL
        frame["latitude_deg"] = self._latitude_deg
        frame["longitude_deg"] = self._longitude_deg
        return frame.loc[:, self.spec.columns]

    def _get_with_retry(self, params: dict[str, str]) -> tuple[pd.Timestamp, httpx.Response]:
        attempt = 0
        while True:
            fetched_at = pd.Timestamp(require_utc(self._clock()))
            response = self._client.get(ARCHIVE_URL, params=params)
            attempt += 1
            if response.status_code != HTTP_TOO_MANY_REQUESTS or attempt >= MAX_ATTEMPTS:
                return fetched_at, response
            header = response.headers.get("Retry-After", "")
            self._sleep(float(header) if header.isdigit() else BACKOFF_S * 2 ** (attempt - 1))


def interval_means(body: _HourlyResponse) -> pd.DataFrame:
    """Hourly means over [t, t+1h), labelled t, from Open-Meteo's end-labelled/instant values.

    Hours where any variable is missing are dropped; missing_hours() reports them.
    """
    for name, (_, unit, _) in VARIABLES.items():
        if body.hourly_units.get(name) != unit:
            got = body.hourly_units.get(name)
            raise WeatherDataError(f"{name}: expected unit {unit}, got {got}")
    labels = pd.DatetimeIndex(pd.to_datetime(body.hourly.time, utc=True))
    series = body.hourly.model_dump()
    if len(labels) > 1 and not (labels[1:] - labels[:-1] == HOUR).all():
        raise WeatherDataError("Open-Meteo hourly times are not contiguous")
    columns: dict[str, np.ndarray] = {}
    for name, (column, _, kind) in VARIABLES.items():
        raw = np.array([np.nan if v is None else v for v in series[name]], dtype="float64")
        # A mean labelled T covers [T-1h, T), so it belongs to the interval starting T-1h.
        values = raw[1:] if kind == "mean" else (raw[:-1] + raw[1:]) / 2
        columns[column] = values / 100 if column == "cloud_cover_frac" else values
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


def _year_chunks(start_utc: datetime, end_utc: datetime) -> Iterator[tuple[datetime, datetime]]:
    cursor = pd.Timestamp(start_utc)
    end = pd.Timestamp(end_utc)
    while cursor < end:
        next_year = pd.Timestamp(year=cursor.year + 1, month=1, day=1, tz="UTC")
        chunk_end = min(next_year, end)
        yield cursor.to_pydatetime(), chunk_end.to_pydatetime()
        cursor = chunk_end

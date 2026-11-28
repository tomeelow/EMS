"""Energy-Charts (Fraunhofer ISE) day-ahead prices: https://api.energy-charts.info/v2/price.

No registration. DE-LU prices are CC BY 4.0 from Bundesnetzagentur | SMARD.de; the license
text comes with every response and is stored with every row.
"""

import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Literal

import httpx
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from eis.core.time import require_utc
from eis.data.prices import (
    BIDDING_ZONE,
    EUR_PER_MWH_TO_EUR_PER_KWH,
    PriceDataError,
    check_spacing,
    price_spec,
    publication_time_utc,
    resolution_minutes,
)
from eis.data.store import FETCHED, ISSUED, TS, SourceSpec

BASE_URL = "https://api.energy-charts.info"
SERIES_ID = "day_ahead_price"
MAX_ATTEMPTS = 4
HTTP_TOO_MANY_REQUESTS = 429
BACKOFF_S = 5.0


class _Point(BaseModel):
    model_config = ConfigDict(extra="ignore")
    timestamp: datetime
    # Renamed from "values" so it isn't mistaken for pandas' .values.
    by_series: dict[str, float | None] = Field(alias="values")


class _PriceResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: Literal["2.0"]
    bidding_zone: str
    unit: Literal["EUR / MWh"]
    license: str
    data: list[_Point]


class EnergyChartsPrices:
    spec: SourceSpec = price_spec("energy_charts")

    def __init__(
        self,
        client: httpx.Client,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._clock = clock
        self._sleep = sleep

    def fetch(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        start_utc, end_utc = require_utc(start_utc), require_utc(end_utc)
        frames = [self._fetch_chunk(a, b) for a, b in _year_chunks(start_utc, end_utc)]
        frames = [f for f in frames if not f.empty]
        if not frames:
            return pd.DataFrame(columns=self.spec.columns)
        frame = pd.concat(frames, ignore_index=True)
        check_spacing(frame[TS], frame["resolution_minutes"])
        return frame

    def _fetch_chunk(self, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        params = {"bzn": BIDDING_ZONE, "start": _iso(start_utc), "end": _iso(end_utc)}
        fetched_at, response = self._get_with_retry(params)
        response.raise_for_status()
        body = _PriceResponse.model_validate_json(response.content)
        if body.bidding_zone != BIDDING_ZONE:
            raise PriceDataError(f"asked for {BIDDING_ZONE}, got {body.bidding_zone}")
        return _to_frame(body, fetched_at, start_utc, end_utc)

    def _get_with_retry(self, params: dict[str, str]) -> tuple[pd.Timestamp, httpx.Response]:
        attempt = 0
        while True:
            fetched_at = pd.Timestamp(require_utc(self._clock()))
            response = self._client.get(f"{BASE_URL}/v2/price", params=params)
            attempt += 1
            if response.status_code != HTTP_TOO_MANY_REQUESTS or attempt >= MAX_ATTEMPTS:
                return fetched_at, response
            self._sleep(_retry_after_s(response, attempt - 1))


def _to_frame(
    body: _PriceResponse, fetched_at: pd.Timestamp, start_utc: datetime, end_utc: datetime
) -> pd.DataFrame:
    points = [
        (pd.Timestamp(p.timestamp).tz_convert("UTC"), p.by_series[SERIES_ID])
        for p in body.data
        if p.by_series.get(SERIES_ID) is not None
    ]
    ts = pd.Series([t for t, _ in points], dtype="datetime64[ns, UTC]")
    keep = (ts >= pd.Timestamp(start_utc)) & (ts < pd.Timestamp(end_utc))  # API end is inclusive
    ts = ts[keep].reset_index(drop=True)
    eur_per_mwh = pd.Series([v for _, v in points], dtype="float64")[keep].reset_index(drop=True)
    frame = pd.DataFrame(
        {
            TS: ts,
            ISSUED: publication_time_utc(ts),
            FETCHED: fetched_at,
            "bidding_zone": BIDDING_ZONE,
            "spot_eur_per_kwh": eur_per_mwh * EUR_PER_MWH_TO_EUR_PER_KWH,
            "resolution_minutes": resolution_minutes(ts),
            "license_info": body.license,
        }
    )
    # Fetched within minutes of the auction: it was known when we got it, no later.
    frame[ISSUED] = frame[ISSUED].where(frame[ISSUED] <= fetched_at, fetched_at)
    return frame


def _retry_after_s(response: httpx.Response, attempt: int) -> float:
    header = response.headers.get("Retry-After", "")
    return float(header) if header.isdigit() else BACKOFF_S * 2**attempt


def _year_chunks(start_utc: datetime, end_utc: datetime) -> Iterator[tuple[datetime, datetime]]:
    """One request per calendar year: the API serves a year at once and rate-limits bursts."""
    cursor = pd.Timestamp(start_utc)
    end = pd.Timestamp(end_utc)
    while cursor < end:
        next_year = pd.Timestamp(year=cursor.year + 1, month=1, day=1, tz="UTC")
        chunk_end = min(next_year, end)
        yield cursor.to_pydatetime(), chunk_end.to_pydatetime()
        cursor = chunk_end


def _iso(ts: datetime) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%MZ")

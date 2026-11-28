import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest

from eis.data.energy_charts import EnergyChartsPrices
from eis.data.prices import PriceDataError, day_ahead
from eis.data.store import FETCHED, ISSUED, TS, RawStore

FIXTURES = Path(__file__).parent / "fixtures"
FETCHED_AT = datetime(2026, 11, 28, 18, 48, tzinfo=UTC)


def _utc(text: str) -> pd.Timestamp:
    return pd.Timestamp(text, tz="UTC")


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"energy_charts_v2_price_{name}.json").read_text())


def _adapter(
    body: dict[str, Any] | None = None,
    *,
    status: int = 200,
    seen: list[httpx.Request] | None = None,
    clock: datetime = FETCHED_AT,
) -> EnergyChartsPrices:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        payload: dict[str, Any] = (
            body if body is not None else {**_fixture("mtu_switch"), "data": []}
        )
        return httpx.Response(status, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return EnergyChartsPrices(client, clock=lambda: clock)


def _fetch_switch(**kwargs: Any) -> pd.DataFrame:
    adapter = _adapter(_fixture("mtu_switch"), **kwargs)
    return adapter.fetch(_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00"))


def test_mtu_switch_is_parsed_with_resolution_units_and_provenance() -> None:
    frame = _fetch_switch()
    assert len(frame) == 10  # the API's inclusive end point (00:00Z) is dropped
    assert frame["resolution_minutes"].tolist() == [60, 60] + [15] * 8
    assert frame[TS].iloc[2] == _utc("2025-09-30 22:00")  # local midnight, 1 Oct
    assert frame["spot_eur_per_kwh"].iloc[0] == pytest.approx(0.10163)
    assert set(frame["license_info"]) == {
        "CC BY 4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de"
    }
    assert (frame[FETCHED] == pd.Timestamp(FETCHED_AT)).all()


def test_prices_are_known_from_13_local_on_the_day_before() -> None:
    frame = _fetch_switch()
    # 30 Sep (CEST) delivery published 29 Sep 13:00 CEST; 1 Oct delivery published 30 Sep.
    assert frame[ISSUED].iloc[0] == _utc("2025-09-29 11:00")
    assert frame[ISSUED].iloc[2] == _utc("2025-09-30 11:00")


def test_publication_time_is_13_local_across_a_dst_change() -> None:
    adapter = _adapter(_fixture("dst_spring"))
    frame = adapter.fetch(_utc("2026-03-28 23:00").to_pydatetime(), _utc("2026-03-29 23:00"))
    march_29 = frame[TS] < _utc("2026-03-29 22:00")
    assert march_29.sum() == 92  # the 23-hour local day
    assert set(frame.loc[march_29, ISSUED]) == {_utc("2026-03-28 12:00")}  # 13:00 CET
    assert set(frame.loc[~march_29, ISSUED]) == {_utc("2026-03-29 11:00")}  # 13:00 CEST


def test_issued_at_never_after_fetch() -> None:
    early = datetime(2025, 9, 30, 10, 58, tzinfo=UTC)  # 12:58 CEST, just after the auction
    frame = _fetch_switch(clock=early)
    assert (frame[ISSUED] <= pd.Timestamp(early)).all()
    assert frame[ISSUED].iloc[2] == pd.Timestamp(early)


def test_unpublished_intervals_are_skipped() -> None:
    body = _fixture("mtu_switch")
    body["data"][-3]["values"]["day_ahead_price"] = None
    body["data"] = body["data"][:-2]  # ends on the null one: "not published yet"
    adapter = _adapter(body)
    frame = adapter.fetch(_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00"))
    assert len(frame) == 8


def test_a_gap_in_the_series_is_an_error() -> None:
    body = _fixture("mtu_switch")
    del body["data"][4]
    with pytest.raises(PriceDataError, match="not contiguous"):
        _adapter(body).fetch(_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00"))


@pytest.mark.parametrize(
    ("field", "value"),
    [("unit", "EUR / kWh"), ("schema_version", "3.0"), ("bidding_zone", "FR")],
)
def test_unexpected_response_shape_is_rejected(field: str, value: str) -> None:
    body = {**_fixture("mtu_switch"), field: value}
    with pytest.raises((PriceDataError, ValueError)):
        _adapter(body).fetch(_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00"))


def test_http_errors_propagate() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        _adapter(status=503).fetch(
            _utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00")
        )


def test_long_ranges_are_fetched_year_by_year() -> None:
    seen: list[httpx.Request] = []
    _adapter(seen=seen).fetch(
        _utc("2024-03-15 00:00").to_pydatetime(), _utc("2026-02-10 00:00").to_pydatetime()
    )
    bounds = [(r.url.params["start"], r.url.params["end"]) for r in seen]
    assert bounds == [
        ("2024-03-15T00:00Z", "2025-01-01T00:00Z"),
        ("2025-01-01T00:00Z", "2026-01-01T00:00Z"),
        ("2026-01-01T00:00Z", "2026-02-10T00:00Z"),
    ]
    assert all(r.url.params["bzn"] == "DE-LU" for r in seen)


def test_rate_limit_is_retried_with_backoff() -> None:
    responses = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429),
        httpx.Response(200, json=_fixture("mtu_switch")),
    ]
    slept: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(lambda _: responses.pop(0)))
    adapter = EnergyChartsPrices(client, clock=lambda: FETCHED_AT, sleep=slept.append)
    frame = adapter.fetch(_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00"))
    assert len(frame) == 10
    assert slept == [7.0, 10.0]  # Retry-After honoured, then exponential backoff


def test_persistent_rate_limit_gives_up() -> None:
    slept: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(429)))
    adapter = EnergyChartsPrices(client, clock=lambda: FETCHED_AT, sleep=slept.append)
    with pytest.raises(httpx.HTTPStatusError, match="429"):
        adapter.fetch(_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00"))
    assert len(slept) == 3


def test_next_day_prices_are_invisible_before_publication(tmp_path: Path) -> None:
    adapter = _adapter(_fixture("mtu_switch"))
    store = RawStore(tmp_path)
    store.write(adapter.spec, _fetch_switch())
    window = (_utc("2025-09-30 20:00").to_pydatetime(), _utc("2025-10-01 00:00").to_pydatetime())

    before = day_ahead(store, adapter.spec, *window, as_of=_utc("2025-09-30 10:59"))
    assert before[TS].max() == _utc("2025-09-30 21:45")  # only 30 Sep, as quarter hours
    assert len(before) == 8

    after = day_ahead(store, adapter.spec, *window, as_of=_utc("2025-09-30 11:00"))
    assert len(after) == 16
    assert (after[TS].diff().dropna() == pd.Timedelta(minutes=15)).all()

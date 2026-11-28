from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from eis.core.time import STEP, TimeGrid, kw_to_kwh, require_utc


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 3, 29), 92),  # spring forward: 23h local day
        (date(2026, 10, 25), 100),  # fall back: 25h local day
        (date(2026, 6, 15), 96),
    ],
)
def test_local_day_interval_count_handles_dst(day: date, expected: int) -> None:
    grid = TimeGrid.for_local_day(day)
    assert grid.n_steps == expected
    assert len(grid.index()) == expected


def test_index_is_utc_and_interval_start_labelled() -> None:
    grid = TimeGrid(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 1, tzinfo=UTC))
    idx = grid.index()
    assert str(idx.tz) == "UTC"
    assert idx[0] == grid.start_utc
    assert idx[-1] == grid.end_utc - STEP


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (
            datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None),
            datetime(2026, 1, 2, tzinfo=UTC).replace(tzinfo=None),
        ),
        (datetime(2026, 1, 1, 0, 7, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)),
        (datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)),
    ],
)
def test_rejects_naive_misaligned_or_empty(start: datetime, end: datetime) -> None:
    with pytest.raises(ValueError, match=r"UTC|15-min grid|non-empty"):
        TimeGrid(start, end)


@given(st.integers(min_value=0, max_value=10_000), st.integers(min_value=1, max_value=5_000))
def test_index_length_matches_duration(offset_steps: int, n: int) -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC) + offset_steps * STEP
    grid = TimeGrid(start, start + n * STEP)
    idx = grid.index()
    assert grid.n_steps == n == len(idx)
    assert (idx[1:] - idx[:-1] == STEP).all()


def test_kw_to_kwh_uses_quarter_hour() -> None:
    assert kw_to_kwh(4.0) == pytest.approx(1.0)


@pytest.mark.parametrize(
    "tz",
    [timezone(timedelta(hours=1)), ZoneInfo("Europe/Berlin"), ZoneInfo("Europe/London")],
)
def test_require_utc_rejects_non_utc_zones_even_with_zero_offset(tz: tzinfo) -> None:
    # Europe/London is UTC+0 in January; it still isn't UTC.
    with pytest.raises(ValueError, match="UTC"):
        require_utc(datetime(2026, 1, 15, 12, tzinfo=tz))


@pytest.mark.parametrize("tz", [UTC, ZoneInfo("UTC"), ZoneInfo("Etc/UTC")])
def test_require_utc_accepts_utc_spellings(tz: tzinfo) -> None:
    assert require_utc(datetime(2026, 1, 15, 12, tzinfo=tz)).tzinfo is UTC

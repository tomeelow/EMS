"""Calendar features follow the local day of the interval start, through DST and holidays."""

import itertools
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from eis.core.calendar import (
    CALENDAR_COLUMNS,
    DAY_TYPE,
    IS_HOLIDAY,
    MINUTE_OF_DAY,
    WPUQ_REGION,
    CalendarRegion,
    DayType,
    calendar_features,
    public_holidays,
)
from eis.core.config import load_config
from eis.core.time import TimeGrid

BERLIN = CalendarRegion(ZoneInfo("Europe/Berlin"), "DE", "BE")
BAVARIA = CalendarRegion(ZoneInfo("Europe/Berlin"), "DE", "BY")
BASQUE = CalendarRegion(ZoneInfo("Europe/Madrid"), "ES", "PV")


def _day(day: date, region: CalendarRegion = BERLIN) -> pd.DataFrame:
    return calendar_features(TimeGrid.for_local_day(day, region.tz).index(), region)


@pytest.mark.parametrize(
    ("day", "holiday"),
    [
        (date(2026, 3, 8), True),  # Frauentag: Berlin only, since 2019
        (date(2025, 5, 8), True),  # 80th anniversary of VE Day: Berlin, 2025 only
        (date(2026, 5, 8), False),
        (date(2026, 4, 3), True),  # Good Friday
        (date(2026, 10, 3), True),  # Day of German Unity
        (date(2026, 6, 4), False),  # Corpus Christi is not a holiday in Berlin
        (date(2026, 10, 31), False),  # Reformation Day: Brandenburg, not Berlin
        (date(2026, 12, 24), False),
    ],
)
def test_known_berlin_holidays(day: date, holiday: bool) -> None:
    features = _day(day)
    assert features[IS_HOLIDAY].all() == holiday
    assert features[IS_HOLIDAY].any() == holiday


def test_holidays_depend_on_the_bundesland() -> None:
    corpus_christi = date(2026, 6, 4)
    assert corpus_christi in public_holidays(BAVARIA, corpus_christi, corpus_christi)
    assert corpus_christi not in public_holidays(BERLIN, corpus_christi, corpus_christi)
    assert date(2019, 10, 31) in public_holidays(WPUQ_REGION, date(2019, 1, 1), date(2019, 12, 31))


def test_spanish_holidays_for_basque_training_homes() -> None:
    santiago = date(2019, 7, 25)
    assert _day(santiago, BASQUE)[IS_HOLIDAY].all()
    assert not _day(santiago)[IS_HOLIDAY].any()


def test_a_holiday_starts_at_local_midnight_not_utc_midnight() -> None:
    ts = pd.DatetimeIndex(["2026-10-02 21:45", "2026-10-02 22:00", "2026-10-03 21:45"], tz="UTC")
    assert calendar_features(ts, BERLIN)[IS_HOLIDAY].tolist() == [False, True, True]


@pytest.mark.parametrize(
    ("day", "n", "first_jump"),
    [(date(2026, 3, 29), 92, (105, 180)), (date(2026, 10, 25), 100, (165, 120))],
)
def test_dst_days_jump_or_repeat_minute_of_day(
    day: date, n: int, first_jump: tuple[int, int]
) -> None:
    minutes = _day(day)[MINUTE_OF_DAY].tolist()
    assert len(minutes) == n
    steps = [(a, b) for a, b in itertools.pairwise(minutes) if b - a != 15]
    assert steps == [first_jump]
    assert (minutes[0], minutes[-1]) == (0, 1425)


@pytest.mark.parametrize(
    ("day", "day_type"),
    [
        (date(2026, 11, 27), DayType.WORKDAY),  # Friday
        (date(2026, 11, 28), DayType.SATURDAY),
        (date(2026, 11, 29), DayType.SUNDAY_OR_HOLIDAY),
        (date(2026, 4, 6), DayType.SUNDAY_OR_HOLIDAY),  # Easter Monday
        (date(2026, 12, 24), DayType.SATURDAY),  # Thursday, Christmas Eve
        (date(2026, 12, 31), DayType.SATURDAY),
        (date(2028, 12, 24), DayType.SUNDAY_OR_HOLIDAY),  # a Sunday stays a Sunday
    ],
)
def test_day_types(day: date, day_type: DayType) -> None:
    assert set(_day(day)[DAY_TYPE]) == {day_type}


def test_backtest_window_has_one_row_per_interval() -> None:
    grid = pd.date_range("2025-11-01", "2026-11-01", freq="15min", inclusive="left", tz="UTC")
    features = calendar_features(grid, BERLIN)
    assert list(features.columns) == list(CALENDAR_COLUMNS)
    assert features.index.equals(grid)
    assert not features.isna().any().any()
    local_day = grid.tz_convert("Europe/Berlin").normalize()
    days_off = features[IS_HOLIDAY].groupby(local_day).all()
    assert days_off.sum() == 10  # Dec 25, 26, Jan 1, Mar 8, Good Friday ... Oct 3


def test_the_default_site_maps_to_its_bundesland() -> None:
    site = load_config(Path("configs/house.default.toml")).site
    assert CalendarRegion.for_site(site) == BERLIN


def test_bad_inputs_are_rejected() -> None:
    with pytest.raises(ValueError, match="subdivision"):
        CalendarRegion(ZoneInfo("Europe/Berlin"), "DE", "PV")
    with pytest.raises(ValueError, match="UTC"):
        calendar_features(pd.DatetimeIndex(["2026-01-01"]), BERLIN)
    assert calendar_features(pd.DatetimeIndex([], tz="UTC"), BERLIN).empty

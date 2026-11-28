from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from eis.core.config import TariffConfig, load_config
from eis.core.tariff import TariffError, retail_prices

DEFAULT = Path(__file__).resolve().parents[2] / "configs" / "house.default.toml"


def _period(start: date, end: date, grid_fee: float) -> dict[str, Any]:
    return {
        "valid_from": start,
        "valid_until": end,
        "grid_fee_eur_per_kwh": grid_fee,
        "concession_fee_eur_per_kwh": 0.02,
        "electricity_tax_eur_per_kwh": 0.02,
        "chp_levy_eur_per_kwh": 0.0,
        "offshore_levy_eur_per_kwh": 0.0,
        "special_grid_use_levy_eur_per_kwh": 0.0,
        "supplier_markup_eur_per_kwh": 0.01,
        "vat_frac": 0.19,
    }


# Adders: 0.15 net in 2025 and 0.13 net in 2026.
TARIFF = TariffConfig.model_validate(
    {
        "periods": [
            _period(date(2025, 1, 1), date(2026, 1, 1), grid_fee=0.10),
            _period(date(2026, 1, 1), date(2027, 1, 1), grid_fee=0.08),
        ],
        "feed_in_eur_per_kwh": 0.08,
        "no_feed_in_at_negative_spot": True,
    }
)


def _ts(*stamps: str) -> pd.DatetimeIndex:
    return pd.DatetimeIndex([pd.Timestamp(s, tz="UTC") for s in stamps])


@pytest.mark.parametrize(
    ("spot", "import_price", "export_price"),
    [
        (0.10, (0.10 + 0.15) * 1.19, 0.08),  # 0.2975
        (0.0, 0.15 * 1.19, 0.08),  # zero is not negative: feed-in is still paid
        (-0.05, 0.10 * 1.19, 0.0),  # § 51 EEG: no feed-in at negative spot
        (-0.40, -0.25 * 1.19, 0.0),  # deep negative spot: paid to import
    ],
)
def test_hand_computed_prices(spot: float, import_price: float, export_price: float) -> None:
    got = retail_prices(_ts("2025-06-01 10:00"), [spot], TARIFF)
    assert got.import_eur_per_kwh[0] == pytest.approx(import_price)
    assert got.export_eur_per_kwh[0] == export_price


def test_period_follows_the_local_day_not_the_utc_day() -> None:
    # 23:45 local on New Year's Eve, then 00:00 local on 1 January (still 2025 in UTC).
    got = retail_prices(_ts("2025-12-31 22:45", "2025-12-31 23:00"), [0.1, 0.1], TARIFF)
    assert got.import_eur_per_kwh == pytest.approx([0.25 * 1.19, 0.23 * 1.19])


def test_feed_in_can_be_paid_at_negative_spot_when_the_rule_is_off() -> None:
    tariff = TARIFF.model_copy(update={"no_feed_in_at_negative_spot": False})
    got = retail_prices(_ts("2025-06-01 10:00"), [-0.05], tariff)
    assert got.export_eur_per_kwh[0] == 0.08


def test_default_config_hand_check_for_2026() -> None:
    tariff = load_config(DEFAULT).tariff
    got = retail_prices(_ts("2026-06-01 10:00"), [0.10], tariff)
    # 7.46 + 2.39 + 2.05 + 0.446 + 0.941 + 1.559 + 1.5 = 16.346 ct net
    assert got.import_eur_per_kwh[0] == pytest.approx((0.10 + 0.16346) * 1.19)
    assert got.export_eur_per_kwh[0] == 0.0786


def test_default_config_prices_every_quarter_hour_of_the_backtest_window() -> None:
    ts = pd.date_range(
        "2025-11-01", "2026-11-01", freq="15min", inclusive="left", tz="Europe/Berlin"
    )
    utc = ts.tz_convert("UTC")
    got = retail_prices(utc, np.zeros(len(utc)), load_config(DEFAULT).tariff)
    assert len(got.import_eur_per_kwh) == 35_040
    assert np.isfinite(got.import_eur_per_kwh).all()


def test_days_outside_every_period_fail_loudly() -> None:
    with pytest.raises(TariffError, match="2027-01-01"):
        retail_prices(_ts("2026-12-31 22:45", "2026-12-31 23:00"), [0.1, 0.1], TARIFF)


@pytest.mark.parametrize(
    ("ts", "spot", "message"),
    [
        (_ts("2025-06-01 10:00"), [0.1, 0.2], "shape"),
        (_ts("2025-06-01 10:00"), [float("nan")], "finite"),
        (pd.DatetimeIndex([pd.Timestamp("2025-06-01 10:00")]), [0.1], "UTC"),
    ],
)
def test_bad_inputs_are_rejected(ts: pd.DatetimeIndex, spot: list[float], message: str) -> None:
    with pytest.raises(TariffError, match=message):
        retail_prices(ts, spot, TARIFF)


@pytest.mark.parametrize(
    "periods",
    [
        [],
        [_period(date(2025, 1, 1), date(2025, 1, 1), 0.1)],
        [
            _period(date(2025, 1, 1), date(2025, 7, 1), 0.1),
            _period(date(2025, 8, 1), date(2026, 1, 1), 0.1),
        ],
        [
            _period(date(2025, 1, 1), date(2025, 9, 1), 0.1),
            _period(date(2025, 7, 1), date(2026, 1, 1), 0.1),
        ],
        [
            _period(date(2026, 1, 1), date(2027, 1, 1), 0.1),
            _period(date(2025, 1, 1), date(2026, 1, 1), 0.1),
        ],
    ],
    ids=["none", "empty", "gap", "overlap", "unordered"],
)
def test_period_schedules_must_be_contiguous(periods: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        TariffConfig.model_validate(
            {"periods": periods, "feed_in_eur_per_kwh": 0.08, "no_feed_in_at_negative_spot": True}
        )


@given(
    spots=st.lists(
        st.floats(min_value=-0.5, max_value=1.0, allow_nan=False), min_size=1, max_size=50
    )
)
def test_import_moves_with_spot_times_vat_and_export_is_feed_in_or_zero(spots: list[float]) -> None:
    ts = pd.date_range("2025-03-01", periods=len(spots), freq="15min", tz="UTC")
    got = retail_prices(ts, spots, TARIFF)
    spot = np.asarray(spots)
    assert got.import_eur_per_kwh == pytest.approx((spot + 0.15) * 1.19)
    assert set(got.export_eur_per_kwh.tolist()) <= {0.0, 0.08}
    assert ((got.export_eur_per_kwh == 0.0) == (spot < 0.0)).all()

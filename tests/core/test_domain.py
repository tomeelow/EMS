import math
from datetime import UTC, datetime, timedelta

import pytest

from eis.core.domain import HouseState, Limits, Setpoint

TS = datetime(2026, 1, 1, tzinfo=UTC)
LIMITS = {
    "battery_capacity_kwh": 10.0,
    "battery_max_charge_kw": 5.0,
    "battery_max_discharge_kw": 5.0,
    "soc_min_frac": 0.1,
    "soc_max_frac": 1.0,
    "grid_max_import_kw": 30.0,
    "grid_max_export_kw": 7.0,
}


@pytest.mark.parametrize(
    ("battery_kw", "curtail"), [(math.nan, 0.0), (math.inf, 0.0), (1.0, -0.1), (1.0, 1.5)]
)
def test_setpoint_rejects_nonsense(battery_kw: float, curtail: float) -> None:
    with pytest.raises(ValueError, match=r"battery_kw|pv_curtail_frac"):
        Setpoint(battery_kw, curtail)


def test_house_state_requires_grid_aligned_utc_and_valid_soc() -> None:
    with pytest.raises(ValueError, match="15-min grid"):
        HouseState(TS + timedelta(minutes=7), 0.5)
    with pytest.raises(ValueError, match="soc_frac"):
        HouseState(TS, 1.2)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("battery_capacity_kwh", -1.0, "battery_capacity_kwh"),
        ("battery_max_charge_kw", math.nan, "battery_max_charge_kw"),
        ("grid_max_export_kw", -0.5, "grid_max_export_kw"),
        ("soc_min_frac", 1.0, "below"),
        ("soc_max_frac", 1.2, "soc_max_frac"),
    ],
)
def test_limits_reject_inconsistent_values(field: str, value: float, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Limits(**{**LIMITS, field: value})

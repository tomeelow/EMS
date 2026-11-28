from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from eis.core.config import HouseConfig, load_config

DEFAULT = Path(__file__).resolve().parents[2] / "configs" / "house.default.toml"


def _default_dict() -> dict[str, Any]:
    return load_config(DEFAULT).model_dump()


def test_default_config_loads_and_round_trips() -> None:
    cfg = load_config(DEFAULT)
    assert HouseConfig.model_validate(cfg.model_dump()) == cfg


def test_limits_mirror_battery_and_grid() -> None:
    cfg = load_config(DEFAULT)
    assert cfg.limits.battery_capacity_kwh == cfg.battery.capacity_kwh
    assert cfg.limits.grid_max_export_kw == cfg.grid.max_export_kw


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("battery", "soc_min_frac", 0.9),  # above initial_soc_frac
        ("battery", "soc_max_frac", 0.05),  # below soc_min_frac
        ("battery", "capacity_kwh", -1.0),
        ("battery", "charge_efficiency_frac", 1.2),
        ("pv", "tilt_deg", 120.0),
        ("site", "latitude_deg", 95.0),
        ("tariff", "feed_in_eur_per_kwh", -0.01),
        ("site", "bundesland", "XX"),
        ("site", "bidding_zone", "FR"),
    ],
)
def test_invalid_values_rejected(section: str, key: str, value: float | str) -> None:
    raw = _default_dict()
    raw[section][key] = value
    with pytest.raises(ValidationError):
        HouseConfig.model_validate(raw)


def test_unknown_keys_rejected() -> None:
    raw = _default_dict()
    raw["battery"]["capacity_kw"] = 10.0
    with pytest.raises(ValidationError, match="capacity_kw"):
        HouseConfig.model_validate(raw)


def test_config_is_immutable() -> None:
    cfg = load_config(DEFAULT)
    with pytest.raises(ValidationError):
        cfg.battery.capacity_kwh = 1.0

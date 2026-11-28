import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn

from eis.core.time import is_aligned, require_utc


def _require_aligned_utc(ts: datetime) -> None:
    require_utc(ts)
    if not is_aligned(ts):
        raise ValueError(f"timestamp must sit on the 15-min grid: {ts.isoformat()}")


def _require_frac(name: str, value: float) -> None:
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} must be in [0, 1], got {value}")


def _require_positive(name: str, value: float) -> None:
    if not (math.isfinite(value) and value > 0.0):
        raise ValueError(f"{name} must be finite and > 0, got {value}")


@dataclass(frozen=True, slots=True)
class Setpoint:
    """What a controller asks for over one 15-min interval. battery_kw > 0 charges."""

    battery_kw: float
    pv_curtail_frac: float = 0.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.battery_kw):
            raise ValueError(f"battery_kw must be finite, got {self.battery_kw}")
        _require_frac("pv_curtail_frac", self.pv_curtail_frac)


@dataclass(frozen=True, slots=True)
class HouseState:
    ts_utc: datetime
    soc_frac: float

    def __post_init__(self) -> None:
        _require_aligned_utc(self.ts_utc)
        _require_frac("soc_frac", self.soc_frac)


@dataclass(frozen=True, slots=True)
class Limits:
    battery_capacity_kwh: float
    battery_max_charge_kw: float
    battery_max_discharge_kw: float
    soc_min_frac: float
    soc_max_frac: float
    grid_max_import_kw: float
    grid_max_export_kw: float

    def __post_init__(self) -> None:
        for name in (
            "battery_capacity_kwh",
            "battery_max_charge_kw",
            "battery_max_discharge_kw",
            "grid_max_import_kw",
        ):
            _require_positive(name, getattr(self, name))
        if not (math.isfinite(self.grid_max_export_kw) and self.grid_max_export_kw >= 0.0):
            raise ValueError(
                f"grid_max_export_kw must be finite and >= 0, got {self.grid_max_export_kw}"
            )
        _require_frac("soc_min_frac", self.soc_min_frac)
        _require_frac("soc_max_frac", self.soc_max_frac)
        if self.soc_min_frac >= self.soc_max_frac:
            raise ValueError("soc_min_frac must be below soc_max_frac")


class ValidatedSetpoint:
    """A Setpoint that passed eis.safety.validate() for one interval.

    Only eis.safety may construct it (tests/test_constructor_guard.py). It is immutable and not
    a dataclass, so neither attribute assignment nor dataclasses.replace() can forge a copy.
    """

    __slots__ = ("_setpoint", "_ts_utc")
    _setpoint: Setpoint
    _ts_utc: datetime

    def __init__(self, setpoint: Setpoint, ts_utc: datetime) -> None:
        _require_aligned_utc(ts_utc)
        object.__setattr__(self, "_setpoint", setpoint)
        object.__setattr__(self, "_ts_utc", ts_utc)

    def __setattr__(self, name: str, value: Any) -> NoReturn:
        raise AttributeError(f"ValidatedSetpoint is immutable; cannot set {name}")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"ValidatedSetpoint is immutable; cannot delete {name}")

    @property
    def setpoint(self) -> Setpoint:
        return self._setpoint

    @property
    def ts_utc(self) -> datetime:
        return self._ts_utc

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ValidatedSetpoint):
            return NotImplemented
        return (self._setpoint, self._ts_utc) == (other._setpoint, other._ts_utc)

    def __hash__(self) -> int:
        return hash((self._setpoint, self._ts_utc))

    def __repr__(self) -> str:
        return f"ValidatedSetpoint({self._setpoint!r}, {self._ts_utc.isoformat()})"

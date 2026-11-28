from dataclasses import dataclass
from datetime import datetime

from eis.core.time import is_aligned, require_utc


@dataclass(frozen=True, slots=True)
class Setpoint:
    """What a controller asks for over one 15-min interval. battery_kw > 0 charges."""

    battery_kw: float
    pv_curtail_frac: float = 0.0


@dataclass(frozen=True, slots=True)
class HouseState:
    ts_utc: datetime
    soc_frac: float

    def __post_init__(self) -> None:
        require_utc(self.ts_utc)
        if not 0.0 <= self.soc_frac <= 1.0:
            raise ValueError(f"soc_frac out of [0, 1]: {self.soc_frac}")


@dataclass(frozen=True, slots=True)
class Limits:
    battery_capacity_kwh: float
    battery_max_charge_kw: float
    battery_max_discharge_kw: float
    soc_min_frac: float
    soc_max_frac: float
    grid_max_import_kw: float
    grid_max_export_kw: float


class ValidatedSetpoint:
    """A Setpoint that passed eis.safety.validate() for one interval.

    Only eis.safety may construct it (tests/test_constructor_guard.py). Not a dataclass, so
    dataclasses.replace() can't be used to forge a modified copy.
    """

    __slots__ = ("_setpoint", "_ts_utc")

    def __init__(self, setpoint: Setpoint, ts_utc: datetime) -> None:
        require_utc(ts_utc)
        if not is_aligned(ts_utc):
            raise ValueError("ts_utc must sit on the 15-min grid")
        self._setpoint = setpoint
        self._ts_utc = ts_utc

    @property
    def setpoint(self) -> Setpoint:
        return self._setpoint

    @property
    def ts_utc(self) -> datetime:
        return self._ts_utc

    def __repr__(self) -> str:
        return f"ValidatedSetpoint({self._setpoint!r}, {self._ts_utc.isoformat()})"

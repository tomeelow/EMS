import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eis.core.domain import Limits

Frac = Annotated[float, Field(ge=0.0, le=1.0)]
Positive = Annotated[float, Field(gt=0.0)]
NonNegative = Annotated[float, Field(ge=0.0)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ISO 3166-2:DE subdivision codes, as the `holidays` package expects them.
Bundesland = Literal[
    "BB", "BE", "BW", "BY", "HB", "HE", "HH", "MV", "NI", "NW", "RP", "SH", "SL", "SN", "ST", "TH"
]


class SiteConfig(_Frozen):
    """The local time zone is fixed (eis.core.time.LOCAL_TZ) because the market is (D-001)."""

    name: str
    latitude_deg: Annotated[float, Field(ge=-90.0, le=90.0)]
    longitude_deg: Annotated[float, Field(ge=-180.0, le=180.0)]
    altitude_m: float = 0.0
    bundesland: Bundesland
    bidding_zone: Literal["DE-LU"] = "DE-LU"


class PVConfig(_Frozen):
    capacity_kwp: Positive
    tilt_deg: Annotated[float, Field(ge=0.0, le=90.0)]
    azimuth_deg: Annotated[float, Field(ge=0.0, lt=360.0, description="180 = south")]
    inverter_ac_kw: Positive
    system_losses_frac: Frac


class BatteryConfig(_Frozen):
    capacity_kwh: Positive
    max_charge_kw: Positive
    max_discharge_kw: Positive
    charge_efficiency_frac: Annotated[float, Field(gt=0.0, le=1.0)]
    discharge_efficiency_frac: Annotated[float, Field(gt=0.0, le=1.0)]
    soc_min_frac: Frac
    soc_max_frac: Frac
    initial_soc_frac: Frac
    self_discharge_frac_per_day: Frac = 0.0
    degradation_cost_eur_per_kwh: NonNegative = 0.0

    @model_validator(mode="after")
    def _soc_bounds_ordered(self) -> Self:
        if self.soc_min_frac >= self.soc_max_frac:
            raise ValueError("soc_min_frac must be below soc_max_frac")
        if not self.soc_min_frac <= self.initial_soc_frac <= self.soc_max_frac:
            raise ValueError("initial_soc_frac must lie within [soc_min_frac, soc_max_frac]")
        return self


class GridConfig(_Frozen):
    max_import_kw: Positive
    max_export_kw: NonNegative


class TariffConfig(_Frozen):
    """Retail import = (spot + grid fee + levies) * (1 + VAT). Parameters are open decision O-5."""

    grid_fee_eur_per_kwh: NonNegative
    levies_eur_per_kwh: NonNegative
    vat_frac: Frac
    feed_in_eur_per_kwh: NonNegative
    no_feed_in_at_negative_spot: bool


class LoadConfig(_Frozen):
    annual_kwh: Positive


class HouseConfig(_Frozen):
    seed: Annotated[int, Field(ge=0)]
    site: SiteConfig
    pv: PVConfig
    battery: BatteryConfig
    grid: GridConfig
    tariff: TariffConfig
    load: LoadConfig

    @property
    def limits(self) -> Limits:
        return Limits(
            battery_capacity_kwh=self.battery.capacity_kwh,
            battery_max_charge_kw=self.battery.max_charge_kw,
            battery_max_discharge_kw=self.battery.max_discharge_kw,
            soc_min_frac=self.battery.soc_min_frac,
            soc_max_frac=self.battery.soc_max_frac,
            grid_max_import_kw=self.grid.max_import_kw,
            grid_max_export_kw=self.grid.max_export_kw,
        )


def load_config(path: Path) -> HouseConfig:
    with path.open("rb") as f:
        return HouseConfig.model_validate(tomllib.load(f))

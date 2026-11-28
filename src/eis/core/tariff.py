"""What the household pays and earns per kWh, derived from day-ahead spot.

Lives in core because the optimizer and the cost accounting must price energy identically,
and neither may import the other.
"""

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
import pandas as pd

from eis.core.config import TariffConfig
from eis.core.time import LOCAL_TZ

FloatArray = npt.NDArray[np.float64]


class TariffError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RetailPrices:
    import_eur_per_kwh: FloatArray
    export_eur_per_kwh: FloatArray


def retail_prices(
    ts_utc: pd.DatetimeIndex, spot_eur_per_kwh: npt.ArrayLike, tariff: TariffConfig
) -> RetailPrices:
    """Import and export price for each interval starting at ts_utc.

    Each interval is priced by the tariff period of its local start day. VAT applies to the whole
    import price, so a negative spot passes through to a lower, possibly negative, import price.
    """
    spot = np.asarray(spot_eur_per_kwh, dtype=np.float64)
    if spot.shape != (len(ts_utc),):
        raise TariffError(f"spot has shape {spot.shape}, expected ({len(ts_utc)},)")
    if not np.isfinite(spot).all():
        raise TariffError("spot prices must be finite")
    if ts_utc.tz is None or str(ts_utc.tz) != "UTC":
        raise TariffError(f"timestamps must be tz-aware UTC, got {ts_utc.tz}")

    local_days = ts_utc.tz_convert(LOCAL_TZ).normalize().tz_localize(None)
    adder_net = np.full(len(ts_utc), np.nan)
    vat = np.full(len(ts_utc), np.nan)
    for period in tariff.periods:
        inside = (local_days >= pd.Timestamp(period.valid_from)) & (
            local_days < pd.Timestamp(period.valid_until)
        )
        adder_net[inside] = period.adder_net_eur_per_kwh
        vat[inside] = period.vat_frac
    uncovered = np.isnan(adder_net)
    if uncovered.any():
        day = local_days[uncovered][0].date()
        raise TariffError(f"no tariff period covers local day {day}; extend tariff.periods")

    import_eur_per_kwh = (spot + adder_net) * (1.0 + vat)
    export_eur_per_kwh = np.full(len(ts_utc), tariff.feed_in_eur_per_kwh)
    if tariff.no_feed_in_at_negative_spot:
        # § 51 EEG: no payment for any interval with a negative spot price.
        export_eur_per_kwh[spot < 0.0] = 0.0
    return RetailPrices(import_eur_per_kwh, export_eur_per_kwh)

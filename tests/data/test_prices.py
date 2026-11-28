import pandas as pd

from eis.data.prices import to_quarter_hours
from eis.data.store import TS


def test_hourly_rows_expand_to_four_quarters_and_quarters_stay() -> None:
    frame = pd.DataFrame(
        {
            TS: pd.to_datetime(["2025-09-30 21:00", "2025-09-30 22:00"], utc=True),
            "spot_eur_per_kwh": [0.09, 0.10],
            "resolution_minutes": [60, 15],
        }
    )
    out = to_quarter_hours(frame)
    assert out[TS].dt.strftime("%H:%M").tolist() == ["21:00", "21:15", "21:30", "21:45", "22:00"]
    assert out["spot_eur_per_kwh"].tolist() == [0.09] * 4 + [0.10]

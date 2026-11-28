"""WPuQ: only plain household feeds, in kW, labelled by interval start, without outages."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from eis.data.households import HOUSEHOLD_ID, LOAD_KW, Dataset, dataset_dir
from eis.data.store import TS
from eis.data.wpuq import QualityLimits, build_from, household_keys, read_feed

START = pd.Timestamp("2019-01-01", tz="UTC")


def _feed(power_w: list[float], start: pd.Timestamp = START) -> pd.DataFrame:
    index = pd.date_range(start, periods=len(power_w), freq="15min")
    seconds = (index - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)
    return pd.DataFrame({"P_TOT": power_w, "Q_TOT": 0.0}, index=pd.Index(seconds, name="index"))


def _year_file(path: Path, power_w: list[float], start: pd.Timestamp = START) -> Path:
    feeds = {
        "/NO_PV/SFH1/HOUSEHOLD": _feed(power_w, start),
        "/NO_PV/SFH1/HEATPUMP": _feed([2000.0] * len(power_w), start),
        "/WITH_PV/SFH2/HOUSEHOLD": _feed([-500.0] * len(power_w), start),
        "/MISC/ES1/TRANSFORMER": _feed([9000.0] * len(power_w), start),
    }
    for key, frame in feeds.items():
        frame.to_hdf(path, key=key, format="table", mode="a")
    return path


def test_only_household_feeds_of_homes_without_pv_are_read(tmp_path: Path) -> None:
    path = _year_file(tmp_path / "2019.hdf5", [300.0] * 4)
    assert household_keys(path) == ["/NO_PV/SFH1/HOUSEHOLD"]


def test_feed_becomes_kw_at_interval_start_without_gaps_or_outages(tmp_path: Path) -> None:
    path = _year_file(tmp_path / "2019.hdf5", [300.0, np.nan, 0.0, 1250.0])
    loads = read_feed(path, "/NO_PV/SFH1/HOUSEHOLD")
    assert loads[HOUSEHOLD_ID].unique().tolist() == ["wpuq-SFH1"]
    assert loads[TS].tolist() == [START, START + pd.Timedelta(minutes=45)]
    assert loads[LOAD_KW].tolist() == pytest.approx([0.3, 1.25])


def test_build_joins_years_and_drops_short_homes(tmp_path: Path) -> None:
    days = 2
    first = _year_file(tmp_path / "2019.hdf5", [400.0] * 96 * days)
    second = _year_file(
        tmp_path / "2020.hdf5", [400.0] * 96 * days, start=pd.Timestamp("2020-01-01", tz="UTC")
    )
    report = build_from([first, second], tmp_path, QualityLimits(min_valid_days=2 * days))
    assert (report.kept, report.rows, report.rejected) == (1, 96 * 2 * days, {})
    stored = pd.read_parquet(dataset_dir(tmp_path, Dataset.WPUQ))
    assert stored[TS].is_monotonic_increasing
    with pytest.raises(ValueError, match="no wpuq household"):
        build_from([first], tmp_path, QualityLimits(min_valid_days=2 * days))

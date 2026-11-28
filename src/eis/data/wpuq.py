"""WPuQ (Zenodo 5642902, CC BY 4.0): 15-min household load of single-family homes near Hamelin.

Each home's HOUSEHOLD feed is metered separately from its heat pump, so it is plain household
load. Index values are Unix seconds that label the *start* of each 15-min mean: on sunny days
the PV inverters' output centres ~8.5 min before solar noon, against the 7.5 min expected for
start labels (P1.7 check). Homes classed WITH_PV are left out, because their HOUSEHOLD feed is
net of PV and goes negative. Rows with no reading, or a mean of exactly 0 W (a home always
draws standby power, so 0 W means an outage), are dropped.
"""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import httpx
import pandas as pd

from eis.data.households import (
    HOUSEHOLD_ID,
    LOAD_COLUMNS,
    LOAD_KW,
    Dataset,
    LoadPartWriter,
    household_id,
)
from eis.data.store import TS
from eis.data.zenodo import ZenodoFile, fetch

RECORD = 5642902
FILES = (
    ZenodoFile(RECORD, "2018_data_15min.hdf5", 470_832_656, "b155e0e6e6ee835612bd9b39100e6af8"),
    ZenodoFile(RECORD, "2019_data_15min.hdf5", 459_112_136, "f8971419fa5138c9e69be58a79e2e5a8"),
    ZenodoFile(RECORD, "2020_data_15min.hdf5", 447_784_216, "404468c09dd4cb467828144fce6378c2"),
)
HOUSEHOLD_PREFIX = "/NO_PV/"
HOUSEHOLD_FEED = "/HOUSEHOLD"
POWER_COLUMN = "P_TOT"
W_PER_KW = 1000.0
INTERVALS_PER_DAY = 96


@dataclass(frozen=True, slots=True)
class QualityLimits:
    min_valid_days: float = 365.0


def household_keys(path: Path) -> list[str]:
    with pd.HDFStore(path, mode="r") as store:
        return sorted(
            k for k in store if k.startswith(HOUSEHOLD_PREFIX) and k.endswith(HOUSEHOLD_FEED)
        )


def local_id(key: str) -> str:
    """``/NO_PV/SFH10/HOUSEHOLD`` → ``SFH10``."""
    return key.removeprefix(HOUSEHOLD_PREFIX).removesuffix(HOUSEHOLD_FEED)


def read_feed(path: Path, key: str) -> pd.DataFrame:
    """One home's valid 15-min rows from one yearly file, as long-format load."""
    feed = pd.read_hdf(path, key=key, columns=[POWER_COLUMN])
    if not isinstance(feed, pd.DataFrame):
        raise TypeError(f"{path}:{key} is not a table")
    power_w = feed[POWER_COLUMN]
    valid = power_w.notna() & (power_w > 0)
    start_utc = pd.to_datetime(feed.index[valid], unit="s", utc=True)
    return pd.DataFrame(
        {
            HOUSEHOLD_ID: household_id(Dataset.WPUQ, local_id(key)),
            TS: start_utc,
            LOAD_KW: power_w[valid].to_numpy(dtype="float64") / W_PER_KW,
        },
        columns=LOAD_COLUMNS,
    )


@dataclass(frozen=True, slots=True)
class BuildReport:
    kept: int
    rejected: dict[str, int]
    rows: int


def build(client: httpx.Client, root: Path, limits: QualityLimits | None = None) -> BuildReport:
    """Fetch the pinned files and process them."""
    raw_dir = root / "raw" / str(Dataset.WPUQ)
    paths = [fetch(client, f, raw_dir) for f in FILES]
    return build_from(paths, root, limits or QualityLimits())


def build_from(paths: list[Path], root: Path, limits: QualityLimits) -> BuildReport:
    """Write every home with at least ``min_valid_days`` of valid intervals over all files."""
    by_home: dict[str, list[pd.DataFrame]] = {}
    for path in paths:
        for key in household_keys(path):
            by_home.setdefault(local_id(key), []).append(read_feed(path, key))
    writer = LoadPartWriter(root, Dataset.WPUQ)
    rejected: Counter[str] = Counter()
    rows = 0
    for home in sorted(by_home):
        loads = pd.concat(by_home[home], ignore_index=True)
        if len(loads) / INTERVALS_PER_DAY < limits.min_valid_days:
            rejected["short"] += 1
            continue
        writer.add(loads)
        rows += len(loads)
    return BuildReport(kept=len(writer.commit()), rejected=dict(rejected), rows=rows)

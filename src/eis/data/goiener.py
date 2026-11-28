"""GoiEner smart-meter data (Zenodo 7362094, CC BY 4.0): hourly kWh of Basque/Navarran homes.

Timestamps are naive Europe/Madrid wall time that label the *end* of each hour: series run
from 01:00 to 00:00, and on spring-forward days the label 02:00, a local time that doesn't
exist, is imputed in every series. They are converted to interval-start UTC here, and the
labels that don't exist or are ambiguous in local time are dropped.

Only the imputed files from before (``imp-pre``) and after (``imp-post``) the Covid period
are used. Imputed rows are dropped, since they are not measurements. ``metadata.csv`` holds
location columns, which never leave this module.
"""

import io
import tarfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pandas as pd
import zstandard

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

RECORD = 7362094
METADATA = ZenodoFile(RECORD, "metadata.csv", 5_579_767, "1876a8fe4f0c22080e9c7936e1b0cfde")
ARCHIVES = (
    ZenodoFile(RECORD, "imp-pre.tzst", 791_622_311, "77d549a1dd9fec438505930750e712db"),
    ZenodoFile(RECORD, "imp-post.tzst", 508_168_212, "1ff85d89fee75da33756c6b7bdbf7a7e"),
)
LOCAL_TZ = "Europe/Madrid"
HOUSEHOLD_CNAE = "9820"
DOMESTIC_TARIFF_PREFIX = "2.0"  # 2.0A / 2.0DHA / 2.0TD: domestic supply up to 15 kW
ID_HEX_CHARS = 16
HOUR = pd.Timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class QualityLimits:
    max_imputed_frac: float = 0.05
    min_mean_kw: float = 0.05  # below ~440 kWh/yr: a vacant or second home
    max_zero_frac: float = 0.10
    max_load_kw: float = 15.0  # domestic tariffs cap contracted power at 15 kW


def eligible_users(metadata_csv: Path) -> set[str]:
    """Households on a domestic tariff without self-consumption (no PV netted into the meter)."""
    meta = pd.read_csv(
        metadata_csv,
        usecols=["user", "cnae", "self_consumption_type", "contracted_tariff"],
        dtype=str,
    )
    keep = (
        (meta["cnae"] == HOUSEHOLD_CNAE)
        & meta["self_consumption_type"].isna()
        & meta["contracted_tariff"].fillna("").str.startswith(DOMESTIC_TARIFF_PREFIX)
    )
    return set(meta.loc[keep, "user"].tolist())


def iter_series(archive: Path) -> Iterator[tuple[str, pd.DataFrame]]:
    """(user, raw series) for every CSV member of a ``.tzst`` archive, streamed."""
    with archive.open("rb") as fh:
        reader = zstandard.ZstdDecompressor().stream_reader(fh)
        with tarfile.open(fileobj=reader, mode="r|") as tar:
            for member in tar:
                if not member.isfile() or not member.name.endswith(".csv"):
                    continue
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                user = Path(member.name).stem
                raw = pd.read_csv(
                    io.BytesIO(extracted.read()),
                    dtype={"timestamp": str, "kWh": "float64", "imputed": "int64"},
                )
                yield user, raw


def quality_issue(raw: pd.DataFrame, limits: QualityLimits) -> str | None:
    """Why a household series is rejected, or None if it is kept."""
    if raw.empty:
        return "empty"
    if raw["imputed"].mean() > limits.max_imputed_frac:
        return "imputed"
    observed = raw.loc[raw["imputed"] == 0, "kWh"]
    if (observed < 0).any():
        return "negative"
    if observed.mean() < limits.min_mean_kw:
        return "low_mean"
    if (observed == 0).mean() > limits.max_zero_frac:
        return "zeros"
    if observed.max() > limits.max_load_kw:
        return "over_limit"
    return None


def to_loads(hh_id: str, raw: pd.DataFrame) -> pd.DataFrame:
    """Measured rows as interval-start UTC load; kWh over one hour is the mean kW."""
    measured = raw.loc[raw["imputed"] == 0]
    end_local = pd.DatetimeIndex(pd.to_datetime(measured["timestamp"], format="%Y-%m-%d %H:%M:%S"))
    end = end_local.tz_localize(LOCAL_TZ, ambiguous="NaT", nonexistent="NaT")
    keep = end.notna()
    start_utc = pd.DatetimeIndex(end[keep]).tz_convert("UTC") - HOUR
    return pd.DataFrame(
        {
            HOUSEHOLD_ID: hh_id,
            TS: start_utc,
            LOAD_KW: measured.loc[keep, "kWh"].to_numpy(dtype="float64"),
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
    raw_dir = root / "raw" / str(Dataset.GOIENER)
    metadata = fetch(client, METADATA, raw_dir)
    archives = [fetch(client, a, raw_dir) for a in ARCHIVES]
    return build_from(metadata, archives, root, limits or QualityLimits())


def build_from(
    metadata_csv: Path, archives: list[Path], root: Path, limits: QualityLimits
) -> BuildReport:
    """Write every eligible household that passes ``limits``."""
    ids = _short_ids(eligible_users(metadata_csv))
    writer = LoadPartWriter(root, Dataset.GOIENER)
    rejected: Counter[str] = Counter()
    rows = 0
    # A household can appear in both archives; the writer checks the second part comes later.
    for archive in archives:
        for user, raw in iter_series(archive):
            hh_id = ids.get(user)
            if hh_id is None:
                rejected["not_eligible"] += 1
                continue
            issue = quality_issue(raw, limits)
            if issue:
                rejected[issue] += 1
                continue
            loads = to_loads(hh_id, raw)
            writer.add(loads)
            rows += len(loads)
    return BuildReport(kept=len(writer.commit()), rejected=dict(rejected), rows=rows)


def _short_ids(users: set[str]) -> dict[str, str]:
    """user → household id from a prefix of the 64-hex user hash, refusing any collision."""
    ids = {u: household_id(Dataset.GOIENER, u[:ID_HEX_CHARS]) for u in users}
    if len(set(ids.values())) != len(ids):
        raise ValueError(f"{ID_HEX_CHARS}-char user prefixes collide; use a longer prefix")
    return ids

"""Builds every household load dataset and the split manifest over them (D-018)."""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

from eis.data import goiener, wpuq
from eis.data.households import (
    HOUSEHOLD_ID,
    LOAD_KW,
    Dataset,
    SplitManifest,
    assign_splits,
    dataset_dir,
    manifest_path,
)
from eis.data.store import TS

HOURS_PER_YEAR = 8766.0
INTERVAL_HOURS = {Dataset.GOIENER: 1.0, Dataset.WPUQ: 0.25}


def expected_inputs() -> dict[str, Any]:
    """What the current code would build from: pinned files plus quality limits."""
    return {
        str(Dataset.GOIENER): {
            "files": {f.key: f.md5 for f in (goiener.METADATA, *goiener.ARCHIVES)},
            "limits": asdict(goiener.QualityLimits()),
        },
        str(Dataset.WPUQ): {
            "files": {f.key: f.md5 for f in wpuq.FILES},
            "limits": asdict(wpuq.QualityLimits()),
        },
    }


@dataclass(frozen=True, slots=True)
class DatasetSummary:
    dataset: Dataset
    households: int
    rows: int
    first_ts: pd.Timestamp
    last_ts: pd.Timestamp
    median_kwh_per_year: float
    median_years: float
    rejected: dict[str, int]


def build_all(client: httpx.Client, root: Path, *, rebuild: bool = False) -> SplitManifest:
    """Process both datasets and write the manifest, unless it already matches the inputs."""
    path = manifest_path(root)
    inputs = expected_inputs()
    if not rebuild and path.exists():
        current = SplitManifest.read(path)
        if current.inputs.get("datasets") == inputs and all(
            dataset_dir(root, d).exists() for d in Dataset
        ):
            return current
    reports = {
        str(Dataset.GOIENER): goiener.build(client, root).rejected,
        str(Dataset.WPUQ): wpuq.build(client, root).rejected,
    }
    ids = [h for d in Dataset for h in _household_ids(root, d)]
    manifest = assign_splits(ids, {"datasets": inputs, "rejected": reports})
    manifest.write(path)
    return manifest


def summarize(root: Path, manifest: SplitManifest) -> list[DatasetSummary]:
    """Per-dataset statistics, computed one part file at a time to bound memory."""
    rejected: dict[str, dict[str, int]] = manifest.inputs.get("rejected", {})
    summaries: list[DatasetSummary] = []
    for dataset in Dataset:
        interval_h = INTERVAL_HOURS[dataset]
        per_home = [
            pd.read_parquet(part, columns=[HOUSEHOLD_ID, TS, LOAD_KW])
            .groupby(HOUSEHOLD_ID)
            .agg(
                mean_kw=(LOAD_KW, "mean"),
                rows=(LOAD_KW, "size"),
                first=(TS, "min"),
                last=(TS, "max"),
            )
            for part in sorted(dataset_dir(root, dataset).glob("part-*.parquet"))
        ]
        stacked = pd.concat(per_home)
        stacked["kw_rows"] = stacked["mean_kw"] * stacked["rows"]
        homes = stacked.groupby(level=0).agg(
            {"kw_rows": "sum", "rows": "sum", "first": "min", "last": "max"}
        )
        years = homes["rows"] * interval_h / HOURS_PER_YEAR
        kwh_per_year = homes["kw_rows"] / homes["rows"] * HOURS_PER_YEAR
        summaries.append(
            DatasetSummary(
                dataset=dataset,
                households=len(homes),
                rows=int(homes["rows"].sum()),
                first_ts=pd.Timestamp(homes["first"].min()),
                last_ts=pd.Timestamp(homes["last"].max()),
                median_kwh_per_year=float(kwh_per_year.median()),
                median_years=float(years.median()),
                rejected=rejected.get(str(dataset), {}),
            )
        )
    return summaries


def _household_ids(root: Path, dataset: Dataset) -> list[str]:
    ids: set[str] = set()
    for part in dataset_dir(root, dataset).glob("part-*.parquet"):
        ids.update(pd.read_parquet(part, columns=[HOUSEHOLD_ID])[HOUSEHOLD_ID].unique().tolist())
    return sorted(ids)

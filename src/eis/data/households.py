"""Metered household load in one long format, and the split manifest that keeps it honest.

Every dataset is processed into ``household_id, ts_utc, load_kw`` (mean power over the
15-min or hourly interval starting at ts_utc). Household ids are ``<dataset>-<local id>``, so
the dataset is always recoverable from the id.

The manifest assigns every household to exactly one split, and each dataset may only use its
own splits: GoiEner households only train/val/test, WPuQ households only sim/test_de. That
makes invariant 4 (sim households never reach load-model training) structural: a WPuQ
household can't be put into training, and ``read_loads`` only returns households of the
split asked for.
"""

import hashlib
import json
import shutil
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import pandas as pd

from eis.data.store import TS

HOUSEHOLD_ID = "household_id"
LOAD_KW = "load_kw"
LOAD_COLUMNS = [HOUSEHOLD_ID, TS, LOAD_KW]
SPLIT_SALT = "eis-household-splits-v1"
MANIFEST_NAME = "manifest.json"


class HouseholdDataError(ValueError):
    pass


class Dataset(StrEnum):
    GOIENER = "goiener"
    WPUQ = "wpuq"


class Split(StrEnum):
    TRAIN = "train"
    VAL = "val"
    TEST = "test"
    TEST_DE = "test_de"
    SIM = "sim"


# Shares are applied in this order to households ranked by a salted hash of their id.
SPLIT_SHARES: Mapping[Dataset, tuple[tuple[Split, float], ...]] = {
    Dataset.GOIENER: ((Split.TRAIN, 0.8), (Split.VAL, 0.1), (Split.TEST, 0.1)),
    Dataset.WPUQ: ((Split.SIM, 0.5), (Split.TEST_DE, 0.5)),
}


def household_id(dataset: Dataset, local_id: str) -> str:
    if not local_id or "-" in local_id:
        raise HouseholdDataError(f"local id {local_id!r} must be non-empty and contain no '-'")
    return f"{dataset}-{local_id}"


def dataset_of(hh_id: str) -> Dataset:
    prefix, _, local_id = hh_id.partition("-")
    if not local_id:
        raise HouseholdDataError(f"{hh_id!r} is not a '<dataset>-<id>' household id")
    try:
        return Dataset(prefix)
    except ValueError as exc:
        raise HouseholdDataError(f"{hh_id!r} belongs to no known dataset") from exc


def dataset_dir(root: Path, dataset: Dataset) -> Path:
    return root / "processed" / "households" / str(dataset)


def manifest_path(root: Path) -> Path:
    return root / "processed" / "households" / MANIFEST_NAME


@dataclass(frozen=True, slots=True)
class SplitManifest:
    """household_id → split, plus what it was built from. Validated on construction."""

    splits: Mapping[str, Split]
    inputs: Mapping[str, Any] = field(default_factory=dict[str, Any])

    def __post_init__(self) -> None:
        for hh_id, split in self.splits.items():
            dataset = dataset_of(hh_id)
            allowed = {s for s, _ in SPLIT_SHARES[dataset]}
            if split not in allowed:
                raise HouseholdDataError(
                    f"{hh_id} is in split {split}, but {dataset} households may only be in "
                    f"{sorted(allowed)} (CLAUDE.md invariant 4)"
                )

    def ids(self, split: Split) -> frozenset[str]:
        return frozenset(h for h, s in self.splits.items() if s == split)

    def counts(self) -> dict[str, int]:
        return {str(s): len(self.ids(s)) for s in Split}

    def write(self, path: Path) -> None:
        body = {
            "salt": SPLIT_SALT,
            "inputs": self.inputs,
            "splits": dict(sorted(self.splits.items())),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, indent=1, sort_keys=True))
        tmp.replace(path)

    @classmethod
    def read(cls, path: Path) -> "SplitManifest":
        if not path.exists():
            raise HouseholdDataError(f"no split manifest at {path}; run `eis data households`")
        body = json.loads(path.read_text())
        if body.get("salt") != SPLIT_SALT:
            raise HouseholdDataError(f"{path} was built with salt {body.get('salt')!r}")
        return cls({h: Split(s) for h, s in body["splits"].items()}, body.get("inputs", {}))


def assign_splits(household_ids: Iterable[str], inputs: Mapping[str, Any]) -> SplitManifest:
    """Rank each dataset's households by a salted hash and cut the ranking by SPLIT_SHARES.

    Deterministic without a random generator: the same households always get the same splits.
    """
    by_dataset: dict[Dataset, list[str]] = {}
    for hh_id in household_ids:
        by_dataset.setdefault(dataset_of(hh_id), []).append(hh_id)
    splits: dict[str, Split] = {}
    for dataset, ids in by_dataset.items():
        if len(set(ids)) != len(ids):
            raise HouseholdDataError(f"duplicate household ids in {dataset}")
        ranked = sorted(ids, key=_rank_key)
        shares = SPLIT_SHARES[dataset]
        start = 0
        for i, (split, share) in enumerate(shares):
            stop = len(ranked) if i == len(shares) - 1 else start + round(share * len(ranked))
            splits.update(dict.fromkeys(ranked[start:stop], split))
            start = stop
    return SplitManifest(splits, inputs)


def _rank_key(hh_id: str) -> str:
    return hashlib.sha256(f"{SPLIT_SALT}:{hh_id}".encode()).hexdigest()


class LoadPartWriter:
    """Writes one dataset's long-format load in parts of whole households.

    Writes into a staging directory and swaps it in on ``commit``, so a failed build leaves the
    previous output untouched.
    """

    def __init__(self, root: Path, dataset: Dataset, rows_per_part: int = 5_000_000) -> None:
        self._final = dataset_dir(root, dataset)
        self._staging = self._final.with_name(self._final.name + ".staging")
        shutil.rmtree(self._staging, ignore_errors=True)
        self._staging.mkdir(parents=True)
        self._dataset = dataset
        self._rows_per_part = rows_per_part
        self._pending: list[pd.DataFrame] = []
        self._pending_rows = 0
        self._parts = 0
        self._last_ts: dict[str, pd.Timestamp] = {}

    def add(self, frame: pd.DataFrame) -> None:
        """Add a stretch of one household's load, later than anything added for it before."""
        validate_loads(frame)
        ids = set(frame[HOUSEHOLD_ID].unique().tolist())
        if len(ids) != 1:
            raise HouseholdDataError(f"add() takes one household at a time, got {len(ids)}")
        (hh_id,) = ids
        if dataset_of(hh_id) != self._dataset:
            raise HouseholdDataError(f"{hh_id} is not a {self._dataset} household")
        first, last = frame[TS].min(), frame[TS].max()
        previous = self._last_ts.get(hh_id)
        if previous is not None and first <= previous:
            raise HouseholdDataError(f"{hh_id}: rows from {first} overlap rows up to {previous}")
        self._last_ts[hh_id] = last
        self._pending.append(frame.sort_values(TS))
        self._pending_rows += len(frame)
        if self._pending_rows >= self._rows_per_part:
            self._flush()

    def commit(self) -> set[str]:
        self._flush()
        if not self._last_ts:
            raise HouseholdDataError(f"no {self._dataset} household passed the quality filters")
        shutil.rmtree(self._final, ignore_errors=True)
        self._staging.rename(self._final)
        return set(self._last_ts)

    def _flush(self) -> None:
        if not self._pending:
            return
        part = pd.concat(self._pending, ignore_index=True)
        part.to_parquet(self._staging / f"part-{self._parts:05d}.parquet", index=False)
        self._parts += 1
        self._pending, self._pending_rows = [], 0


def validate_loads(frame: pd.DataFrame) -> None:
    if list(frame.columns) != LOAD_COLUMNS:
        raise HouseholdDataError(f"columns must be {LOAD_COLUMNS}, got {list(frame.columns)}")
    dtype = frame[TS].dtype
    if not isinstance(dtype, pd.DatetimeTZDtype) or str(dtype.tz) != "UTC":
        raise HouseholdDataError(f"{TS} must be tz-aware UTC, got {dtype}")
    if frame.empty:
        raise HouseholdDataError("empty load frame")
    if frame.isna().any().any():
        raise HouseholdDataError("load frames carry no missing values: drop the rows instead")
    if (frame[LOAD_KW] < 0).any():
        raise HouseholdDataError(f"{LOAD_KW} must be >= 0")
    if frame.duplicated([HOUSEHOLD_ID, TS]).any():
        raise HouseholdDataError("duplicate (household_id, ts_utc) rows")


def read_loads(root: Path, split: Split, households: Collection[str] | None = None) -> pd.DataFrame:
    """Load of the households in ``split`` (or the given subset of them), sorted by id and time."""
    members = SplitManifest.read(manifest_path(root)).ids(split)
    wanted = members if households is None else frozenset(households)
    outside = wanted - members
    if outside:
        raise HouseholdDataError(f"{len(outside)} requested households are not in {split}")
    frames: list[pd.DataFrame] = []
    for dataset in sorted({dataset_of(h) for h in wanted}):
        directory = dataset_dir(root, dataset)
        if not directory.exists():
            raise HouseholdDataError(f"no processed {dataset} load at {directory}")
        ids = sorted(h for h in wanted if dataset_of(h) == dataset)
        frames.append(
            pd.read_parquet(directory, columns=LOAD_COLUMNS, filters=[(HOUSEHOLD_ID, "in", ids)])
        )
    if not frames:
        return pd.DataFrame({c: pd.Series(dtype=t) for c, t in _EMPTY_DTYPES.items()})
    loads = pd.concat(frames, ignore_index=True)
    return loads.sort_values([HOUSEHOLD_ID, TS]).reset_index(drop=True)


_EMPTY_DTYPES = {HOUSEHOLD_ID: "object", TS: "datetime64[ns, UTC]", LOAD_KW: "float64"}

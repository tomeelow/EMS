"""Immutable local store for everything fetched from outside, queryable as it was known.

Layout: ``<root>/raw/<source>/month=YYYY-MM/<content-hash>.parquet``. Files are named by a
hash of their content and made read-only, so a re-fetch of identical data is a no-op and
nothing is ever rewritten in place.
"""

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from eis.core.time import require_utc

TS = "ts_utc"
ISSUED = "issued_at"
FETCHED = "fetched_at"
TIME_COLUMNS = (TS, ISSUED, FETCHED)
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")
_MONTH_DIR = re.compile(r"^month=(\d{4})-(\d{2})$")


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """Columns of one source. A row version is identified by ts_utc + key_columns + issued_at."""

    name: str
    value_columns: tuple[str, ...]
    key_columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for ident in (self.name, *self.key_columns, *self.value_columns):
            if not _IDENTIFIER.match(ident):
                raise ValueError(f"{ident!r} must match {_IDENTIFIER.pattern}")
        cols = self.columns
        if len(set(cols)) != len(cols):
            raise ValueError(f"duplicate column names in {self.name}: {cols}")

    @property
    def identity(self) -> list[str]:
        return [TS, *self.key_columns]

    @property
    def columns(self) -> list[str]:
        return [*TIME_COLUMNS, *self.key_columns, *self.value_columns]


class StoreError(ValueError):
    pass


class RawStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _source_dir(self, spec: SourceSpec) -> Path:
        return self._root / "raw" / spec.name

    def write(self, spec: SourceSpec, frame: pd.DataFrame) -> list[Path]:
        """Store a fetched batch; returns its files (the existing ones if already stored)."""
        _validate(spec, frame)
        self._claim_schema(spec)
        canonical: pd.DataFrame = (
            frame.loc[:, spec.columns]
            .sort_values([*spec.identity, ISSUED, FETCHED])
            .reset_index(drop=True)
        )
        months: pd.Series[str] = canonical[TS].dt.strftime("%Y-%m")
        paths: list[Path] = []
        for month in sorted(set(months.tolist())):
            part: pd.DataFrame = canonical[months == month].reset_index(drop=True)
            directory = self._source_dir(spec) / f"month={month}"
            path = directory / f"{_content_hash(part)}.parquet"
            if not path.exists():
                directory.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.unlink(missing_ok=True)  # left read-only by a crash mid-write
                part.to_parquet(tmp, index=False)
                tmp.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
                tmp.rename(path)
            paths.append(path)
        return paths

    def write_new(self, spec: SourceSpec, frame: pd.DataFrame) -> int:
        """Store only the row versions (identity + issued_at) not stored yet; returns their count.

        An incremental fetch overlaps what is stored; without this every overlapping row would
        come back as a new file. A re-fetched row with the same issued_at but a different value
        is kept as first stored.
        """
        if frame.empty:
            return 0
        version = [*spec.identity, ISSUED]
        start, end = frame[TS].min(), frame[TS].max() + pd.Timedelta(microseconds=1)
        stored = self.versions(spec, start.to_pydatetime(), end.to_pydatetime())
        seen = pd.MultiIndex.from_frame(stored[version])
        fresh = frame.loc[~pd.MultiIndex.from_frame(frame[version]).isin(seen)]
        if fresh.empty:
            return 0
        self.write(spec, fresh.reset_index(drop=True))
        return len(fresh)

    def versions(self, spec: SourceSpec, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        """Every stored version of the rows in [start_utc, end_utc), for bookkeeping.

        Never use this to build what a controller sees; that is what as_of() is for.
        """
        return self._read(spec, start_utc, end_utc).reset_index(drop=True)

    def as_of(
        self, spec: SourceSpec, start_utc: datetime, end_utc: datetime, *, as_of: datetime
    ) -> pd.DataFrame:
        """Rows for [start_utc, end_utc) as known at ``as_of``.

        For each ts_utc + key_columns: the version with the latest issued_at <= as_of.
        """
        frame = self._read(spec, start_utc, end_utc)
        return _latest_versions(spec, frame.loc[frame[ISSUED] <= require_utc(as_of)])

    def latest(self, spec: SourceSpec, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        """The newest version of every row: ground truth for the simulator and evaluation.

        Never use this to build what a controller sees; that is what as_of() is for.
        """
        return _latest_versions(spec, self._read(spec, start_utc, end_utc))

    def _read(self, spec: SourceSpec, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
        start, end = pd.Timestamp(require_utc(start_utc)), pd.Timestamp(require_utc(end_utc))
        if end <= start:
            raise StoreError("query range must be non-empty")
        files = [
            f
            for month_dir in self._month_dirs(spec, start, end)
            for f in sorted(month_dir.glob("*.parquet"))
        ]
        if not files:
            return _empty(spec)
        frame = pd.concat([_read_file(spec, f) for f in files], ignore_index=True)
        return frame.loc[(frame[TS] >= start) & (frame[TS] < end), spec.columns]

    def _claim_schema(self, spec: SourceSpec) -> None:
        """Pin a source name to one column layout, so two specs can't share a directory."""
        marker = self._source_dir(spec) / "_columns.json"
        expected = json.dumps(spec.columns)
        if marker.exists():
            if marker.read_text() != expected:
                raise StoreError(
                    f"source {spec.name!r} is stored with columns {marker.read_text()}, "
                    f"not {expected}"
                )
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(expected)

    def _month_dirs(self, spec: SourceSpec, start: pd.Timestamp, end: pd.Timestamp) -> list[Path]:
        source_dir = self._source_dir(spec)
        if not source_dir.exists():
            return []
        first = _month_number(start.year, start.month)
        last_ts = end - pd.Timedelta(microseconds=1)
        last = _month_number(last_ts.year, last_ts.month)
        selected: list[Path] = []
        for child in sorted(source_dir.iterdir()):
            match = _MONTH_DIR.match(child.name)
            if match and first <= _month_number(int(match[1]), int(match[2])) <= last:
                selected.append(child)
        return selected


def _read_file(spec: SourceSpec, path: Path) -> pd.DataFrame:
    try:
        return pd.read_parquet(path, columns=spec.columns)
    except (KeyError, ValueError) as exc:
        raise StoreError(f"{path} does not match the {spec.name} columns: {exc}") from exc


def _month_number(year: int, month: int) -> int:
    return year * 12 + month


def _latest_versions(spec: SourceSpec, frame: pd.DataFrame) -> pd.DataFrame:
    return (
        frame.sort_values([*spec.identity, ISSUED, FETCHED])
        .drop_duplicates(spec.identity, keep="last")
        .reset_index(drop=True)
    )


def _validate(spec: SourceSpec, frame: pd.DataFrame) -> None:
    missing = set(spec.columns) - set(frame.columns)
    extra = set(frame.columns) - set(spec.columns)
    if missing or extra:
        raise StoreError(f"{spec.name}: missing columns {sorted(missing)}, extra {sorted(extra)}")
    if frame.empty:
        raise StoreError(f"{spec.name}: refusing to store an empty batch")
    for col in TIME_COLUMNS:
        dtype = frame[col].dtype
        if not isinstance(dtype, pd.DatetimeTZDtype) or str(dtype.tz) != "UTC":
            raise StoreError(f"{spec.name}.{col} must be tz-aware UTC, got {dtype}")
    for col in [*TIME_COLUMNS, *spec.key_columns]:
        if frame[col].isna().any():
            raise StoreError(f"{spec.name}.{col} has missing values")
    if (frame[ISSUED] > frame[FETCHED]).any():
        raise StoreError(f"{spec.name}: issued_at after fetched_at means a broken clock")
    if frame.duplicated([*spec.identity, ISSUED]).any():
        raise StoreError(f"{spec.name}: duplicate rows for the same key and issued_at")


def _content_hash(frame: pd.DataFrame) -> str:
    row_hashes = pd.util.hash_pandas_object(frame, index=False).to_numpy()
    digest = hashlib.sha256(row_hashes.tobytes())
    digest.update(",".join(frame.columns).encode())
    return digest.hexdigest()[:20]


def _empty(spec: SourceSpec) -> pd.DataFrame:
    frame = pd.DataFrame({c: pd.Series(dtype="object") for c in spec.columns})
    for col in TIME_COLUMNS:
        frame[col] = pd.Series(dtype="datetime64[ns, UTC]")
    return frame

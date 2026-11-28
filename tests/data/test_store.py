"""CLAUDE.md invariant 1: an as-of query never returns a row issued after as_of."""

import stat
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from eis.data.store import FETCHED, ISSUED, TS, RawStore, SourceSpec, StoreError

SPEC = SourceSpec("test_prices", value_columns=("spot_eur_per_kwh",), key_columns=("model",))
# Straddles a month boundary so queries span partitions.
BASE = datetime(2025, 12, 31, 23, 0, tzinfo=UTC)
STEP = timedelta(minutes=15)
WINDOW = (BASE - 4 * STEP, BASE + 12 * STEP)

Row = tuple[datetime, str, datetime, datetime, float]


def _frame(rows: list[Row]) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=[TS, "model", ISSUED, FETCHED, "spot_eur_per_kwh"])
    for col in (TS, ISSUED, FETCHED):
        frame[col] = pd.to_datetime(frame[col], utc=True)
    return frame


def _tuples(frame: pd.DataFrame) -> list[Row]:
    return sorted(
        (
            r[TS].to_pydatetime(),
            str(r["model"]),
            r[ISSUED].to_pydatetime(),
            r[FETCHED].to_pydatetime(),
            float(r["spot_eur_per_kwh"]),
        )
        for _, r in frame.iterrows()
    )


def _reference(rows: list[Row], as_of: datetime | None) -> list[Row]:
    best: dict[tuple[datetime, str], Row] = {}
    for row in rows:
        ts, model, issued, fetched, _ = row
        if as_of is not None and issued > as_of:
            continue
        key = (ts, model)
        current = best.get(key)
        if current is None or (issued, fetched) > (current[2], current[3]):
            best[key] = row
    return sorted(best.values())


_rows = st.lists(
    st.tuples(
        st.integers(min_value=-4, max_value=11),  # ts step
        st.sampled_from(["icon_d2", "icon_eu"]),
        st.integers(min_value=-96, max_value=8),  # issued, in steps relative to BASE
        st.integers(min_value=0, max_value=8),  # fetch delay in steps
        st.integers(min_value=-500, max_value=500),  # price in tenths of a cent
    ),
    min_size=1,
    max_size=40,
    unique_by=lambda r: (r[0], r[1], r[2]),
).map(
    lambda raw: [
        (
            BASE + ts * STEP,
            model,
            BASE + issued * STEP,
            BASE + (issued + delay) * STEP,
            price / 1000,
        )
        for ts, model, issued, delay, price in raw
    ]
)


@settings(max_examples=150, deadline=None)
@given(
    rows=_rows,
    batches=st.integers(min_value=1, max_value=3),
    as_of_step=st.integers(min_value=-100, max_value=12),
)
def test_as_of_returns_exactly_the_latest_version_known_at_as_of(
    rows: list[Row], batches: int, as_of_step: int
) -> None:
    as_of = BASE + as_of_step * STEP
    with tempfile.TemporaryDirectory() as tmp:
        store = RawStore(Path(tmp))
        for i in range(batches):
            if chunk := rows[i::batches]:
                store.write(SPEC, _frame(chunk))
        got = store.as_of(SPEC, *WINDOW, as_of=as_of)
        assert (got[ISSUED] <= as_of).all()
        assert _tuples(got) == _reference(rows, as_of)
        assert _tuples(store.latest(SPEC, *WINDOW)) == _reference(rows, None)


def _sample(price: float = 0.1, fetched: datetime | None = None) -> pd.DataFrame:
    issued = BASE - timedelta(hours=11)
    return _frame([(BASE, "icon_d2", issued, fetched or issued + STEP, price)])


def test_rewriting_identical_data_is_a_noop(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    first = store.write(SPEC, _sample())
    second = store.write(SPEC, _sample())
    assert first == second
    assert len(list(tmp_path.rglob("*.parquet"))) == 1


def test_stored_files_are_read_only(tmp_path: Path) -> None:
    (path,) = RawStore(tmp_path).write(SPEC, _sample())
    assert not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)


def test_batches_are_split_by_month(tmp_path: Path) -> None:
    issued = BASE - timedelta(days=1)
    frame = _frame(
        [
            (BASE, "icon_d2", issued, issued, 0.1),  # December
            (BASE + 4 * STEP, "icon_d2", issued, issued, 0.2),  # January
        ]
    )
    paths = RawStore(tmp_path).write(SPEC, frame)
    assert sorted(p.parent.name for p in paths) == ["month=2025-12", "month=2026-01"]


def test_refetch_with_same_issue_time_prefers_latest_fetch(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    store.write(SPEC, _sample(price=0.1, fetched=BASE))
    store.write(SPEC, _sample(price=0.2, fetched=BASE + STEP))
    got = store.as_of(SPEC, *WINDOW, as_of=BASE)
    assert got["spot_eur_per_kwh"].tolist() == [0.2]


def test_empty_store_returns_typed_empty_frame(tmp_path: Path) -> None:
    got = RawStore(tmp_path).as_of(SPEC, *WINDOW, as_of=BASE)
    assert got.empty
    assert list(got.columns) == SPEC.columns
    assert str(got[ISSUED].dtype) == "datetime64[ns, UTC]"


def test_as_of_rejects_naive_datetime(tmp_path: Path) -> None:
    naive = BASE.replace(tzinfo=None)
    with pytest.raises(ValueError, match="UTC"):
        RawStore(tmp_path).as_of(SPEC, *WINDOW, as_of=naive)


def _broken(kind: str) -> pd.DataFrame:
    frame = _sample()
    match kind:
        case "missing_column":
            return frame.drop(columns=["model"])
        case "extra_column":
            return frame.assign(extra=1.0)
        case "empty":
            return frame.iloc[0:0]
        case "naive_ts":
            return frame.assign(ts_utc=frame[TS].dt.tz_localize(None))
        case "local_ts":
            return frame.assign(ts_utc=frame[TS].dt.tz_convert("Europe/Berlin"))
        case "issued_after_fetch":
            return frame.assign(issued_at=frame[FETCHED] + STEP)
        case "missing_key":
            return frame.assign(model=None)
        case "duplicate":
            return pd.concat([frame, frame.assign(spot_eur_per_kwh=0.5)])
        case _:
            raise AssertionError(kind)


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("missing_column", "missing columns"),
        ("extra_column", "extra"),
        ("empty", "empty batch"),
        ("naive_ts", "tz-aware UTC"),
        ("local_ts", "tz-aware UTC"),
        ("issued_after_fetch", "broken clock"),
        ("missing_key", "missing values"),
        ("duplicate", "duplicate rows"),
    ],
)
def test_write_rejects_bad_batches(tmp_path: Path, kind: str, message: str) -> None:
    with pytest.raises(StoreError, match=message):
        RawStore(tmp_path).write(SPEC, _broken(kind))
    assert not list(tmp_path.rglob("*.parquet"))


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: SourceSpec("Prices", ("x",)), "must match"),
        (lambda: SourceSpec("p", ("bad column",)), "must match"),
        (lambda: SourceSpec("p", ("x", "x")), "duplicate"),
        (lambda: SourceSpec("p", ("ts_utc",)), "duplicate"),
    ],
)
def test_source_spec_rejects_bad_names(make: Callable[[], SourceSpec], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make()


def test_stale_read_only_temp_file_does_not_block_writes(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    (path,) = store.write(SPEC, _sample())
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    path.unlink()
    stale = path.with_suffix(".tmp")
    stale.write_bytes(b"half-written")
    stale.chmod(stat.S_IRUSR)
    assert store.write(SPEC, _sample()) == [path]
    assert not stale.exists()


def test_a_source_name_is_pinned_to_one_column_layout(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    store.write(SPEC, _sample())
    clash = SourceSpec(SPEC.name, value_columns=("other_value",), key_columns=("model",))
    frame = _sample().rename(columns={"spot_eur_per_kwh": "other_value"})
    with pytest.raises(StoreError, match="is stored with columns"):
        store.write(clash, frame)


def test_reading_with_a_mismatched_spec_fails_loudly(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    store.write(SPEC, _sample())
    clash = SourceSpec(SPEC.name, value_columns=("other_value",), key_columns=("model",))
    with pytest.raises(StoreError, match="does not match"):
        store.as_of(clash, *WINDOW, as_of=BASE)


def test_write_new_stores_only_versions_not_yet_stored(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    issued = BASE - timedelta(days=1)
    first = [(BASE + i * STEP, "a", issued, BASE, 1.0) for i in range(4)]
    assert store.write_new(SPEC, _frame(first)) == 4
    later = BASE + timedelta(hours=2)
    overlap = [(BASE + i * STEP, "a", issued, later, 2.0) for i in range(2, 6)]
    overlap.append((BASE, "a", later, later, 3.0))  # a newer version of a stored row
    assert store.write_new(SPEC, _frame(overlap)) == 3
    assert store.write_new(SPEC, _frame(overlap)) == 0
    stored = store.versions(SPEC, *WINDOW)
    assert len(stored) == 7
    # The re-fetched rows with an unchanged issued_at keep their first stored value.
    unchanged = stored[(stored[TS] == pd.Timestamp(BASE + 2 * STEP))]
    assert unchanged["spot_eur_per_kwh"].tolist() == [1.0]
    assert store.write_new(SPEC, _frame([])) == 0

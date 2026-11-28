"""Invariant 4: households that drive the sim can never reach load-model training."""

import json
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st

from eis.data.households import (
    HOUSEHOLD_ID,
    LOAD_COLUMNS,
    LOAD_KW,
    SPLIT_SHARES,
    Dataset,
    HouseholdDataError,
    LoadPartWriter,
    Split,
    SplitManifest,
    assign_splits,
    dataset_dir,
    dataset_of,
    household_id,
    manifest_path,
    read_loads,
    validate_loads,
)
from eis.data.store import TS

local_ids = st.lists(
    st.text(alphabet="abcdef0123456789", min_size=1, max_size=8), unique=True, max_size=60
)


def _loads(hh_id: str, start: str = "2019-01-01", periods: int = 4) -> pd.DataFrame:
    ts = pd.date_range(start, periods=periods, freq="15min", tz="UTC")
    return pd.DataFrame({HOUSEHOLD_ID: hh_id, TS: ts, LOAD_KW: 0.3}, columns=LOAD_COLUMNS)


@given(goiener=local_ids, wpuq=local_ids)
def test_every_household_lands_in_exactly_one_split_of_its_own_dataset(
    goiener: list[str], wpuq: list[str]
) -> None:
    ids = [household_id(Dataset.GOIENER, i) for i in goiener]
    ids += [household_id(Dataset.WPUQ, i) for i in wpuq]
    manifest = assign_splits(ids, {})
    assert set(manifest.splits) == set(ids)
    assert sum(len(manifest.ids(s)) for s in Split) == len(ids)
    training = manifest.ids(Split.TRAIN) | manifest.ids(Split.VAL)
    assert all(dataset_of(h) == Dataset.GOIENER for h in training)
    assert all(dataset_of(h) == Dataset.WPUQ for h in manifest.ids(Split.SIM))
    assert not training & manifest.ids(Split.SIM)


@given(goiener=local_ids)
def test_split_sizes_follow_the_shares_and_ignore_input_order(goiener: list[str]) -> None:
    ids = [household_id(Dataset.GOIENER, i) for i in goiener]
    manifest = assign_splits(ids, {})
    assert assign_splits(list(reversed(ids)), {}).splits == manifest.splits
    shares = dict(SPLIT_SHARES[Dataset.GOIENER])
    assert len(manifest.ids(Split.TRAIN)) == round(shares[Split.TRAIN] * len(ids))


def test_wpuq_homes_split_evenly_between_sim_and_german_test() -> None:
    manifest = assign_splits([household_id(Dataset.WPUQ, f"SFH{i}") for i in range(33)], {})
    assert (len(manifest.ids(Split.SIM)), len(manifest.ids(Split.TEST_DE))) == (16, 17)


@pytest.mark.parametrize(
    ("hh_id", "split"),
    [("wpuq-SFH3", Split.TRAIN), ("wpuq-SFH3", Split.VAL), ("goiener-ab12", Split.SIM)],
)
def test_a_manifest_putting_a_household_outside_its_datasets_splits_is_refused(
    hh_id: str, split: Split
) -> None:
    with pytest.raises(HouseholdDataError, match="invariant 4"):
        SplitManifest({hh_id: split})


def test_a_tampered_manifest_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    assign_splits(["wpuq-SFH3", "goiener-ab12"], {"x": 1}).write(path)
    assert SplitManifest.read(path).inputs == {"x": 1}
    body = json.loads(path.read_text())
    body["splits"]["wpuq-SFH3"] = "train"
    path.write_text(json.dumps(body))
    with pytest.raises(HouseholdDataError, match="invariant 4"):
        SplitManifest.read(path)


@pytest.mark.parametrize("bad", ["", "nodataset", "london-123", "wpuq-"])
def test_ids_from_no_known_dataset_are_rejected(bad: str) -> None:
    with pytest.raises(HouseholdDataError):
        dataset_of(bad)


@pytest.mark.parametrize("bad", ["", "a-b"])
def test_local_ids_must_be_non_empty_without_dashes(bad: str) -> None:
    with pytest.raises(HouseholdDataError, match="local id"):
        household_id(Dataset.WPUQ, bad)


def _build_store(root: Path) -> SplitManifest:
    ids = [household_id(Dataset.GOIENER, f"{i:04x}") for i in range(20)]
    ids += [household_id(Dataset.WPUQ, f"SFH{i}") for i in range(6)]
    for dataset in Dataset:
        writer = LoadPartWriter(root, dataset, rows_per_part=10)
        for hh_id in ids:
            if dataset_of(hh_id) == dataset:
                writer.add(_loads(hh_id))
        writer.commit()
    manifest = assign_splits(ids, {})
    manifest.write(manifest_path(root))
    return manifest


def test_read_loads_returns_exactly_the_households_of_the_split(tmp_path: Path) -> None:
    manifest = _build_store(tmp_path)
    for split in Split:
        got = read_loads(tmp_path, split)
        assert set(got[HOUSEHOLD_ID]) == manifest.ids(split)
        assert len(got) == 4 * len(manifest.ids(split))
    assert not set(read_loads(tmp_path, Split.TRAIN)[HOUSEHOLD_ID]) & manifest.ids(Split.SIM)


def test_read_loads_refuses_households_from_another_split(tmp_path: Path) -> None:
    manifest = _build_store(tmp_path)
    sim_home = sorted(manifest.ids(Split.SIM))[0]
    train_home = sorted(manifest.ids(Split.TRAIN))[0]
    assert set(read_loads(tmp_path, Split.TRAIN, [train_home])[HOUSEHOLD_ID]) == {train_home}
    with pytest.raises(HouseholdDataError, match="not in train"):
        read_loads(tmp_path, Split.TRAIN, [train_home, sim_home])


def test_read_loads_needs_a_manifest(tmp_path: Path) -> None:
    with pytest.raises(HouseholdDataError, match="eis data households"):
        read_loads(tmp_path, Split.TRAIN)


def test_writer_accepts_a_later_stretch_but_not_an_overlapping_one(tmp_path: Path) -> None:
    writer = LoadPartWriter(tmp_path, Dataset.WPUQ)
    writer.add(_loads("wpuq-SFH1", "2019-01-01"))
    writer.add(_loads("wpuq-SFH1", "2020-01-01"))
    with pytest.raises(HouseholdDataError, match="overlap"):
        writer.add(_loads("wpuq-SFH1", "2019-12-31 23:30"))
    with pytest.raises(HouseholdDataError, match="not a wpuq household"):
        writer.add(_loads("goiener-ab12"))
    two = pd.concat([_loads("wpuq-SFH2"), _loads("wpuq-SFH3")], ignore_index=True)
    with pytest.raises(HouseholdDataError, match="one household at a time"):
        writer.add(two)


def test_a_failed_build_leaves_the_previous_output(tmp_path: Path) -> None:
    first = LoadPartWriter(tmp_path, Dataset.WPUQ)
    first.add(_loads("wpuq-SFH1"))
    first.commit()
    with pytest.raises(HouseholdDataError, match="no wpuq household"):
        LoadPartWriter(tmp_path, Dataset.WPUQ).commit()
    assert list(dataset_dir(tmp_path, Dataset.WPUQ).glob("*.parquet"))


@pytest.mark.parametrize(
    ("column", "value", "match"),
    [(LOAD_KW, -0.1, ">= 0"), (LOAD_KW, float("nan"), "missing"), (TS, None, "missing")],
)
def test_invalid_load_rows_are_rejected(column: str, value: float | None, match: str) -> None:
    frame = _loads("wpuq-SFH1")
    frame.loc[1, column] = value
    with pytest.raises(HouseholdDataError, match=match):
        validate_loads(frame)


def test_naive_timestamps_and_duplicates_are_rejected() -> None:
    naive = _loads("wpuq-SFH1")
    naive[TS] = naive[TS].dt.tz_localize(None)
    with pytest.raises(HouseholdDataError, match="UTC"):
        validate_loads(naive)
    with pytest.raises(HouseholdDataError, match="duplicate"):
        validate_loads(pd.concat([_loads("wpuq-SFH1")] * 2, ignore_index=True))

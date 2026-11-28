"""GoiEner rows are hour-ending Madrid wall time; they must come out as interval-start UTC."""

import io
import tarfile
from pathlib import Path

import pandas as pd
import pytest
import zstandard

from eis.data.goiener import QualityLimits, build_from, eligible_users, quality_issue, to_loads
from eis.data.households import HOUSEHOLD_ID, LOAD_KW, Dataset, dataset_dir
from eis.data.store import TS

USER_A = "a" * 64
USER_B = "b" * 64
USER_PV = "c" * 64
USER_SHOP = "d" * 64
METADATA = (
    "user,cnae,self_consumption_type,contracted_tariff,province,municipality\n"
    f"{USER_A},9820,,2.0TD,Gipuzkoa,X\n"
    f"{USER_B},9820,,2.0A,Bizkaia,Y\n"
    f"{USER_PV},9820,41,2.0TD,Navarra,Z\n"
    f"{USER_SHOP},4711,,3.0TD,Araba/Alava,W\n"
)


def _series(start: str, hours: int, kwh: float = 0.4) -> pd.DataFrame:
    labels = pd.date_range(start, periods=hours, freq="h")
    return pd.DataFrame(
        {"timestamp": labels.strftime("%Y-%m-%d %H:%M:%S"), "kWh": kwh, "imputed": 0}
    )


def _archive(path: Path, members: dict[str, pd.DataFrame]) -> Path:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for user, frame in members.items():
            body = frame.to_csv(index=False).encode()
            info = tarfile.TarInfo(f"goi4_pre/imp_csv/{user}.csv")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    path.write_bytes(zstandard.ZstdCompressor().compress(buffer.getvalue()))
    return path


def test_hour_ending_local_labels_become_interval_start_utc() -> None:
    raw = pd.DataFrame(
        {
            "timestamp": ["2019-01-10 01:00:00", "2019-07-10 01:00:00"],
            "kWh": [0.5, 0.25],
            "imputed": [0, 0],
        }
    )
    loads = to_loads("goiener-aaaa", raw)
    # [00:00, 01:00) local is [23:00, 00:00) UTC in winter (CET) and [22:00, 23:00) in summer.
    assert loads[TS].tolist() == [
        pd.Timestamp("2019-01-09 23:00", tz="UTC"),
        pd.Timestamp("2019-07-09 22:00", tz="UTC"),
    ]
    assert loads[LOAD_KW].tolist() == [0.5, 0.25]


@pytest.mark.parametrize(
    ("day", "dropped"),
    [("2019-03-31", "2019-03-31 02:00:00"), ("2019-10-27", "2019-10-27 02:00:00")],
)
def test_nonexistent_and_ambiguous_local_labels_are_dropped(day: str, dropped: str) -> None:
    raw = _series(f"{day} 01:00", 24)
    loads = to_loads("goiener-aaaa", raw)
    assert len(loads) == 23
    assert loads[TS].is_monotonic_increasing
    assert not loads[TS].duplicated().any()
    assert dropped in raw["timestamp"].tolist()


def test_imputed_rows_are_not_measurements() -> None:
    raw = _series("2019-01-10 01:00", 4)
    raw.loc[2, "imputed"] = 1
    assert len(to_loads("goiener-aaaa", raw)) == 3


def test_only_domestic_households_without_self_consumption_are_eligible(tmp_path: Path) -> None:
    path = tmp_path / "metadata.csv"
    path.write_text(METADATA)
    assert eligible_users(path) == {USER_A, USER_B}


@pytest.mark.parametrize(
    ("column", "head", "rest", "reason"),
    [
        ("imputed", [1] * 10, None, "imputed"),
        ("kWh", [-0.1], None, "negative"),
        ("kWh", [], 0.01, "low_mean"),
        ("kWh", [0.0] * 30, 0.9, "zeros"),
        ("kWh", [16.0], None, "over_limit"),
        ("kWh", [], None, None),
    ],
)
def test_quality_filters_name_the_reason(
    column: str, head: list[float], rest: float | None, reason: str | None
) -> None:
    raw = _series("2019-01-10 01:00", 100)
    if rest is not None:
        raw[column] = rest
    raw.loc[: len(head) - 1, column] = head
    assert quality_issue(raw, QualityLimits()) == reason


def test_build_keeps_one_household_across_both_archives(tmp_path: Path) -> None:
    metadata = tmp_path / "metadata.csv"
    metadata.write_text(METADATA)
    pre = _archive(
        tmp_path / "pre.tzst",
        {USER_A: _series("2019-01-10 01:00", 48), USER_PV: _series("2019-01-10 01:00", 48)},
    )
    post = _archive(
        tmp_path / "post.tzst",
        {USER_A: _series("2021-06-01 01:00", 48), USER_B: _series("2021-06-01 01:00", 48, 0.0)},
    )
    report = build_from(metadata, [pre, post], tmp_path, QualityLimits())
    assert (report.kept, report.rows) == (1, 96)
    assert report.rejected == {"not_eligible": 1, "low_mean": 1}
    stored = pd.read_parquet(dataset_dir(tmp_path, Dataset.GOIENER))
    assert set(stored[HOUSEHOLD_ID]) == {"goiener-" + "a" * 16}
    assert "municipality" not in stored.columns

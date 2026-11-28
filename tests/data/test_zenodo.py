"""Raw dataset files are verified against pinned checksums and never silently replaced."""

import hashlib
import os
from pathlib import Path

import httpx
import pytest

from eis.data.zenodo import ZenodoError, ZenodoFile, fetch

PAYLOAD = b"timestamp,kWh,imputed\n" * 5000


def _pinned(payload: bytes = PAYLOAD) -> ZenodoFile:
    md5 = hashlib.md5(payload, usedforsecurity=False).hexdigest()
    return ZenodoFile(record_id=123, key="metadata.csv", size_bytes=len(payload), md5=md5)


def _client(payload: bytes, calls: list[httpx.Request], status: int = 200) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, content=payload)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_is_verified_and_read_only(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    path = fetch(_client(PAYLOAD, calls), _pinned(), tmp_path)
    assert path == tmp_path / "zenodo-123" / "metadata.csv"
    assert path.read_bytes() == PAYLOAD
    assert not os.access(path, os.W_OK)
    (request,) = calls
    assert str(request.url) == "https://zenodo.org/api/records/123/files/metadata.csv/content"


def test_existing_copy_is_reused_without_a_request(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    fetch(_client(PAYLOAD, calls), _pinned(), tmp_path)
    fetch(_client(PAYLOAD, calls), _pinned(), tmp_path)
    assert len(calls) == 1


@pytest.mark.parametrize("served", [PAYLOAD[:-1], PAYLOAD[:-1] + b"X"])
def test_a_download_that_does_not_match_the_pin_leaves_nothing(
    tmp_path: Path, served: bytes
) -> None:
    with pytest.raises(ZenodoError, match="expected"):
        fetch(_client(served, []), _pinned(), tmp_path)
    assert list((tmp_path / "zenodo-123").iterdir()) == []


def test_http_errors_leave_nothing(tmp_path: Path) -> None:
    with pytest.raises(ZenodoError, match="HTTP 410"):
        fetch(_client(b"gone", [], status=410), _pinned(), tmp_path)
    assert list((tmp_path / "zenodo-123").iterdir()) == []


def test_a_corrupted_local_copy_is_reported_not_replaced(tmp_path: Path) -> None:
    pinned = _pinned()
    local = pinned.local_path(tmp_path)
    local.parent.mkdir(parents=True)
    local.write_bytes(PAYLOAD[:-1] + b"X")
    calls: list[httpx.Request] = []
    with pytest.raises(ZenodoError, match="Delete the local copy"):
        fetch(_client(PAYLOAD, calls), pinned, tmp_path)
    assert calls == []

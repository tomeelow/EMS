"""Files from Zenodo records, downloaded once into the immutable raw cache.

Each file's size and MD5 are pinned in code. If an upstream file changes or is withdrawn,
P1.7 results fail loudly instead of drifting, and the local copy keeps working.
"""

import hashlib
import stat
from dataclasses import dataclass
from pathlib import Path

import httpx

CHUNK_BYTES = 1 << 20
HTTP_OK = 200
READ_ONLY = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH


class ZenodoError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ZenodoFile:
    record_id: int
    key: str
    size_bytes: int
    md5: str

    @property
    def url(self) -> str:
        return f"https://zenodo.org/api/records/{self.record_id}/files/{self.key}/content"

    def local_path(self, raw_dir: Path) -> Path:
        return raw_dir / f"zenodo-{self.record_id}" / self.key


def fetch(client: httpx.Client, file: ZenodoFile, raw_dir: Path) -> Path:
    """The verified local copy of ``file``, downloaded first if it isn't there yet."""
    target = file.local_path(raw_dir)
    if target.exists():
        _verify(target, file)
        target.chmod(READ_ONLY)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.md5(usedforsecurity=False)
    try:
        with client.stream("GET", file.url, follow_redirects=True) as response:
            if response.status_code != HTTP_OK:
                raise ZenodoError(f"{file.url} returned HTTP {response.status_code}")
            with partial.open("wb") as out:
                for chunk in response.iter_bytes(CHUNK_BYTES):
                    out.write(chunk)
                    digest.update(chunk)
        _check(partial.stat().st_size, digest.hexdigest(), file, where=file.url)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.chmod(READ_ONLY)
    partial.rename(target)
    return target


def _verify(path: Path, file: ZenodoFile) -> None:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_BYTES):
            digest.update(chunk)
    _check(path.stat().st_size, digest.hexdigest(), file, where=str(path))


def _check(size_bytes: int, md5: str, file: ZenodoFile, *, where: str) -> None:
    if size_bytes != file.size_bytes or md5 != file.md5:
        raise ZenodoError(
            f"{where}: got {size_bytes} bytes with md5 {md5}, expected {file.size_bytes} bytes "
            f"with md5 {file.md5}. Delete the local copy to re-download, or re-pin the file "
            "if the record was deliberately updated."
        )

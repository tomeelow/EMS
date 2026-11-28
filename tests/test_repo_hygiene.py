"""Guards against .gitignore patterns silently dropping source files from commits."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GIT = shutil.which("git")


@pytest.mark.skipif(GIT is None or not (REPO / ".git").exists(), reason="needs a git checkout")
def test_no_source_or_test_file_is_gitignored() -> None:
    assert GIT is not None
    files = [str(p.relative_to(REPO)) for d in ("src", "tests") for p in (REPO / d).rglob("*.py")]
    result = subprocess.run(
        [GIT, "check-ignore", "--no-index", "--stdin"],
        cwd=REPO,
        input="\n".join(files),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout.split() == [], f"ignored by .gitignore: {result.stdout.split()}"

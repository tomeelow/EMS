"""CLAUDE.md invariant 2: only eis.safety constructs ValidatedSetpoint."""

import ast
from pathlib import Path

import pytest

GUARDED = "ValidatedSetpoint"
REPO = Path(__file__).resolve().parents[1]
ALLOWED_DIRS = (REPO / "src" / "eis" / "safety",)
DEFINITION = REPO / "src" / "eis" / "core" / "domain.py"


def violations(source: str) -> list[int]:
    """Lines that construct, alias or subclass the guarded type."""
    tree = ast.parse(source)
    aliases = {GUARDED}
    bad: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == GUARDED and alias.asname:
                    aliases.add(alias.asname)
                    bad.append(node.lineno)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name in aliases:
                bad.append(node.lineno)
            if name == "__new__" and any(
                isinstance(a, ast.Name) and a.id in aliases for a in node.args
            ):
                bad.append(node.lineno)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                base_name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
                if base_name in aliases:
                    bad.append(node.lineno)
    return sorted(set(bad))


def _guarded_files() -> list[Path]:
    files = list((REPO / "src").rglob("*.py")) + list((REPO / "tests").rglob("*.py"))
    return [
        f
        for f in files
        if f != DEFINITION
        and f != Path(__file__).resolve()
        and not any(f.is_relative_to(d) for d in ALLOWED_DIRS)
    ]


def test_nothing_outside_safety_constructs_validated_setpoint() -> None:
    found = {
        str(f.relative_to(REPO)): lines
        for f in _guarded_files()
        if (lines := violations(f.read_text()))
    }
    assert found == {}, f"ValidatedSetpoint built outside eis.safety: {found}"


@pytest.mark.parametrize(
    "snippet",
    [
        "from eis.core.domain import ValidatedSetpoint\nValidatedSetpoint(sp, ts)",
        "import eis.core.domain as d\nd.ValidatedSetpoint(sp, ts)",
        "from eis.core.domain import ValidatedSetpoint as VS\nVS(sp, ts)",
        "from eis.core.domain import ValidatedSetpoint\nclass Forged(ValidatedSetpoint): ...",
        "from eis.core.domain import ValidatedSetpoint as V\nobject.__new__(V)",
    ],
)
def test_guard_catches_forgeries(snippet: str) -> None:
    assert violations(snippet)


def test_guard_allows_type_annotations() -> None:
    snippet = (
        "from eis.core.domain import ValidatedSetpoint\n"
        "def apply(v: ValidatedSetpoint) -> None: ...\n"
    )
    assert violations(snippet) == []

import json
from pathlib import Path

from typer.testing import CliRunner

from eis.cli import app

REPO = Path(__file__).resolve().parents[1]
runner = CliRunner()


def test_config_show_prints_validated_config() -> None:
    result = runner.invoke(app, ["config", "show", str(REPO / "configs" / "house.default.toml")])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["battery"]["capacity_kwh"] == 10.0


def test_config_show_rejects_invalid_config(tmp_path: Path) -> None:
    good = (REPO / "configs" / "house.default.toml").read_text()
    bad = tmp_path / "bad.toml"
    bad.write_text(good.replace("soc_min_frac = 0.10", "soc_min_frac = 0.95"))
    result = runner.invoke(app, ["config", "show", str(bad)])
    assert result.exit_code != 0
    assert "initial_soc_frac" in str(result.exception)

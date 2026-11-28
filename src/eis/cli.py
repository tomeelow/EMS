from pathlib import Path
from typing import Annotated

import typer

from eis.core.config import load_config

app = typer.Typer(no_args_is_help=True, help="Energy Intelligence Platform")
config_app = typer.Typer(no_args_is_help=True, help="Inspect scenario configs.")
app.add_typer(config_app, name="config")

DEFAULT_CONFIG = Path("configs/house.default.toml")


@app.callback()
def main() -> None:
    """Forecast, optimize and explain a simulated household's energy use."""


@config_app.command("show")
def config_show(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)] = DEFAULT_CONFIG,
) -> None:
    """Validate a scenario config and print it as JSON."""
    typer.echo(load_config(path).model_dump_json(indent=2))

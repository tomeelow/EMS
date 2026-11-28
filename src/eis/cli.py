from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from eis.core.config import load_config
from eis.data.energy_charts import EnergyChartsPrices
from eis.data.http import default_client
from eis.data.open_meteo import OpenMeteoActuals, missing_hours
from eis.data.store import RawStore

app = typer.Typer(no_args_is_help=True, help="Energy Intelligence Platform")
config_app = typer.Typer(no_args_is_help=True, help="Inspect scenario configs.")
data_app = typer.Typer(no_args_is_help=True, help="Fetch external data into the local store.")
app.add_typer(config_app, name="config")
app.add_typer(data_app, name="data")

DEFAULT_CONFIG = Path("configs/house.default.toml")
DEFAULT_DATA_ROOT = Path("data")

UtcDay = Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="UTC date, inclusive start")]


@app.callback()
def main() -> None:
    """Forecast, optimize and explain a simulated household's energy use."""


@config_app.command("show")
def config_show(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)] = DEFAULT_CONFIG,
) -> None:
    """Validate a scenario config and print it as JSON."""
    typer.echo(load_config(path).model_dump_json(indent=2))


@data_app.command("prices")
def data_prices(
    start: UtcDay,
    end: Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="UTC date, exclusive")],
    root: Annotated[Path, typer.Option(help="Data store root")] = DEFAULT_DATA_ROOT,
) -> None:
    """Fetch DE-LU day-ahead prices from Energy-Charts into the store."""
    start_utc, end_utc = start.replace(tzinfo=UTC), end.replace(tzinfo=UTC)
    with default_client() as client:
        source = EnergyChartsPrices(client, clock=lambda: datetime.now(UTC))
        frame = source.fetch(start_utc, end_utc)
    if frame.empty:
        typer.echo("No published prices in that range.")
        raise typer.Exit(1)
    paths = RawStore(root).write(source.spec, frame)
    resolutions = frame["resolution_minutes"].value_counts().sort_index().to_dict()
    typer.echo(
        f"{len(frame)} intervals {frame['ts_utc'].min()} → {frame['ts_utc'].max()} "
        f"(rows by resolution in minutes: {resolutions}); {len(paths)} monthly files under {root}"
    )


@data_app.command("weather-actuals")
def data_weather_actuals(
    start: UtcDay,
    end: Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="UTC date, exclusive")],
    config: Annotated[Path, typer.Option(exists=True, dir_okay=False)] = DEFAULT_CONFIG,
    root: Annotated[Path, typer.Option(help="Data store root")] = DEFAULT_DATA_ROOT,
) -> None:
    """Fetch Open-Meteo actual weather (ECMWF IFS) at the config's site into the store."""
    site = load_config(config).site
    start_utc, end_utc = start.replace(tzinfo=UTC), end.replace(tzinfo=UTC)
    with default_client() as client:
        source = OpenMeteoActuals(
            client,
            clock=lambda: datetime.now(UTC),
            latitude_deg=site.latitude_deg,
            longitude_deg=site.longitude_deg,
        )
        frame = source.fetch(start_utc, end_utc)
    if frame.empty:
        typer.echo("No weather returned for that range.")
        raise typer.Exit(1)
    paths = RawStore(root).write(source.spec, frame)
    gaps = missing_hours(frame, start_utc, min(end_utc, frame["ts_utc"].max().to_pydatetime()))
    typer.echo(
        f"{site.name}: {len(frame)} hours {frame['ts_utc'].min()} → {frame['ts_utc'].max()}; "
        f"{len(gaps)} missing hours{': ' + ', '.join(map(str, gaps[:5])) if len(gaps) else ''}; "
        f"{len(paths)} monthly files under {root}"
    )

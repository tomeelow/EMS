from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import pandas as pd
import typer

from eis.core.config import load_config
from eis.data.energy_charts import EnergyChartsPrices
from eis.data.http import default_client
from eis.data.load_datasets import build_all, summarize
from eis.data.open_meteo import OpenMeteoActuals, OpenMeteoForecasts, missing_hours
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
    start_utc, end_utc = start.replace(tzinfo=UTC), end.replace(tzinfo=UTC)
    site_name, frame, files = _fetch_weather(OpenMeteoActuals, start_utc, end_utc, config, root)
    typer.echo(
        f"{site_name}: {len(frame)} hours {frame['ts_utc'].min()} → {frame['ts_utc'].max()}; "
        f"{_gaps(frame, start_utc, end_utc)}; {files} monthly files under {root}"
    )


@data_app.command("weather-forecasts")
def data_weather_forecasts(
    start: UtcDay,
    end: Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="UTC date, exclusive")],
    config: Annotated[Path, typer.Option(exists=True, dir_okay=False)] = DEFAULT_CONFIG,
    root: Annotated[Path, typer.Option(help="Data store root")] = DEFAULT_DATA_ROOT,
) -> None:
    """Fetch archived DWD ICON forecasts (1 and 2 days ahead) at the config's site."""
    start_utc, end_utc = start.replace(tzinfo=UTC), end.replace(tzinfo=UTC)
    site_name, frame, files = _fetch_weather(OpenMeteoForecasts, start_utc, end_utc, config, root)
    per_lead = [
        f"lead {lead} d: {len(rows)} hours, {_gaps(rows, start_utc, end_utc)}"
        for lead, rows in frame.groupby("lead_days")
    ]
    typer.echo(f"{site_name}: {'; '.join(per_lead)}; {files} monthly files under {root}")


@data_app.command("households")
def data_households(
    root: Annotated[Path, typer.Option(help="Data store root")] = DEFAULT_DATA_ROOT,
    rebuild: Annotated[bool, typer.Option(help="Rebuild even if the manifest is current")] = False,
) -> None:
    """Fetch GoiEner and WPuQ, build long-format household load and the split manifest."""
    with default_client() as client:
        manifest = build_all(client, root, rebuild=rebuild)
    for s in summarize(root, manifest):
        rejected = ", ".join(f"{k} {v}" for k, v in sorted(s.rejected.items())) or "none"
        typer.echo(
            f"{s.dataset}: {s.households} households, {s.rows:,} rows, "
            f"{s.first_ts:%Y-%m-%d} → {s.last_ts:%Y-%m-%d}; median {s.median_kwh_per_year:,.0f} "
            f"kWh/yr over {s.median_years:.1f} years; rejected: {rejected}"
        )
    counts = ", ".join(f"{k} {v}" for k, v in manifest.counts().items())
    typer.echo(f"splits: {counts}")


def _fetch_weather(
    source_type: type[OpenMeteoActuals] | type[OpenMeteoForecasts],
    start_utc: datetime,
    end_utc: datetime,
    config: Path,
    root: Path,
) -> tuple[str, pd.DataFrame, int]:
    site = load_config(config).site
    with default_client() as client:
        source = source_type(
            client,
            clock=lambda: datetime.now(UTC),
            latitude_deg=site.latitude_deg,
            longitude_deg=site.longitude_deg,
        )
        frame = source.fetch(start_utc, end_utc)
    if frame.empty:
        typer.echo("No weather returned for that range.")
        raise typer.Exit(1)
    return site.name, frame, len(RawStore(root).write(source.spec, frame))


def _gaps(frame: pd.DataFrame, start_utc: datetime, end_utc: datetime) -> str:
    gaps = missing_hours(frame, start_utc, min(end_utc, frame["ts_utc"].max().to_pydatetime()))
    listed = ": " + ", ".join(map(str, gaps[:5])) if len(gaps) else ""
    return f"{len(gaps)} missing hours{listed}"

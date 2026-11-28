from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from eis.core.config import load_config
from eis.data.energy_charts import EnergyChartsPrices
from eis.data.fetch import (
    ActualsPolicy,
    Fetcher,
    FetchPolicy,
    ForecastPolicy,
    PricePolicy,
    fetch_incremental,
)
from eis.data.http import default_client
from eis.data.load_datasets import build_all, summarize
from eis.data.open_meteo import (
    ACTUALS_MODEL,
    FORECAST_MODEL,
    OpenMeteoActuals,
    OpenMeteoForecasts,
)
from eis.data.store import RawStore

app = typer.Typer(no_args_is_help=True, help="Energy Intelligence Platform")
config_app = typer.Typer(no_args_is_help=True, help="Inspect scenario configs.")
data_app = typer.Typer(no_args_is_help=True, help="Fetch external data into the local store.")
app.add_typer(config_app, name="config")
app.add_typer(data_app, name="data")

DEFAULT_CONFIG = Path("configs/house.default.toml")
DEFAULT_DATA_ROOT = Path("data")


@app.callback()
def main() -> None:
    """Forecast, optimize and explain a simulated household's energy use."""


@config_app.command("show")
def config_show(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)] = DEFAULT_CONFIG,
) -> None:
    """Validate a scenario config and print it as JSON."""
    typer.echo(load_config(path).model_dump_json(indent=2))


@data_app.command("fetch")
def data_fetch(
    start: Annotated[
        datetime | None, typer.Option(formats=["%Y-%m-%d"], help="UTC date; default all history")
    ] = None,
    end: Annotated[
        datetime | None, typer.Option(formats=["%Y-%m-%d"], help="UTC date, exclusive; default now")
    ] = None,
    config: Annotated[Path, typer.Option(exists=True, dir_okay=False)] = DEFAULT_CONFIG,
    root: Annotated[Path, typer.Option(help="Data store root")] = DEFAULT_DATA_ROOT,
    households: Annotated[bool, typer.Option(help="Also build the household datasets")] = True,
) -> None:
    """Bring the local store up to date: prices, weather actuals and forecasts, households.

    Incremental: only rows that could exist and aren't stored yet are requested.
    """
    site = load_config(config).site
    store = RawStore(root)
    start_utc = start.replace(tzinfo=UTC) if start else None
    end_utc = end.replace(tzinfo=UTC) if end else None

    def clock() -> datetime:
        return datetime.now(UTC)

    with default_client() as client:
        lat, lon = site.latitude_deg, site.longitude_deg
        sources: list[tuple[Fetcher, FetchPolicy]] = [
            (EnergyChartsPrices(client, clock), PricePolicy()),
            (
                OpenMeteoActuals(client, clock, latitude_deg=lat, longitude_deg=lon),
                ActualsPolicy(latitude_deg=lat, longitude_deg=lon, model=ACTUALS_MODEL),
            ),
            (
                OpenMeteoForecasts(client, clock, latitude_deg=lat, longitude_deg=lon),
                ForecastPolicy(latitude_deg=lat, longitude_deg=lon, model=FORECAST_MODEL),
            ),
        ]
        for fetcher, policy in sources:
            result = fetch_incremental(store, fetcher, policy, clock, start_utc, end_utc)
            asked = ", ".join(
                f"{a:%Y-%m-%d %H:%M} → {b:%Y-%m-%d %H:%M}" for a, b in result.requested
            )
            span = f"{result.oldest} → {result.newest}" if result.newest else "nothing stored"
            typer.echo(
                f"{policy.name}: {result.rows_written} new rows"
                f" (requested {asked or 'nothing'}); stored {span}"
            )
        if households:
            manifest = build_all(client, root)
            counts = ", ".join(f"{k} {v}" for k, v in manifest.counts().items())
            typer.echo(f"households: splits {counts}")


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
